"""Merge Lambda handler.

Assembles the final itinerary from the four agents' REAL researched data.

Division of labour:

* Python selects and prices the transport and stay, attaches the real weather
  to each day, and computes every cost total.
* Amazon Bedrock (Nova Pro) only schedules the researched attractions and
  eateries into morning / afternoon / evening slots and writes descriptions.
  If its answer is unusable, a deterministic scheduler takes over so the
  workflow never fails because of formatting.

Runtime: Python 3.12
Trigger: Step Functions MergeResults state
Timeout: 120 seconds

Environment variables:
    ITINERARY_TABLE_NAME: DynamoDB ItineraryStore table name.
    CIRCUIT_BREAKER_TABLE_NAME: DynamoDB CircuitBreakerTable name.
    ARTIFACT_BUCKET_NAME: S3 ArtifactStore bucket name.
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3

from backend.shared.bedrock_client import BedrockClient
from backend.shared.circuit_breaker import CircuitBreaker
from backend.shared.grounded_search import GroundingError, extract_json
from backend.shared.prompts import build_system_prompt, build_user_message
from backend.shared.research import merge_sources, normalise_activity_type, to_number
from backend.shared.trip_context import TripContext

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

AGENT_NAMES = ["destination_researcher", "budget_optimizer", "weather_analyzer", "experience_curator"]
SLOT_NAMES = ("morning", "afternoon", "evening")
SLOT_TYPES = {"food", "culture", "adventure", "relaxation", "shopping", "transit", "sightseeing"}
CONTINGENCY_RATE = 0.05
DISCLAIMER = (
    "Fares, room rates and entry fees come from live web research and can change. "
    "Confirm on IRCTC, the airline or the booking site before you pay."
)
BOOKING_HINTS = {
    "train": "Book on IRCTC (irctc.co.in) or apps such as ixigo and ConfirmTkt.",
    "flight": "Compare on the airline website, MakeMyTrip or Google Flights.",
    "bus": "Book on redBus, AbhiBus or the state transport website.",
    "car": "Book an outstation cab through a local operator, Ola or Uber Intercity.",
}

MERGE_NAME = "Itinerary Planner"
MERGE_ROLE = "Schedule researched real places into a realistic day-by-day plan for Indian travellers."
MERGE_INSTRUCTIONS = """\
You receive a trip brief, per-day weather and events, the arrival and departure constraints, and two lists of
REAL places: attractions and food. Schedule them into morning, afternoon and evening slots for each date.

Rules:
- Use ONLY places from the attractions and food lists. Never invent a place, price or opening time.
- estimated_cost_inr is the cost PER PERSON: use the listed cost_inr (entry fee or typical meal cost). Use 0 for
  free places and for transit.
- Respect opening_hours, closed_on and best_time_of_day. Group places that share an area on the same day.
- Match the pace: relaxed = 2 real activities a day, balanced = 3, packed = 4 or more.
- Use the weather: put indoor or covered places in slots with high rain chance, and avoid outdoor places in the
  hottest hours when the day is hot.
- Honour must_do items and the interests. Mark is_festival_event true only for slots tied to a listed event.
- Slots before the traveller reaches the destination on day 1, and slots after leaving on the last day, must be
  type "transit" with an activity like "Travel to <destination> by <service>" and cost 0.
- On the arrival day keep the first slots light when arrival is late morning or later.
- On the last day plan nothing that ends after the stated departure time.
- type must be one of: food, culture, adventure, relaxation, shopping, transit, sightseeing.
- description: one or two practical sentences (what to do, why, a timing tip). No marketing language.
- highlighted_experiences: the 3 to 5 best real places used. local_tips: 2 to 4 practical tips grounded in the data.

