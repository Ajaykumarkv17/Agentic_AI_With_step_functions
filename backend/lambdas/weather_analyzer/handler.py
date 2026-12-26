"""Weather Analyzer Agent Lambda handler.

Uses REAL weather data from Open-Meteo:

* dates within the 16-day forecast window get the actual forecast,
* later dates get the average of the same dates in the previous three years,
  labelled ``historical_average`` so the UI never presents it as a forecast.

If Open-Meteo is unreachable, typical monthly weather is researched on the
web instead and the output is flagged ``is_fallback``.

Runtime: Python 3.12
Trigger: Step Functions parallel branch
Timeout: 60 seconds

Environment variables:
    ITINERARY_TABLE_NAME: DynamoDB ItineraryStore table name.
    CIRCUIT_BREAKER_TABLE_NAME: DynamoDB CircuitBreakerTable name.
    ARTIFACT_BUCKET_NAME: S3 bucket used for caching.
"""

import logging
from datetime import date, timedelta

from backend.shared import open_meteo, research
from backend.shared.agent_runtime import (
    get_cb_table,
    get_table,
    make_grounded_search,
    research_notice,
    update_agent_status,
)
from backend.shared.api_client import ApiClient
from backend.shared.circuit_breaker import CircuitBreaker
from backend.shared.trip_context import TripContext

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

AGENT_KEY = "weather_analyzer"
OPEN_METEO_SOURCE = {"url": "https://open-meteo.com", "domain": "open-meteo.com"}

HEAVY_RAIN_PCT = 60
HEAVY_RAIN_MM = 10
HOT_C = 36
COLD_C = 12


def _compute_monsoon_warning(start_date: str, end_date: str) -> bool:
    """True if any travel date falls between 1 June and 30 September."""
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    current = start
    while current <= end:
        if 6 <= current.month <= 9:
            return True
        current += timedelta(days=1)
    return False


def build_advisories(days: list[dict]) -> tuple[list[str], list[str]]:
    """Derive advisories and packing suggestions from daily weather.

    Args:
        days: Daily forecast entries.

    Returns:
        Tuple ``(advisories, packing_suggestions)``.
    """
    advisories: list[str] = []
    packing: list[str] = []
    if not days:
        return advisories, packing

    wet = [d for d in days if (d["precipitation_pct"] or 0) >= HEAVY_RAIN_PCT or (d["precipitation_mm"] or 0) >= HEAVY_RAIN_MM]
    if wet:
        dates = ", ".join(d["date"][5:] for d in wet[:4])
        advisories.append(f"Rain is likely on {dates} (MM-DD). Keep indoor options ready for those days.")
        packing += ["Compact umbrella or rain jacket", "Quick-dry footwear"]
    elif any((d["precipitation_pct"] or 0) >= 30 for d in days):
        packing.append("Light rain jacket or umbrella")

    hottest = max((d["temp_max_c"] or 0) for d in days)
    coldest = min((d["temp_min_c"] if d["temp_min_c"] is not None else 99) for d in days)
    if hottest >= HOT_C:
        advisories.append(f"Daytime highs reach about {hottest:.0f}\u00b0C. Plan outdoor sightseeing before 11 am or after 4 pm and drink plenty of water.")
        packing += ["Sunscreen and sunglasses", "Light cotton clothing", "Reusable water bottle"]
    elif hottest >= 30:
        packing += ["Light breathable clothing", "Sunscreen"]
    if coldest <= COLD_C:
        advisories.append(f"Nights drop to about {coldest:.0f}\u00b0C. Carry warm layers.")
        packing += ["Warm jacket", "Thermal innerwear"]
    elif coldest <= 18:
        packing.append("A light jacket or sweater for evenings")

    seen: set[str] = set()
    return advisories, [p for p in packing if not (p in seen or seen.add(p))]


def _fetcher(api_client: ApiClient):
    def fetch(url: str, cache_key: str) -> dict:
        return api_client.get_json(url=url, cache_key=cache_key, timeout=10)
    return fetch


