"""Deterministic budget model built on real researched prices.

The numbers come from web-grounded research (fares, nightly rates, local
costs). This module only does arithmetic and selection, so the totals are
reproducible and never depend on an LLM doing sums.

Two tiers are produced:

* ``economy`` - cheapest sensible transport (sleeper/AC seat/bus), budget stay,
  street food and shared local transport.
* ``comfort`` - faster or more comfortable transport (3AC/CC/flight), a mid
  range stay, restaurant meals and private cabs.
"""

from __future__ import annotations

from typing import Any

from backend.shared.trip_context import TripContext

CONTINGENCY_RATE = 0.05
# Rupees a traveller is willing to pay to save one hour on the road.
TIME_VALUE_INR_PER_HOUR = {"economy": 25.0, "comfort": 150.0}

# Used only when the web research found no figure. Always flagged as estimated.
DEFAULT_FOOD = {"budget": 300.0, "mid": 700.0, "premium": 1400.0}
DEFAULT_LOCAL_BUDGET_PP = 150.0
DEFAULT_CAB_DAY = 2000.0
DEFAULT_ACTIVITY = {"budget": 150.0, "mid": 400.0}
DEFAULT_STAY = {"economy": 1200.0, "comfort": 3500.0}
ROAD_FARE_PER_KM = 1.6

_ECONOMY_CLASSES = ("SL", "2S", "GN", "BUS", "ECO", "CAB")
_COMFORT_CLASSES = ("3A", "CC", "2A", "EC", "3E", "ECO", "BUS", "CAB")


def option_base_fare(option: dict, tier: str) -> tuple[float | None, str | None]:
    """Pick the fare class for a tier.

    Args:
        option: Normalised transport option.
        tier: ``"economy"`` or ``"comfort"``.

    Returns:
        ``(fare, class_label)`` where fare is per person (or per vehicle when
        ``fare_unit == "per_vehicle"``), or ``(None, None)`` if unpriced.
    """
    fares = option.get("fares_by_class") or {}
    if not fares:
        return None, None
    order = _ECONOMY_CLASSES if tier == "economy" else _COMFORT_CLASSES
    for cls in order:
        if cls in fares:
            return float(fares[cls]), cls
    cls = min(fares, key=fares.get)
    return float(fares[cls]), cls


def _transfer_cost(transfer: dict | None, ctx: TripContext) -> float:
    if not transfer or not transfer.get("cost_inr"):
        return 0.0
    cost = float(transfer["cost_inr"])
    mode = str(transfer.get("mode") or "").lower()
    # Taxis are priced per vehicle; buses and autos per person.
    return cost * ctx.cabs if mode in {"taxi", "cab", "car"} else cost * ctx.travelers


def leg_cost(option: dict, tier: str, ctx: TripContext) -> dict | None:
    """Price one direction of travel for the whole group.

    Returns:
        Dict with ``fare_class``, ``fare_total_inr``, ``transfer_total_inr``,
        ``total_inr``, ``total_hours`` or ``None`` if the option is unpriced.
    """
    fare, cls = option_base_fare(option, tier)
    if fare is None:
        return None
    multiplier = ctx.cabs if option.get("fare_unit") == "per_vehicle" else ctx.travelers
    transfer = option.get("transfer")
    fare_total = fare * multiplier
    transfer_total = _transfer_cost(transfer, ctx)
    hours = (option.get("duration_hours") or 0) + ((transfer or {}).get("duration_hours") or 0)
    return {
        "fare_class": cls,
        "fare_per_person_inr": None if option.get("fare_unit") == "per_vehicle" else round(fare),
        "fare_total_inr": round(fare_total),
        "transfer_total_inr": round(transfer_total),
        "total_inr": round(fare_total + transfer_total),
        "total_hours": round(hours, 2) if hours else None,
    }


def pick_transport(options: list[dict], tier: str, ctx: TripContext) -> dict | None:
    """Choose the best option for a tier by cost plus the value of time.

    Returns:
        ``{"option": ..., "leg": ...}`` or ``None`` when nothing is priced.
    """
    best: tuple[float, dict, dict] | None = None
    for option in options:
        leg = leg_cost(option, tier, ctx)
        if leg is None:
            continue
        hours = leg["total_hours"] or (option.get("duration_hours") or 8)
        score = leg["total_inr"] / ctx.travelers + TIME_VALUE_INR_PER_HOUR[tier] * hours
        if best is None or score < best[0]:
            best = (score, option, leg)
    if best is None:
        return None
    return {"option": best[1], "leg": best[2]}