Respond with JSON only:
{
  "days": [
    {
      "date": "YYYY-MM-DD",
      "theme": "short title for the day",
      "slots": {
        "morning":   {"activity": "", "type": "", "description": "", "estimated_cost_inr": 0, "is_festival_event": false},
        "afternoon": {"activity": "", "type": "", "description": "", "estimated_cost_inr": 0, "is_festival_event": false},
        "evening":   {"activity": "", "type": "", "description": "", "estimated_cost_inr": 0, "is_festival_event": false}
      }
    }
  ],
  "highlighted_experiences": [""],
  "local_tips": [""]
}"""


# ---------------------------------------------------------------------------
# AWS helpers
# ---------------------------------------------------------------------------


def _get_table():
    return boto3.resource("dynamodb").Table(os.environ["ITINERARY_TABLE_NAME"])


def _get_cb_table():
    return boto3.resource("dynamodb").Table(os.environ["CIRCUIT_BREAKER_TABLE_NAME"])


def _get_s3_client():
    return boto3.client("s3")


def _floats_to_decimal(obj):
    """Recursively convert floats to Decimal for DynamoDB."""
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: _floats_to_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_floats_to_decimal(v) for v in obj]
    return obj


def _persist_to_s3(s3_client, bucket: str, itinerary_id: str, itinerary: dict, agent_outputs: list[dict]) -> None:
    """Store the merged itinerary and every agent output in S3."""
    s3_client.put_object(
        Bucket=bucket,
        Key=f"itineraries/{itinerary_id}/itinerary.json",
        Body=json.dumps(itinerary, default=str),
        ContentType="application/json",
    )
    for output in agent_outputs:
        s3_client.put_object(
            Bucket=bucket,
            Key=f"itineraries/{itinerary_id}/agent_outputs/{output.get('agent', 'unknown')}.json",
            Body=json.dumps(output, default=str),
            ContentType="application/json",
        )


def _persist_to_dynamodb(table, itinerary_id: str, itinerary: dict) -> None:
    """Attach the itinerary to its record and mark it completed."""
    table.update_item(
        Key={"itinerary_id": itinerary_id},
        UpdateExpression="SET itinerary = :itinerary, #st = :status, updated_at = :now",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={
            ":itinerary": _floats_to_decimal(itinerary),
            ":status": "completed",
            ":now": datetime.now(timezone.utc).isoformat(),
        },
    )


# ---------------------------------------------------------------------------
# Notices
# ---------------------------------------------------------------------------


def _build_notices(agent_outputs: list[dict]) -> list[dict]:
    """Collect notices from agents and flag agents that used fallback data."""
    notices: list[dict] = []
    for output in agent_outputs:
        notices.extend(output.get("notices") or [])
        if output.get("is_fallback") and output.get("notice"):
            notices.append(output["notice"])
        elif output.get("is_fallback") and not output.get("notices"):
            name = output.get("agent", "unknown")
            notices.append({
                "section": name,
                "message": f"Data from {name.replace('_', ' ').title()} used fallback information and may be less accurate.",
                "type": "fallback_data",
            })
    return notices


def _index(agent_outputs: list[dict]) -> dict[str, dict]:
    return {o["agent"]: o for o in agent_outputs if isinstance(o, dict) and o.get("agent")}


# ---------------------------------------------------------------------------
# Transport and stay
# ---------------------------------------------------------------------------


def _clock_minutes(value: str | None) -> int | None:
    if not value or ":" not in value:
        return None
    hour, minute = value.split(":")[:2]
    return int(hour) * 60 + int(minute)


def _clock_text(minutes: int) -> str:
    minutes %= 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def build_leg(option: dict, leg: dict, ctx: TripContext, direction: str) -> dict:
    """Describe one journey leg with dates and the group cost.

    Args:
        option: The chosen transport option.
        leg: Its priced leg from the budget model.
        ctx: Trip context.
        direction: ``"outbound"`` or ``"return"``.
    """
    offset = int(option.get("arrival_day_offset") or 0)
    transfer = option.get("transfer") or None
    arrival_clock = _clock_minutes(option.get("arrival"))
    reaches = None
    if arrival_clock is not None:
        extra = int(round(((transfer or {}).get("duration_hours") or 0) * 60))
        reaches = _clock_text(arrival_clock + extra)

    if direction == "outbound":
        depart_date = ctx.start - timedelta(days=offset)  # overnight services leave the evening before
        arrive_date = ctx.start
        origin, target = option.get("from") or ctx.source, option.get("to") or ctx.destination
        times = {"departure": option.get("departure"), "arrival": option.get("arrival")}
    else:
        depart_date = ctx.end
        arrive_date = ctx.end + timedelta(days=offset)
        origin, target = option.get("to") or ctx.destination, option.get("from") or ctx.source
        times = {"departure": None, "arrival": None}  # return timetable is not researched

    return {
        "direction": direction,
        "mode": option.get("mode"),
        "name": option.get("name"),
        "number": option.get("number"),
        "from": ctx.source if direction == "outbound" else ctx.destination,
        "to": ctx.destination if direction == "outbound" else ctx.source,
        "from_station": origin,
        "to_station": target,
        **times,
        "departure_date": depart_date.isoformat(),
        "arrival_date": arrive_date.isoformat(),
        "reaches_destination_at": reaches if direction == "outbound" else None,
        "duration_hours": option.get("duration_hours"),
        "fare_class": leg.get("fare_class"),
        "cost_per_person_inr": leg.get("fare_per_person_inr"),
        "cost_inr": leg.get("total_inr"),
        "transfer": transfer,
        "frequency": option.get("frequency"),
        "booking_hint": BOOKING_HINTS.get(option.get("mode") or "", ""),
        "estimated": bool(option.get("estimated")),
        "note": (
            "Same service assumed for the return; check the timetable for your travel date."
            if direction == "return" else None
        ),
    }


def _select_plan(budget_output: dict | None) -> dict | None:
    """Return the selected budget tier (with transport and stay) or ``None``."""
    if not budget_output or not budget_output.get("budget_tiers"):
        return None
    tiers = {t["tier"]: t for t in budget_output["budget_tiers"] if isinstance(t, dict) and t.get("tier")}
    chosen = tiers.get(budget_output.get("selected_tier")) or next(iter(tiers.values()), None)
    if not chosen or not (chosen.get("assumptions") or {}).get("transport", {}).get("leg"):
        return None
    return chosen


# ---------------------------------------------------------------------------
# Day scheduling
# ---------------------------------------------------------------------------


def _weather_for(date_iso: str, weather_output: dict | None) -> dict:
    for day in (weather_output or {}).get("daily_forecasts", []):
        if day.get("date") == date_iso:
            return day
    return {}


def _day_weather(forecast: dict) -> dict:
    """Shape a daily forecast for the UI and derive a short advisory."""
    if not forecast:
        return {"temp_min": None, "temp_max": None, "precipitation_pct": None, "conditions": "Unavailable", "advisory": None, "basis": None}
    rain = forecast.get("precipitation_pct") or 0
    high = forecast.get("temp_max_c") or 0
    advisory = None
    if rain >= 60:
        advisory = "Rain is likely. Keep indoor options ready and carry rain gear."
    elif high >= 36:
        advisory = "Very hot afternoon. Do outdoor sights early morning or after 4 pm."
    elif (forecast.get("temp_min_c") or 99) <= 12:
        advisory = "Cold morning and night. Carry warm layers."
    return {
        "temp_min": forecast.get("temp_min_c"),
        "temp_max": forecast.get("temp_max_c"),
        "precipitation_pct": forecast.get("precipitation_pct"),
        "conditions": forecast.get("conditions"),
        "advisory": advisory,
        "basis": forecast.get("basis"),
    }


def _catalog(experience_output: dict | None) -> list[dict]:
    return [e for e in (experience_output or {}).get("experiences", []) if isinstance(e, dict) and e.get("name")]


def _compact_catalog(catalog: list[dict]) -> list[dict]:
    keys = ("name", "type", "description", "area", "cost_inr", "opening_hours", "time_needed_hours", "best_time_of_day", "closed_on")
    return [{k: e.get(k) for k in keys if e.get(k) is not None} for e in catalog]


def _brief(
    ctx: TripContext,
    outbound: dict | None,
    weather_output: dict | None,
    experience_output: dict | None,
    meal_ceiling: float | None = None,
) -> dict:
    events = (experience_output or {}).get("festival_events", [])
    days = []
    for i in range(ctx.num_days):
        d = (ctx.start + timedelta(days=i)).isoformat()
        w = _weather_for(d, weather_output)
        days.append({
            "date": d,
            "weekday": (ctx.start + timedelta(days=i)).strftime("%A"),
            "weather": {"conditions": w.get("conditions"), "high_c": w.get("temp_max_c"), "low_c": w.get("temp_min_c"), "rain_chance_pct": w.get("precipitation_pct")},
            "events": [e["name"] for e in events if e.get("date") == d],
        })
    arrival = None
    if outbound:
        arrival = {
            "service": f"{outbound.get('name')} {outbound.get('number') or ''}".strip(),
            "reaches_destination_on": outbound["arrival_date"],
            "reaches_destination_at": outbound.get("reaches_destination_at") or "unknown (assume late morning)",
        }
    return {
        "destination": ctx.destination_label,
        "travellers": ctx.travelers,
        "pace": ctx.pace,
        "interests": sorted(set(ctx.preferences + ctx.interests)),
        "must_do": ctx.must_do,
        "arrival": arrival,
        "departure": {"on": ctx.end.isoformat(), "plan_to_leave_destination_by": "18:00"},
        "max_cost_per_meal_per_person_inr": meal_ceiling,
        "days": days,
    }


def _call_planner(bedrock: BedrockClient, brief: dict, catalog: list[dict], food: list[dict]) -> dict:
    prompt = (
        f"Trip brief:\n{json.dumps(brief, default=str)}\n\n"
        f"Attractions (real):\n{json.dumps(_compact_catalog(catalog), default=str)}\n\n"
        f"Food (real):\n{json.dumps(_compact_catalog(food), default=str)}"
    )
    system_prompt = build_system_prompt(MERGE_NAME, MERGE_ROLE, MERGE_INSTRUCTIONS)
    response = bedrock.converse(build_user_message(prompt), system_prompt, max_tokens=7000, temperature=0.2)
    text = "".join(b.get("text", "") for b in response["output"]["message"]["content"])
    return extract_json(text)


def _slot(raw, fallback_name: str) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    slot_type = str(raw.get("type") or "").lower()
    if slot_type not in SLOT_TYPES:
        slot_type = normalise_activity_type(slot_type)
    cost = to_number(raw.get("estimated_cost_inr"))
    return {
        "activity": str(raw.get("activity") or fallback_name)[:120],
        "type": slot_type,
        "description": str(raw.get("description") or "")[:400],
        "estimated_cost_inr": max(cost, 0.0) if cost is not None else 0.0,
        "is_festival_event": bool(raw.get("is_festival_event")),
    }


def _snap_cost(slot: dict, catalog: list[dict]) -> dict:
    """Replace the model's cost with the researched cost when the place matches."""
    name = slot["activity"].lower()
    for item in catalog:
        known = item["name"].lower()
        if item.get("cost_inr") is not None and (known in name or name in known):
            slot["estimated_cost_inr"] = float(item["cost_inr"])
            slot["verified"] = True
            return slot
    slot["verified"] = slot["type"] == "transit"
    return slot


