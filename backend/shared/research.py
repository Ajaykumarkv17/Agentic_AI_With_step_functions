"""Web-grounded travel research used by the agents.

Every ``research_*`` function asks one focused question through
:class:`backend.shared.grounded_search.GroundedSearch`, then normalises the
answer: numbers are coerced, unknown fields stay ``None`` and invalid rows are
dropped. Nothing here invents data. When the web has no answer the field is
left empty and the caller reports a data gap.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from backend.shared.grounded_search import GroundedSearch, make_cache_key
from backend.shared.trip_context import TripContext

logger = logging.getLogger(__name__)

TRANSPORT_TTL = 6 * 3600
STAY_TTL = 12 * 3600
GUIDE_TTL = 24 * 3600

ACTIVITY_TYPES = {"food", "culture", "adventure", "relaxation", "shopping", "sightseeing"}
_TYPE_ALIASES = {
    "temple": "culture", "heritage": "culture", "history": "culture", "museum": "culture",
    "religious": "culture", "spiritual": "culture", "art": "culture", "festival": "culture",
    "nature": "sightseeing", "scenic": "sightseeing", "wildlife": "adventure",
    "trek": "adventure", "trekking": "adventure", "sports": "adventure", "outdoor": "adventure",
    "spa": "relaxation", "wellness": "relaxation", "leisure": "relaxation",
    "market": "shopping", "street food": "food", "cuisine": "food", "dining": "food",
    "landmark": "sightseeing", "park": "sightseeing", "viewpoint": "sightseeing",
}
STAY_TYPES = {"hotel", "hostel", "homestay", "resort", "guesthouse"}

# ---------------------------------------------------------------------------
# Coercion helpers
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r"\d[\d,]*\.?\d*")


def to_number(value: Any) -> float | None:
    """Coerce numbers and strings such as ``"₹1,200"`` or ``"300-400"``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    matches = _NUM_RE.findall(str(value))
    numbers = []
    for m in matches[:2]:
        try:
            numbers.append(float(m.replace(",", "")))
        except ValueError:
            continue
    if not numbers:
        return None
    return sum(numbers) / len(numbers)


def to_hours(value: Any) -> float | None:
    """Coerce durations such as ``"08h 16m"``, ``"7:30"``, ``7.5``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    text = str(value).lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*h\w*\s*(?:(\d+)\s*m)?", text)
    if m:
        return round(float(m.group(1)) + (int(m.group(2)) / 60 if m.group(2) else 0), 2)
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text)
    if m:
        return round(int(m.group(1)) + int(m.group(2)) / 60, 2)
    m = re.search(r"(\d+)\s*m", text)
    if m:
        return round(int(m.group(1)) / 60, 2)
    number = to_number(text)
    return round(number, 2) if number is not None else None


def to_clock(value: Any) -> str | None:
    """Return ``HH:MM`` (24h) for loosely formatted times, else ``None``."""
    if value is None:
        return None
    text = str(value).strip().lower()
    m = re.search(r"(\d{1,2})[:.](\d{2})\s*(am|pm)?", text)
    if not m:
        return None
    hour, minute, meridiem = int(m.group(1)), int(m.group(2)), m.group(3)
    if meridiem == "pm" and hour < 12:
        hour += 12
    if meridiem == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def clean(value: Any, limit: int = 240) -> str | None:
    """Trim a value to a short single-line string."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:limit] if text else None


def _positive(value: Any) -> float | None:
    number = to_number(value)
    return number if number is not None and number > 0 else None


def _fare_map(raw: Any) -> dict[str, float]:
    fares: dict[str, float] = {}
    if isinstance(raw, dict):
        for key, val in raw.items():
            number = _positive(val)
            if number is not None:
                fares[str(key).upper()[:6]] = round(number)
    return fares