def estimate_road_transport(route: dict, ctx: TripContext) -> dict | None:
    """Fallback estimate from road distance when no priced option exists."""
    distance = (route or {}).get("distance_km")
    if not distance:
        return None
    per_person = round(distance * ROAD_FARE_PER_KM)
    option = {
        "id": "estimate-road", "mode": "bus", "name": "Intercity bus (estimated from distance)",
        "number": None, "from": ctx.source, "to": ctx.destination, "departure": None, "arrival": None,
        "duration_hours": route.get("drive_hours"), "arrival_day_offset": 0,
        "fares_by_class": {"BUS": per_person}, "fare_inr": per_person, "fare_unit": "per_person",
        "frequency": "Estimate", "transfer": None, "estimated": True,
    }
    return {"option": option, "leg": leg_cost(option, "economy", ctx)}


def pick_stay(stays: list[dict], tier: str) -> dict | None:
    """Choose a stay for a tier from researched properties."""
    priced = [s for s in stays if s.get("cost_per_night_inr")]
    if not priced:
        return None
    if tier == "economy":
        decent = [s for s in priced if s.get("rating") is None or s["rating"] >= 3.3] or priced
        return min(decent, key=lambda s: s["cost_per_night_inr"])
    # Comfort means mid-range: the best-rated mid-band property, cheaper first on ties.
    pool = (
        [s for s in priced if s.get("price_band") == "mid"]
        or [s for s in priced if s.get("price_band") == "premium"]
        or priced
    )
    return max(pool, key=lambda s: ((s.get("rating") or 0), -s["cost_per_night_inr"]))


def _value(local: dict, path: tuple, default: float, estimated: list[str], label: str) -> float:
    node: Any = local
    for key in path:
        node = (node or {}).get(key)
    if node:
        return float(node)
    estimated.append(label)
    return default


def build_tiers(
    ctx: TripContext,
    transport_options: list[dict],
    route: dict,
    stays: list[dict],
    local: dict,
) -> dict:
    """Build the economy and comfort budgets.

    Args:
        ctx: Trip context.
        transport_options: Normalised options from ``build_transport_options``.
        route: Route facts (distance etc.).
        stays: Normalised stays.
        local: Normalised local-cost research.

    Returns:
        Dict with ``budget_tiers``, ``selected_tier``, ``overage_flag``,
        ``overage_amount_inr``, ``savings_tips`` and ``estimated_fields``.
    """
    estimated: list[str] = []
    food = {
        "economy": _value(local, ("food_per_person_per_day_inr", "budget"), DEFAULT_FOOD["budget"], estimated, "food (economy)"),
        "comfort": _value(local, ("food_per_person_per_day_inr", "mid"), DEFAULT_FOOD["mid"], estimated, "food (comfort)"),
    }
    local_budget = _value(local, ("local_transport", "budget_per_person_per_day_inr"), DEFAULT_LOCAL_BUDGET_PP, estimated, "local transport (economy)")
    cab_day = _value(local, ("local_transport", "cab_full_day_inr"), DEFAULT_CAB_DAY, estimated, "local transport (comfort)")
    food_premium = _value(local, ("food_per_person_per_day_inr", "premium"), DEFAULT_FOOD["premium"], estimated, "food (premium)")
    # A single meal should not cost more than this per person (guards against bad web prices).
    meal_ceiling = {
        "economy": round(max(food["economy"], food["comfort"] * 0.6)),
        "comfort": round(max(food["comfort"], food_premium * 0.5)),
    }
    activities = {
        "economy": _value(local, ("activity_spend_per_person_per_day_inr", "budget"), DEFAULT_ACTIVITY["budget"], estimated, "activities (economy)"),
        "comfort": _value(local, ("activity_spend_per_person_per_day_inr", "mid"), DEFAULT_ACTIVITY["mid"], estimated, "activities (comfort)"),
    }

    tiers = []
    for tier in ("economy", "comfort"):
        pick = pick_transport(transport_options, tier, ctx)
        if pick is None:
            pick = estimate_road_transport(route, ctx)
            if pick is not None:
                estimated.append("transport (estimated from road distance)")
        if pick is None:
            raise ValueError("No priced transport options were found for this route")

        stay = pick_stay(stays, tier)
        stay_estimated = stay is None
        stay_rate = float(stay["cost_per_night_inr"]) if stay else DEFAULT_STAY[tier]
        if stay_estimated:
            estimated.append(f"accommodation ({tier})")

        transport_total = pick["leg"]["total_inr"] * 2  # round trip, same fare assumed for the return
        stay_total = stay_rate * ctx.rooms * ctx.nights
        food_total = food[tier] * ctx.travelers * ctx.num_days
        local_total = (
            local_budget * ctx.travelers * ctx.num_days if tier == "economy" else cab_day * ctx.cabs * ctx.num_days
        )
        activity_total = activities[tier] * ctx.travelers * ctx.num_days
        subtotal = transport_total + stay_total + food_total + local_total + activity_total
        contingency = subtotal * CONTINGENCY_RATE
        total = subtotal + contingency

        tiers.append({
            "tier": tier,
            "total_inr": round(total),
            "per_person_inr": round(total / ctx.travelers),
            "breakdown": {
                "transport": round(transport_total),
                "accommodation": round(stay_total),
                "food": round(food_total),
                "local_transport": round(local_total),
                "activities": round(activity_total),
                "contingency": round(contingency),
            },
            "assumptions": {
                "transport": {**pick["option"], "leg": pick["leg"]},
                "stay": (stay or {"name": "Typical stay (estimated)", "type": "hotel", "cost_per_night_inr": stay_rate, "estimated": True}),
                "rooms": ctx.rooms,
                "nights": ctx.nights,
                "food_per_person_per_day_inr": round(food[tier]),
                "meal_cost_ceiling_pp_inr": meal_ceiling[tier],
                "local_transport_per_day_inr": round(local_budget * ctx.travelers if tier == "economy" else cab_day * ctx.cabs),
                "activities_per_person_per_day_inr": round(activities[tier]),
            },
        })

    economy, comfort = tiers
    selected = "comfort" if ctx.budget and comfort["total_inr"] <= ctx.budget else "economy"
    over = bool(ctx.budget) and economy["total_inr"] > ctx.budget
    return {
        "budget_tiers": tiers,
        "selected_tier": selected,
        "overage_flag": over,
        "overage_amount_inr": round(economy["total_inr"] - ctx.budget) if over else 0,
        "savings_tips": savings_tips(ctx, economy, comfort, transport_options, stays, over),
        "estimated_fields": sorted(set(estimated)),
    }