def _deterministic_slots(index: int, ctx: TripContext, attractions: list[dict], food: list[dict]) -> dict:
    """Simple scheduler used when the LLM output cannot be used."""
    sights = attractions or food
    pick = lambda pool, i: pool[i % len(pool)] if pool else None  # noqa: E731
    morning, afternoon = pick(sights, 2 * index), pick(sights, 2 * index + 1)
    evening = pick(food, index) or pick(sights, 2 * index + 2)
    slots = {}
    for name, item in zip(SLOT_NAMES, (morning, afternoon, evening)):
        slots[name] = {
            "activity": item["name"] if item else "Free time",
            "type": item["type"] if item else "relaxation",
            "description": (item or {}).get("description") or "Explore at your own pace.",
            "estimated_cost_inr": float(item.get("cost_inr") or 0) if item else 0.0,
            "is_festival_event": False,
        }
    return {"theme": f"Day {index + 1} in {ctx.destination}", "slots": slots}


def _plan_days(
    bedrock: BedrockClient | None,
    ctx: TripContext,
    outbound: dict | None,
    outputs: dict,
    meal_ceiling: float | None = None,
) -> tuple[list[dict], dict, bool]:
    """Produce per-day slots. Returns ``(days, extras, used_llm)``."""
    experience_output = outputs.get("experience_curator")
    catalog_all = _catalog(experience_output)
    food = [e for e in catalog_all if e.get("type") == "food"]
    attractions = [e for e in catalog_all if e.get("type") != "food"]

    planned: dict[str, dict] = {}
    extras: dict = {}
    used_llm = False
    if bedrock is not None and catalog_all:
        brief = _brief(ctx, outbound, outputs.get("weather_analyzer"), experience_output, meal_ceiling)
        try:
            raw = _call_planner(bedrock, brief, attractions, food)
            planned = {str(d.get("date"))[:10]: d for d in raw.get("days", []) if isinstance(d, dict)}
            extras = {
                "highlighted_experiences": [str(x)[:100] for x in raw.get("highlighted_experiences", [])][:5],
                "local_tips": [str(x)[:200] for x in raw.get("local_tips", [])][:4],
            }
            used_llm = bool(planned)
        except Exception:
            logger.exception("Planner LLM failed; using deterministic scheduler")

    days = []
    for i in range(ctx.num_days):
        d = (ctx.start + timedelta(days=i)).isoformat()
        source = planned.get(d)
        if source and isinstance(source.get("slots"), dict):
            slots = {name: _slot(source["slots"].get(name), "Free time") for name in SLOT_NAMES}
            theme = str(source.get("theme") or "")[:100]
        else:
            fallback = _deterministic_slots(i, ctx, attractions, food)
            slots = {name: _slot(fallback["slots"][name], "Free time") for name in SLOT_NAMES}
            theme = fallback["theme"]
        slots = {name: _snap_cost(slot, catalog_all) for name, slot in slots.items()}
        if meal_ceiling:
            for slot in slots.values():
                if slot["type"] == "food":
                    slot["estimated_cost_inr"] = min(slot["estimated_cost_inr"], float(meal_ceiling))
        days.append({"date": d, "theme": theme, "slots": slots})
    return days, extras, used_llm