def _ask(
    gs: GroundedSearch,
    topic: str,
    task: str,
    schema: str,
    key_parts: tuple,
    ttl: int,
    normalise: Callable[[dict], dict],
    max_tokens: int = 3500,
) -> dict:
    result = gs.research(
        topic=topic,
        task=task,
        schema=schema,
        cache_key=make_cache_key(topic, *key_parts),
        ttl_seconds=ttl,
        max_tokens=max_tokens,
    )
    return {
        "data": normalise(result["data"]),
        "sources": result["sources"],
        "queries": result["queries"],
        "grounded": result["grounded"],
        "fetched_at": result["fetched_at"],
        "stale": result["stale"],
    }


def run_parallel(tasks: dict[str, Callable[[], dict]], max_workers: int = 6) -> tuple[dict, dict]:
    """Run research callables concurrently.

    Args:
        tasks: Mapping of name to a zero-argument callable.
        max_workers: Thread pool size.

    Returns:
        Tuple ``(results, errors)`` keyed by task name.
    """
    results: dict[str, dict] = {}
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, future in futures.items():
            try:
                results[name] = future.result()
            except Exception as exc:  # one failed topic must not sink the agent
                logger.warning("Research task %s failed: %s", name, exc)
                errors[name] = str(exc)[:300]
    return results, errors


def merge_sources(*groups: list[dict]) -> list[dict]:
    """Deduplicate source lists by URL, keeping order."""
    seen: dict[str, dict] = {}
    for group in groups:
        for source in group or []:
            seen.setdefault(source["url"], source)
    return list(seen.values())


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------

_TRANSFER_SCHEMA = (
    '{"mode": "taxi|bus|train|auto", "distance_km": 0, "cost_inr": 0, '
    '"duration_hours": 0, "description": "how to get from the station/airport to the destination"}'
)