def savings_tips(
    ctx: TripContext,
    economy: dict,
    comfort: dict,
    options: list[dict],
    stays: list[dict],
    over_budget: bool,
) -> list[str]:
    """Concrete, data-backed tips (no generic filler)."""
    tips: list[str] = []
    eco_transport = economy["assumptions"]["transport"]
    eco_stay = economy["assumptions"]["stay"]
    share = economy["breakdown"]["transport"] / max(economy["total_inr"], 1)

    if share > 0.4:
        tips.append(
            f"Transport is {round(share * 100)}% of the economy budget. The cheapest good option found is "
            f"{eco_transport.get('name')} ({eco_transport['leg']['fare_class']}) at about "
            f"\u20b9{eco_transport['leg']['total_inr']:,} one way for {ctx.travelers} traveller(s)."
        )
    flights = [o for o in options if o["mode"] == "flight" and o.get("fare_inr")]
    trains = [o for o in options if o["mode"] == "train" and o.get("fare_inr")]
    if flights and trains:
        gap = min(f["fare_inr"] for f in flights) - min(t["fare_inr"] for t in trains)
        if gap > 0:
            tips.append(f"Taking a train instead of a flight saves roughly \u20b9{round(gap):,} per person each way.")
    if ctx.travelers >= 3:
        tips.append("Sharing rooms (3 per room where the property allows it) and one cab for the group lowers per-person cost.")
    cheaper = sorted((s for s in stays if s.get("cost_per_night_inr")), key=lambda s: s["cost_per_night_inr"])
    if cheaper and cheaper[0]["name"] != eco_stay.get("name"):
        tips.append(f"{cheaper[0]['name']} is the lowest-priced stay found at \u20b9{cheaper[0]['cost_per_night_inr']:,} per night.")
    if over_budget:
        tips.append(
            f"Even the economy plan is about \u20b9{economy['total_inr'] - round(ctx.budget):,} over your budget. "
            "Consider fewer days, fewer travellers per room or a closer destination."
        )
    return tips[:5]