def _transit_slot(activity: str, description: str) -> dict:
    return {
        "activity": activity, "type": "transit", "description": description,
        "estimated_cost_inr": 0.0, "is_festival_event": False, "verified": True,
    }


def _apply_travel_constraints(days: list[dict], ctx: TripContext, outbound: dict | None, ret: dict | None) -> None:
    """Force transit slots while the traveller is still on the road.

    Day 1 slots that start before the traveller reaches the destination become
    transit, and the last evening is always the journey home.
    """
    if not days:
        return
    if outbound and outbound.get("arrival_date") == days[0]["date"]:
        reach = _clock_minutes(outbound.get("reaches_destination_at"))
        service = f"{outbound.get('name') or outbound.get('mode')} {outbound.get('number') or ''}".strip()
        if reach is not None:
            blocked = [name for name, limit in (("morning", 12 * 60), ("afternoon", 17 * 60)) if reach >= limit]
            for name in blocked:
                days[0]["slots"][name] = _transit_slot(
                    f"Travel to {ctx.destination} by {service}",
                    f"Reach {ctx.destination} around {outbound['reaches_destination_at']}.",
                )
    if ret and ctx.num_days >= 1:
        days[-1]["slots"]["evening"] = _transit_slot(
            f"Head home to {ctx.source}",
            f"Leave {ctx.destination} by about 18:00 for your {ret.get('mode') or 'journey'} home. Check the return timetable.",
        )