def _typical_days(ctx: TripContext, climate: dict) -> list[dict]:
    """Expand a typical-month answer into one entry per day."""
    return [
        {
            "date": (ctx.start + timedelta(days=i)).isoformat(),
            "temp_min_c": climate["temp_min_c"],
            "temp_max_c": climate["temp_max_c"],
            "precipitation_pct": climate["rain_chance_pct"],
            "precipitation_mm": None,
            "wind_kmh": None,
            "conditions": climate["conditions"] or "Typical seasonal weather",
            "basis": "typical_month",
        }
        for i in range(ctx.num_days)
    ]


def analyze_weather(ctx: TripContext, fetch, gs=None) -> dict:
    """Build the WeatherOutput for a trip.

    Args:
        ctx: Trip context.
        fetch: Callable ``(url, cache_key) -> dict`` for Open-Meteo requests.
        gs: Optional grounded search client for the fallback path.

    Returns:
        WeatherOutput dict.
    """
    notices: list[dict] = []
    is_fallback = False
    location = None
    sources = [OPEN_METEO_SOURCE]
    try:
        location = open_meteo.geocode(ctx.destination, fetch, ctx.destination_state or None)
        if location is None and gs is not None:
            # Open-Meteo does not know every spelling (Virudhunagar vs Virudunagar); ask the web.
            coords = research.research_coordinates(gs, ctx)["data"]
            if coords["latitude"] is not None:
                location = {
                    "name": coords["name"] or ctx.destination, "state": ctx.destination_state or None,
                    "latitude": coords["latitude"], "longitude": coords["longitude"], "timezone": "Asia/Kolkata",
                }
        if location is None:
            raise LookupError(f"Could not geocode {ctx.destination}")
        days = open_meteo.daily_weather(location["latitude"], location["longitude"], ctx.start, ctx.end, fetch)
        if not days:
            raise LookupError("Open-Meteo returned no daily data")
    except Exception as exc:
        logger.warning("Open-Meteo path failed (%s); researching typical climate", exc)
        if gs is None:
            raise
        climate = research.research_climate(gs, ctx)
        days = _typical_days(ctx, climate["data"])
        sources = climate["sources"]
        is_fallback = True
        notices.append(research_notice(AGENT_KEY, "Live forecast data was unavailable; typical weather for the month is shown."))

    bases = {d["basis"] for d in days}
    data_basis = bases.pop() if len(bases) == 1 else "mixed"
    if "historical_average" in {d["basis"] for d in days}:
        notices.append(research_notice(
            AGENT_KEY,
            "Your dates are beyond the 16-day forecast window, so weather shows the average of the same dates in the past three years.",
        ))

    for d in days:
        d["destination"] = ctx.destination
    advisories, packing = build_advisories(days)
    rainy_share = sum(1 for d in days if (d["precipitation_pct"] or 0) >= HEAVY_RAIN_PCT) / len(days)

    return {
        "agent": AGENT_KEY,
        "is_fallback": is_fallback,
        "location": location,
        "data_basis": data_basis,
        "daily_forecasts": days,
        "advisories": advisories,
        "packing_suggestions": packing,
        "monsoon_warning": _compute_monsoon_warning(ctx.start.isoformat(), ctx.end.isoformat()) or rainy_share >= 0.5,
        "notices": notices,
        "sources": sources,
    }


def handler(event, context):
    """Lambda entry point invoked by Step Functions.

    Args:
        event: ``{"itinerary_id": ..., "trip_request": {...}}``.
        context: Lambda context (unused).

    Returns:
        WeatherOutput dict.
    """
    itinerary_id = event["itinerary_id"]
    ctx = TripContext.from_trip_request(event["trip_request"])
    table = get_table()
    update_agent_status(table, itinerary_id, AGENT_KEY, "running")

    try:
        cb_table = get_cb_table()
        client = ApiClient("openmeteo", CircuitBreaker("open_meteo_api", cb_table))
        output = analyze_weather(ctx, _fetcher(client), make_grounded_search(cb_table))
        update_agent_status(table, itinerary_id, AGENT_KEY, "completed")
        return output
    except Exception:
        logger.exception("Weather Analyzer agent failed")
        update_agent_status(table, itinerary_id, AGENT_KEY, "failed")
        raise