def _norm_transfer(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    cost = _positive(raw.get("cost_inr"))
    hours = to_hours(raw.get("duration_hours")) or None
    distance = _positive(raw.get("distance_km"))
    if cost is None and hours is None and distance is None:
        return None
    return {
        "mode": clean(raw.get("mode"), 30),
        "distance_km": distance,
        "cost_inr": round(cost) if cost is not None else None,
        "duration_hours": hours,
        "description": clean(raw.get("description")),
    }


def _hub(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"name": clean(raw.get("name"), 80), "code": clean(raw.get("code"), 10)}


def research_trains(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Real Indian Railways options, stations and fares."""
    task = (
        f"Find real Indian Railways train options for travelling from {ctx.source_label} to "
        f"{ctx.destination_label} on {ctx.start.isoformat()}.\n"
        f"- Identify the right stations with station codes. If {ctx.destination} has no railway "
        f"station, use the nearest railhead and describe the onward transfer to {ctx.destination}.\n"
        "- If no direct train exists, list the best trains to the nearest practical railhead.\n"
        "- List up to 6 distinct trains that really run (real train numbers) with departure and "
        "arrival time at those stations (24h HH:MM), duration, days of operation and the current "
        "base fare in INR for each class the train has (SL, 3A, 2A, 1A, CC, EC, 2S).\n"
        "- Include Vande Bharat, Rajdhani, Shatabdi or Duronto services when they serve the route."
    )
    schema = (
        '{"origin_station": {"name": "", "code": ""}, '
        '"destination_station": {"name": "", "code": "", "is_nearest_railhead": false}, '
        f'"transfer_to_destination": {_TRANSFER_SCHEMA}, "direct_train_available": true, '
        '"trains": [{"number": "", "name": "", "departure": "HH:MM", "arrival": "HH:MM", '
        '"duration_hours": 0, "runs_on": "Daily or day list", "fares_inr": {"SL": 0, "3A": 0, "2A": 0}}], '
        '"notes": ""}'
    )

    def normalise(raw: dict) -> dict:
        trains = []
        for t in raw.get("trains") or []:
            if not isinstance(t, dict) or not (t.get("number") or t.get("name")):
                continue
            trains.append({
                "number": clean(t.get("number"), 12),
                "name": clean(t.get("name"), 80),
                "departure": to_clock(t.get("departure")),
                "arrival": to_clock(t.get("arrival")),
                "duration_hours": to_hours(t.get("duration_hours")),
                "runs_on": clean(t.get("runs_on"), 60),
                "fares_inr": _fare_map(t.get("fares_inr")),
            })
        return {
            "origin_station": _hub(raw.get("origin_station")),
            "destination_station": {
                **_hub(raw.get("destination_station")),
                "is_nearest_railhead": bool((raw.get("destination_station") or {}).get("is_nearest_railhead")),
            },
            "transfer": _norm_transfer(raw.get("transfer_to_destination")),
            "direct_available": bool(raw.get("direct_train_available", bool(trains))),
            "trains": trains[:6],
            "notes": clean(raw.get("notes"), 300),
        }

    return _ask(gs, "trains", task, schema, (ctx.source, ctx.destination, ctx.start), TRANSPORT_TTL, normalise)


def research_flights(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Real domestic flight options and typical fares."""
    task = (
        f"Find real domestic flight options from {ctx.source_label} to {ctx.destination_label} for "
        f"{ctx.start.isoformat()}.\n"
        f"- If {ctx.destination} has no commercial airport, use the nearest airport within about "
        "150 km and describe the ground transfer to the destination.\n"
        "- Give up to 5 real flights (airline, flight number when known, departure/arrival times in "
        "24h HH:MM, duration, number of stops) with the typical current one-way economy fare in INR.\n"
        "- If there is no practical flight option (no airport in range, or the trip is short enough "
        "that road or rail is clearly better), return an empty flights list."
    )
    schema = (
        '{"origin_airport": {"name": "", "code": ""}, '
        '"destination_airport": {"name": "", "code": ""}, '
        f'"transfer_to_destination": {_TRANSFER_SCHEMA}, '
        '"flights": [{"airline": "", "flight_number": "", "departure": "HH:MM", "arrival": "HH:MM", '
        '"duration_hours": 0, "stops": 0, "fare_inr": 0}], "notes": ""}'
    )

    def normalise(raw: dict) -> dict:
        flights = []
        for f in raw.get("flights") or []:
            if not isinstance(f, dict) or not f.get("airline"):
                continue
            flights.append({
                "airline": clean(f.get("airline"), 40),
                "flight_number": clean(f.get("flight_number"), 12),
                "departure": to_clock(f.get("departure")),
                "arrival": to_clock(f.get("arrival")),
                "duration_hours": to_hours(f.get("duration_hours")),
                "stops": int(to_number(f.get("stops")) or 0),
                "fare_inr": round(_positive(f.get("fare_inr"))) if _positive(f.get("fare_inr")) else None,
            })
        nonstop = [f["duration_hours"] for f in flights if not f["stops"] and f["duration_hours"]]
        if nonstop:  # drop absurd multi-stop itineraries when a non-stop flight exists
            flights = [f for f in flights if not f["stops"] or (f["duration_hours"] or 99) <= 3 * min(nonstop)]
        return {
            "origin_airport": _hub(raw.get("origin_airport")),
            "destination_airport": _hub(raw.get("destination_airport")),
            "transfer": _norm_transfer(raw.get("transfer_to_destination")),
            "flights": flights[:5],
            "notes": clean(raw.get("notes"), 300),
        }

    return _ask(gs, "flights", task, schema, (ctx.source, ctx.destination, ctx.start), TRANSPORT_TTL, normalise)


def research_road(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Road distance, intercity buses and taxi cost."""
    task = (
        f"Find road travel information from {ctx.source_label} to {ctx.destination_label} for "
        f"{ctx.start.isoformat()}.\n"
        "- Give the road distance and normal driving time.\n"
        "- List up to 4 real intercity bus services (state transport or private operators found on "
        "redBus/Abhibus/TSRTC-type sites) with departure/arrival times, bus type and current fare in INR.\n"
        "- Give the typical one-way outstation taxi cost for a 4-seat sedan in INR."
    )
    schema = (
        '{"distance_km": 0, "drive_hours": 0, "taxi_one_way_inr": 0, '
        '"buses": [{"operator": "", "bus_type": "AC Sleeper / Volvo / Seater", "departure": "HH:MM", '
        '"arrival": "HH:MM", "duration_hours": 0, "fare_inr": 0}], "notes": ""}'
    )

    def normalise(raw: dict) -> dict:
        buses = []
        for b in raw.get("buses") or []:
            if not isinstance(b, dict) or not b.get("operator"):
                continue
            buses.append({
                "operator": clean(b.get("operator"), 60),
                "bus_type": clean(b.get("bus_type"), 40),
                "departure": to_clock(b.get("departure")),
                "arrival": to_clock(b.get("arrival")),
                "duration_hours": to_hours(b.get("duration_hours")),
                "fare_inr": round(_positive(b.get("fare_inr"))) if _positive(b.get("fare_inr")) else None,
            })
        taxi = _positive(raw.get("taxi_one_way_inr"))
        return {
            "distance_km": _positive(raw.get("distance_km")),
            "drive_hours": to_hours(raw.get("drive_hours")),
            "taxi_one_way_inr": round(taxi) if taxi else None,
            "buses": buses[:4],
            "notes": clean(raw.get("notes"), 300),
        }

    return _ask(gs, "road", task, schema, (ctx.source, ctx.destination, ctx.start), TRANSPORT_TTL, normalise)


def _arrival_offset(departure: str | None, duration: float | None) -> int:
    """Days between departure and arrival (0 = same day)."""
    if not departure or duration is None:
        return 0
    hour, minute = (int(x) for x in departure.split(":"))
    return int((hour * 60 + minute + duration * 60) // 1440)


def build_transport_options(
    ctx: TripContext,
    trains: dict | None,
    flights: dict | None,
    road: dict | None,
) -> dict:
    """Combine train, flight and road answers into one option list.

    Args:
        ctx: Trip context.
        trains: Result of :func:`research_trains` (or ``None`` if it failed).
        flights: Result of :func:`research_flights` (or ``None``).
        road: Result of :func:`research_road` (or ``None``).

    Returns:
        Dict with ``options`` (each priced per person unless ``fare_unit`` is
        ``per_vehicle``), ``route`` facts and ``hubs``.
    """
    options: list[dict] = []
    hubs: dict[str, Any] = {}

    if trains:
        t = trains["data"]
        hubs["origin_station"], hubs["destination_station"] = t["origin_station"], t["destination_station"]
        transfer = t["transfer"]
        for train in t["trains"]:
            fares = train["fares_inr"]
            options.append({
                "id": f"train-{train['number'] or train['name']}",
                "mode": "train",
                "name": train["name"],
                "number": train["number"],
                "from": t["origin_station"]["name"] or ctx.source,
                "to": t["destination_station"]["name"] or ctx.destination,
                "departure": train["departure"],
                "arrival": train["arrival"],
                "duration_hours": train["duration_hours"],
                "arrival_day_offset": _arrival_offset(train["departure"], train["duration_hours"]),
                "fares_by_class": fares,
                "fare_inr": min(fares.values()) if fares else None,
                "fare_unit": "per_person",
                "frequency": train["runs_on"],
                "transfer": transfer,
            })

    if flights:
        f = flights["data"]
        hubs["origin_airport"], hubs["destination_airport"] = f["origin_airport"], f["destination_airport"]
        for flight in f["flights"]:
            options.append({
                "id": f"flight-{flight['flight_number'] or flight['airline']}",
                "mode": "flight",
                "name": flight["airline"],
                "number": flight["flight_number"],
                "from": f["origin_airport"]["name"] or ctx.source,
                "to": f["destination_airport"]["name"] or ctx.destination,
                "departure": flight["departure"],
                "arrival": flight["arrival"],
                "duration_hours": flight["duration_hours"],
                "arrival_day_offset": _arrival_offset(flight["departure"], flight["duration_hours"]),
                "fares_by_class": {"ECO": flight["fare_inr"]} if flight["fare_inr"] else {},
                "fare_inr": flight["fare_inr"],
                "fare_unit": "per_person",
                "frequency": f"{flight['stops']} stop(s)" if flight["stops"] else "Non-stop",
                "transfer": f["transfer"],
            })

    route: dict[str, Any] = {}
    if road:
        r = road["data"]
        route = {"distance_km": r["distance_km"], "drive_hours": r["drive_hours"], "notes": r["notes"]}
        for bus in r["buses"]:
            options.append({
                "id": f"bus-{bus['operator']}-{bus['departure']}",
                "mode": "bus",
                "name": bus["operator"],
                "number": None,
                "from": ctx.source,
                "to": ctx.destination,
                "departure": bus["departure"],
                "arrival": bus["arrival"],
                "duration_hours": bus["duration_hours"],
                "arrival_day_offset": _arrival_offset(bus["departure"], bus["duration_hours"]),
                "fares_by_class": {"BUS": bus["fare_inr"]} if bus["fare_inr"] else {},
                "fare_inr": bus["fare_inr"],
                "fare_unit": "per_person",
                "frequency": bus["bus_type"],
                "transfer": None,
            })
        if r["taxi_one_way_inr"]:
            options.append({
                "id": "car-taxi",
                "mode": "car",
                "name": "Outstation taxi (4-seat sedan)",
                "number": None,
                "from": ctx.source,
                "to": ctx.destination,
                "departure": None,
                "arrival": None,
                "duration_hours": r["drive_hours"],
                "arrival_day_offset": 0,
                "fares_by_class": {"CAB": r["taxi_one_way_inr"]},
                "fare_inr": r["taxi_one_way_inr"],
                "fare_unit": "per_vehicle",
                "frequency": "On demand",
                "transfer": None,
            })

    return {"options": _drop_fare_outliers(options), "route": route, "hubs": hubs}


def _drop_fare_outliers(options: list[dict], factor: float = 3.0) -> list[dict]:
    """Remove options whose fare is implausibly high versus the same mode's median.

    Web pages occasionally list a package price or a surge fare next to a
    normal fare. When at least three options of a mode are priced, anything
    above ``factor`` times the median is discarded.
    """
    kept = []
    for option in options:
        peers = sorted(
            o["fare_inr"] for o in options
            if o["mode"] == option["mode"] and o.get("fare_inr") and o.get("fare_unit") == option.get("fare_unit")
        )
        if option.get("fare_inr") and len(peers) >= 3:
            median = peers[len(peers) // 2]
            if option["fare_inr"] > factor * median:
                logger.info("Dropping outlier %s fare %s (median %s)", option["mode"], option["fare_inr"], median)
                continue
        kept.append(option)
    return kept


# ---------------------------------------------------------------------------
# Stays and local costs
# ---------------------------------------------------------------------------


def research_stays(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Real places to stay with current nightly rates."""
    task = (
        f"Find real places to stay in {ctx.destination_label} for {ctx.start.isoformat()} to "
        f"{ctx.end.isoformat()} ({ctx.nights} night(s), {ctx.travelers} traveller(s)).\n"
        "Return 6 to 8 properties that actually exist (names as on Booking.com, MakeMyTrip, Google Maps "
        "or TripAdvisor) covering budget (hostel, lodge, guest house), mid-range and premium. Include at "
        "least two budget options if any exist.\n"
        f"IMPORTANT: cost_per_night_inr must be the price for ONE night for ONE double room. Booking sites "
        f"often show the total for the whole stay or for several guests: divide by {max(ctx.nights, 1)} night(s) "
        "and by the number of rooms so the figure is per night per room. Give the guest rating out of 5."
    )
    schema = (
        '{"stays": [{"name": "", "type": "hotel|hostel|homestay|resort|guesthouse", '
        '"area": "locality", "price_band": "budget|mid|premium", "cost_per_night_inr": 0, '
        '"rating": 0.0, "highlights": ["short phrase"]}], "notes": ""}'
    )

    def normalise(raw: dict) -> dict:
        stays = []
        for s in raw.get("stays") or []:
            if not isinstance(s, dict) or not s.get("name"):
                continue
            price = _positive(s.get("cost_per_night_inr"))
            stay_type = str(s.get("type") or "hotel").lower().replace(" ", "")
            stay_type = {"guesthouse": "guesthouse", "lodge": "guesthouse", "bnb": "homestay"}.get(stay_type, stay_type)
            rating = to_number(s.get("rating"))
            stays.append({
                "name": clean(s.get("name"), 80),
                "type": stay_type if stay_type in STAY_TYPES else "hotel",
                "area": clean(s.get("area"), 60),
                "price_band": str(s.get("price_band") or "").lower() or None,
                "cost_per_night_inr": round(price) if price else None,
                "rating": round(rating, 1) if rating is not None and 0 < rating <= 5 else None,
                "highlights": [clean(h, 60) for h in (s.get("highlights") or [])[:3] if clean(h, 60)],
            })
        stays = _drop_stay_outliers(stays)
        _assign_price_bands(stays)
        return {"stays": stays[:8], "notes": clean(raw.get("notes"), 300)}

    return _ask(gs, "stays", task, schema, (ctx.destination, ctx.start, ctx.end), STAY_TTL, normalise)


def _drop_stay_outliers(stays: list[dict], factor: float = 5.0) -> list[dict]:
    """Drop rates that are far above the median (usually a whole-stay total, not a nightly rate)."""
    priced = sorted(s["cost_per_night_inr"] for s in stays if s["cost_per_night_inr"])
    if len(priced) < 4:
        return stays
    median = priced[len(priced) // 2]
    return [s for s in stays if not s["cost_per_night_inr"] or s["cost_per_night_inr"] <= factor * median]


def _assign_price_bands(stays: list[dict]) -> None:
    priced = sorted(s["cost_per_night_inr"] for s in stays if s["cost_per_night_inr"])
    if not priced:
        return
    low = priced[len(priced) // 3]
    high = priced[(2 * len(priced)) // 3]
    for s in stays:
        price = s["cost_per_night_inr"]
        if price is None:
            continue
        if s["price_band"] not in {"budget", "mid", "premium"}:
            s["price_band"] = "budget" if price <= low else "premium" if price > high and len(priced) > 2 else "mid"


def research_local_costs(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Typical day-to-day costs at the destination."""
    task = (
        f"Find typical current day-to-day travel costs in {ctx.destination_label}, India, as a tourist "
        f"visiting around {ctx.start.strftime('%B %Y')}.\n"
        "- Food: what one person spends on three meals a day on a budget (street food, local meals), "
        "mid-range (sit-down restaurants) and premium level.\n"
        "- Local transport per day: per person using autos/buses on a budget, and the cost of a private "
        "cab or taxi for a full day for the whole vehicle.\n"
        "- Average entry fees and activity spend per person per day for typical sightseeing."
    )
    schema = (
        '{"food_per_person_per_day_inr": {"budget": 0, "mid": 0, "premium": 0}, '
        '"local_transport": {"budget_per_person_per_day_inr": 0, "cab_full_day_inr": 0, "notes": ""}, '
        '"activity_spend_per_person_per_day_inr": {"budget": 0, "mid": 0}, "notes": ""}'
    )

    def normalise(raw: dict) -> dict:
        food = raw.get("food_per_person_per_day_inr") or {}
        local = raw.get("local_transport") or {}
        act = raw.get("activity_spend_per_person_per_day_inr") or {}
        return {
            "food_per_person_per_day_inr": {k: _positive(food.get(k)) for k in ("budget", "mid", "premium")},
            "local_transport": {
                "budget_per_person_per_day_inr": _positive(local.get("budget_per_person_per_day_inr")),
                "cab_full_day_inr": _positive(local.get("cab_full_day_inr")),
                "notes": clean(local.get("notes"), 200),
            },
            "activity_spend_per_person_per_day_inr": {k: _positive(act.get(k)) for k in ("budget", "mid")},
            "notes": clean(raw.get("notes"), 300),
        }

    return _ask(gs, "local_costs", task, schema, (ctx.destination, ctx.start.strftime("%Y-%m")), GUIDE_TTL, normalise, 2000)


# ---------------------------------------------------------------------------
# Experiences
# ---------------------------------------------------------------------------


def normalise_activity_type(value: Any) -> str:
    """Map free-form categories onto the supported activity types."""
    text = str(value or "").lower().strip()
    if text in ACTIVITY_TYPES:
        return text
    for key, mapped in _TYPE_ALIASES.items():
        if key in text:
            return mapped
    return "sightseeing"


def research_attractions(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Real attractions with fees, timings and best time of day."""
    interests = ", ".join(sorted(set(ctx.preferences + ctx.interests))) or "general sightseeing"
    must = f" The traveller specifically wants: {', '.join(ctx.must_do)}." if ctx.must_do else ""
    task = (
        f"Find the best real things to see and do in and around {ctx.destination_label} (within about "
        f"60 km) for a {ctx.num_days}-day trip. Traveller interests: {interests}.{must}\n"
        "Return 8 to 12 real places that currently exist and are open to visitors. For each give what "
        "makes it worth visiting, the area, the current entry fee per person in INR (0 if free), opening "
        "hours, how many hours to allow, the best time of day and any weekly closing day."
    )
    schema = (
        '{"attractions": [{"name": "", "type": "culture|sightseeing|adventure|relaxation|shopping|food", '
        '"description": "one or two sentences", "area": "", "entry_fee_inr": 0, "opening_hours": "", '
        '"time_needed_hours": 0, "best_time_of_day": "morning|afternoon|evening|any", "closed_on": ""}]}'
    )

    def normalise(raw: dict) -> dict:
        items = []
        for a in raw.get("attractions") or []:
            if not isinstance(a, dict) or not a.get("name"):
                continue
            fee = to_number(a.get("entry_fee_inr"))
            items.append({
                "name": clean(a.get("name"), 100),
                "type": normalise_activity_type(a.get("type")),
                "description": clean(a.get("description"), 300),
                "area": clean(a.get("area"), 80),
                "cost_inr": round(fee) if fee is not None and fee >= 0 else None,
                "opening_hours": clean(a.get("opening_hours"), 80),
                "time_needed_hours": to_hours(a.get("time_needed_hours")),
                "best_time_of_day": clean(a.get("best_time_of_day"), 12) or "any",
                "closed_on": clean(a.get("closed_on"), 40),
            })
        return {"attractions": items[:12]}

    return _ask(gs, "attractions", task, schema, (ctx.destination, ",".join(ctx.preferences + ctx.interests), ctx.num_days), GUIDE_TTL, normalise)


def research_food(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Real local dishes and eateries."""
    task = (
        f"Find the signature local dishes and the best real eateries in {ctx.destination_label}: street "
        "food spots, famous local restaurants and any must-try regional specialities. Give the area and the "
        "typical cost per person in INR for each."
    )
    schema = (
        '{"food": [{"name": "eatery or market name", "what_to_try": "dish names", "area": "", '
        '"cost_per_person_inr": 0, "meal": "breakfast|lunch|dinner|snack"}]}'
    )

    def normalise(raw: dict) -> dict:
        items = []
        for f in raw.get("food") or []:
            if not isinstance(f, dict) or not f.get("name"):
                continue
            cost = to_number(f.get("cost_per_person_inr"))
            items.append({
                "name": clean(f.get("name"), 100),
                "type": "food",
                "description": clean(f.get("what_to_try"), 200),
                "area": clean(f.get("area"), 80),
                "cost_inr": round(cost) if cost is not None and cost >= 0 else None,
                "best_time_of_day": {"breakfast": "morning", "lunch": "afternoon", "dinner": "evening"}.get(
                    str(f.get("meal") or "").lower(), "any"),
            })
        return {"food": items[:8]}

    return _ask(gs, "food", task, schema, (ctx.destination,), GUIDE_TTL, normalise, 2000)


def research_coordinates(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Latitude and longitude of the destination (spelling-proof geocoding)."""
    task = (
        f"What are the latitude and longitude of {ctx.destination_label}, India? Many Indian places have "
        "several spellings; return the town centre of the place the traveller means."
    )
    schema = '{"name": "official name", "latitude": 0.0, "longitude": 0.0}'

    def normalise(raw: dict) -> dict:
        lat, lon = to_number(raw.get("latitude")), to_number(raw.get("longitude"))
        in_india = lat is not None and lon is not None and 6 <= lat <= 37.5 and 68 <= lon <= 98
        return {"name": clean(raw.get("name"), 80), "latitude": lat if in_india else None, "longitude": lon if in_india else None}

    return _ask(gs, "coordinates", task, schema, (ctx.destination, ctx.destination_state), 30 * 24 * 3600, normalise, 600)


def research_climate(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Typical weather for the travel month (used only if Open-Meteo fails)."""
    task = (
        f"Find the typical weather in {ctx.destination_label}, India, in {ctx.start.strftime('%B')}: "
        "average daytime high and night low in Celsius, how likely rain is on a given day (percent) "
        "and the usual conditions."
    )
    schema = '{"temp_max_c": 0, "temp_min_c": 0, "rain_chance_pct": 0, "conditions": "", "notes": ""}'

    def normalise(raw: dict) -> dict:
        return {
            "temp_max_c": to_number(raw.get("temp_max_c")),
            "temp_min_c": to_number(raw.get("temp_min_c")),
            "rain_chance_pct": to_number(raw.get("rain_chance_pct")),
            "conditions": clean(raw.get("conditions"), 80),
            "notes": clean(raw.get("notes"), 200),
        }

    return _ask(gs, "climate", task, schema, (ctx.destination, ctx.start.strftime("%Y-%m")), GUIDE_TTL, normalise, 1000)


def research_events(gs: GroundedSearch, ctx: TripContext) -> dict:
    """Festivals and events that fall inside the travel dates."""
    task = (
        f"Find real festivals, fairs, concerts or notable local events in or near {ctx.destination_label} "
        f"between {ctx.start.isoformat()} and {ctx.end.isoformat()}. Include major religious festivals "
        "and temple events that affect crowds or closures. If nothing is scheduled, return an empty list."
    )
    schema = '{"events": [{"name": "", "date": "YYYY-MM-DD", "description": "", "location": ""}]}'

    def normalise(raw: dict) -> dict:
        events = []
        for e in raw.get("events") or []:
            if not isinstance(e, dict) or not e.get("name"):
                continue
            day = clean(e.get("date"), 10)
            if day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                day = None
            if day and not (ctx.start.isoformat() <= day <= ctx.end.isoformat()):
                continue  # the model sometimes returns events from other dates
            events.append({
                "name": clean(e.get("name"), 100),
                "date": day,
                "description": clean(e.get("description"), 250),
                "location": clean(e.get("location"), 100),
            })
        return {"events": events[:6]}

    return _ask(gs, "events", task, schema, (ctx.destination, ctx.start, ctx.end), GUIDE_TTL, normalise, 1500)