# ---------------------------------------------------------------------------
# Costing
# ---------------------------------------------------------------------------


def _cost_days(days: list[dict], ctx: TripContext, plan: dict | None, outbound: dict | None, ret: dict | None) -> dict:
    """Attach costs to each day and return the category totals (all INR, group totals)."""
    assumptions = (plan or {}).get("assumptions") or {}
    stay = assumptions.get("stay") or {}
    stay_rate = float(stay.get("cost_per_night_inr") or 0)
    food_pp = float(assumptions.get("food_per_person_per_day_inr") or 0)
    local_day = float(assumptions.get("local_transport_per_day_inr") or 0)

    totals = {"transport": 0.0, "accommodation": 0.0, "food": 0.0, "local_transport": 0.0, "activities": 0.0}
    for i, day in enumerate(days):
        activities_pp = sum(s["estimated_cost_inr"] for s in day["slots"].values() if s["type"] not in {"food", "transit"})
        meal_slot_pp = sum(s["estimated_cost_inr"] for s in day["slots"].values() if s["type"] == "food")
        food = food_pp * ctx.travelers + max(0.0, meal_slot_pp - food_pp / 3) * ctx.travelers
        activities = activities_pp * ctx.travelers
        lodging = stay_rate * ctx.rooms if i < len(days) - 1 else 0.0
        legs = []
        if i == 0 and outbound:
            legs.append(outbound)
        if i == len(days) - 1 and ret:
            legs.append(ret)
        transport = sum(l["cost_inr"] or 0 for l in legs)

        day["transport"] = legs[0] if legs else None
        if len(legs) > 1:
            day["return_transport"] = legs[1]
        day["accommodation"] = (
            {"name": stay.get("name"), "type": stay.get("type"), "area": stay.get("area"),
             "cost_per_night_inr": stay_rate, "rooms": ctx.rooms, "rating": stay.get("rating"),
             "estimated": bool(stay.get("estimated"))}
            if stay and i < len(days) - 1 else None
        )
        day["cost_breakdown"] = {
            "transport": round(transport), "accommodation": round(lodging), "food": round(food),
            "local_transport": round(local_day), "activities": round(activities),
        }
        day["day_cost_inr"] = round(transport + lodging + food + local_day + activities)
        for key, value in (("transport", transport), ("accommodation", lodging), ("food", food),
                           ("local_transport", local_day), ("activities", activities)):
            totals[key] += value
    return totals


def _summary(ctx, days, totals, plan, outputs, extras, used_llm) -> dict:
    subtotal = sum(totals.values())
    contingency = subtotal * CONTINGENCY_RATE
    total = round(subtotal + contingency)
    weather = outputs.get("weather_analyzer") or {}
    experience = outputs.get("experience_curator") or {}
    budget = outputs.get("budget_optimizer") or {}
    highlights = extras.get("highlighted_experiences") or [
        e["name"] for e in _catalog(experience) if e.get("type") != "food"
    ][:4]

    return {
        "total_cost_inr": total,
        "per_person_inr": round(total / ctx.travelers),
        "cost_breakdown": {**{k: round(v) for k, v in totals.items()}, "contingency": round(contingency)},
        "packing_advisory": weather.get("packing_suggestions") or ["Comfortable walking shoes", "Water bottle", "Power bank"],
        "highlighted_experiences": highlights,
        "local_tips": extras.get("local_tips") or [],
        "savings_tips": budget.get("savings_tips") or [],
        "budget_tier_selected": (plan or {}).get("tier") or budget.get("selected_tier") or "economy",
        "budget_status": {
            "budget_inr": round(ctx.budget),
            "estimated_total_inr": total,
            "remaining_inr": round(ctx.budget) - total,
            "within_budget": total <= ctx.budget,
        },
        "weather_basis": weather.get("data_basis"),
        "planner": "llm" if used_llm else "deterministic",
    }


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


def build_itinerary(itinerary_id: str, trip_request: dict, agent_outputs: list[dict], bedrock: BedrockClient | None) -> dict:
    """Assemble the complete itinerary (pure function, easy to test)."""
    ctx = TripContext.from_trip_request(trip_request)
    outputs = _index(agent_outputs)
    destination = outputs.get("destination_researcher") or {}
    notices = _build_notices(agent_outputs)

    plan = _select_plan(outputs.get("budget_optimizer"))
    outbound = ret = None
    if plan:
        option = plan["assumptions"]["transport"]
        outbound = build_leg(option, option["leg"], ctx, "outbound")
        ret = build_leg(option, option["leg"], ctx, "return")
    else:
        notices.append({"section": "transport", "message": "No priced transport was found, so travel costs are not included.", "type": "data_gap"})

    ceiling = ((plan or {}).get("assumptions") or {}).get("meal_cost_ceiling_pp_inr")
    days, extras, used_llm = _plan_days(bedrock, ctx, outbound, outputs, ceiling)
    _apply_travel_constraints(days, ctx, outbound, ret)
    if not used_llm:
        notices.append({"section": "itinerary", "message": "Activities were scheduled with a simple rule-based planner.", "type": "best_effort"})

    totals = _cost_days(days, ctx, plan, outbound, ret)
    weather = outputs.get("weather_analyzer")
    for day in days:
        day["destination"] = ctx.destination
        day["weather"] = _day_weather(_weather_for(day["date"], weather))

    summary = _summary(ctx, days, totals, plan, outputs, extras, used_llm)
    if not summary["budget_status"]["within_budget"]:
        over = -summary["budget_status"]["remaining_inr"]
        notices.append({"section": "budget", "message": f"The estimated total is about \u20b9{over:,} above your budget. See the savings tips.", "type": "info"})
    notices.append({"section": "pricing", "message": DISCLAIMER, "type": "info"})

    sources = merge_sources(*(o.get("sources") or [] for o in agent_outputs))
    fetched = [o["fetched_at"] for o in agent_outputs if o.get("fetched_at")]
    return {
        "itinerary_id": itinerary_id,
        "trip_request": trip_request,
        "trip": {
            "source": ctx.source, "source_state": ctx.source_state,
            "destination": ctx.destination, "destination_state": ctx.destination_state,
            "travelers": ctx.travelers, "num_days": ctx.num_days, "nights": ctx.nights, "rooms": ctx.rooms,
            "scope_note": (trip_request.get("resolved") or {}).get("scope_note"),
        },
        "transport_plan": {"outbound": outbound, "return": ret},
        "transport_options": (destination.get("transport_options") or [])[:10],
        "stay_options": (destination.get("accommodations") or [])[:8],
        "route": destination.get("route"),
        "days": days,
        "summary": summary,
        "notices": notices,
        "sources": sources[:30],
        "data_fetched_at": max(fetched) if fetched else None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def handler(event, context):
    """Lambda entry point invoked by Step Functions MergeResults state.

    Args:
        event: ``{"itinerary_id", "trip_request", "agent_outputs", "budget_output"}``.
        context: Lambda context (unused).

    Returns:
        The complete itinerary dict.
    """
    itinerary_id = event["itinerary_id"]
    trip_request = event["trip_request"]
    agent_outputs = list(event.get("agent_outputs", []))
    if event.get("budget_output"):
        agent_outputs.append(event["budget_output"])

    table = _get_table()
    bucket = os.environ.get("ARTIFACT_BUCKET_NAME", "")
    try:
        bedrock = BedrockClient(CircuitBreaker("bedrock_nova_pro", _get_cb_table()))
        itinerary = build_itinerary(itinerary_id, trip_request, agent_outputs, bedrock)
        if bucket:
            _persist_to_s3(_get_s3_client(), bucket, itinerary_id, itinerary, agent_outputs)
        _persist_to_dynamodb(table, itinerary_id, itinerary)
        return itinerary
    except Exception:
        logger.exception("Merge Lambda failed for itinerary %s", itinerary_id)
        try:
            table.update_item(
                Key={"itinerary_id": itinerary_id},
                UpdateExpression="SET #st = :status, updated_at = :now",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":status": "failed", ":now": datetime.now(timezone.utc).isoformat()},
            )
        except Exception:
            logger.exception("Failed to update status to failed")
        raise
