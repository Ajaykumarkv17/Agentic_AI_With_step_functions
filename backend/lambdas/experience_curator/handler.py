"""Experience Curator Agent Lambda handler.

Finds REAL things to do at the destination by searching the live web through
Amazon Nova Web Grounding:

* attractions with current entry fees, opening hours and best time of day,
* local dishes and eateries,
* festivals and events that fall inside the travel dates.

The bundled Indian holiday calendar is cross-checked in Python so national
and regional holidays are never missed.

Runtime: Python 3.12
Trigger: Step Functions parallel branch
Timeout: 120 seconds

Environment variables:
    ITINERARY_TABLE_NAME: DynamoDB ItineraryStore table name.
    CIRCUIT_BREAKER_TABLE_NAME: DynamoDB CircuitBreakerTable name.
    ARTIFACT_BUCKET_NAME: S3 bucket used for the research cache.
"""

import json
import logging
from datetime import date
from pathlib import Path

from backend.shared import research
from backend.shared.agent_runtime import (
    get_cb_table,
    get_table,
    make_grounded_search,
    research_notice,
    update_agent_status,
)
from backend.shared.trip_context import TripContext

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

AGENT_KEY = "experience_curator"
VALID_EXPERIENCE_TYPES = research.ACTIVITY_TYPES
HOLIDAY_CALENDAR_PATH = Path(__file__).resolve().parents[2] / "reference" / "indian_holiday_calendar.json"


def _load_holiday_calendar() -> list[dict]:
    """Load the holiday calendar bundled with the Lambda package."""
    try:
        calendar = json.loads(HOLIDAY_CALENDAR_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Holiday calendar could not be loaded from %s", HOLIDAY_CALENDAR_PATH, exc_info=True)
        return []
    if isinstance(calendar, list):
        return calendar
    return calendar.get("holidays", calendar.get("entries", []))


def filter_holidays_for_dates(calendar: list[dict], start_date: str, end_date: str) -> list[dict]:
    """Return calendar entries whose date lies in ``[start_date, end_date]``.

    Done in Python, not by an LLM, so holiday inclusion is deterministic.
    """
    if not start_date or not end_date:
        return []
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        logger.warning("Invalid date format: start=%s, end=%s", start_date, end_date)
        return []

    overlapping = []
    for entry in calendar:
        try:
            entry_date = date.fromisoformat(entry.get("date", ""))
        except ValueError:
            continue
        if start <= entry_date <= end:
            overlapping.append(entry)
    return overlapping


def _holiday_events(ctx: TripContext) -> list[dict]:
    events = []
    for h in filter_holidays_for_dates(_load_holiday_calendar(), ctx.start.isoformat(), ctx.end.isoformat()):
        impact = h.get("travel_impact") or {}
        closures = ", ".join(impact.get("closures") or [])
        events.append({
            "name": h.get("name"),
            "date": h.get("date"),
            "description": (
                f"{h.get('type', '').title()} holiday ({h.get('region', 'India')}). "
                f"Transport demand: {impact.get('transport_demand', 'normal')}."
                + (f" Possible closures: {closures}." if closures else "")
            ),
            "location": h.get("region"),
            "source": "holiday_calendar",
        })
    return events


def curate_experiences(gs, ctx: TripContext) -> dict:
    """Research attractions, food and events and assemble the output.

    Args:
        gs: A :class:`GroundedSearch` client.
        ctx: Trip context.

    Returns:
        ExperienceOutput dict.

    Raises:
        RuntimeError: If no experiences could be found at all.
    """
    results, errors = research.run_parallel({
        "attractions": lambda: research.research_attractions(gs, ctx),
        "food": lambda: research.research_food(gs, ctx),
        "events": lambda: research.research_events(gs, ctx),
    }, max_workers=3)

    attractions = results.get("attractions", {}).get("data", {}).get("attractions", [])
    food = results.get("food", {}).get("data", {}).get("food", [])
    if not attractions and not food:
        raise RuntimeError(f"Experience research returned no usable data: {errors}")

    web_events = [{**e, "source": "web"} for e in results.get("events", {}).get("data", {}).get("events", [])]
    calendar_events = _holiday_events(ctx)
    known = {(e["name"] or "").lower() for e in web_events}
    events = web_events + [e for e in calendar_events if (e["name"] or "").lower() not in known]

    notices = []
    if "attractions" in errors:
        notices.append(research_notice(AGENT_KEY, "Live attraction data could not be retrieved."))
    if "food" in errors:
        notices.append(research_notice(AGENT_KEY, "Live local food data could not be retrieved."))
    if any(not r.get("grounded", True) for r in results.values()):
        notices.append(research_notice(AGENT_KEY, "Some experiences could not be verified against web sources."))

    sources = research.merge_sources(*(r["sources"] for r in results.values()))
    fetched = [r["fetched_at"] for r in results.values() if r.get("fetched_at")]
    return {
        "agent": AGENT_KEY,
        "is_fallback": False,
        "experiences": attractions + food,
        "festival_events": events,
        "notices": notices,
        "data_gaps": sorted(errors),
        "sources": sources,
        "fetched_at": max(fetched) if fetched else None,
    }


def handler(event, context):
    """Lambda entry point invoked by Step Functions.

    Args:
        event: ``{"itinerary_id": ..., "trip_request": {...}}``.
        context: Lambda context (unused).

    Returns:
        ExperienceOutput dict.
    """
    itinerary_id = event["itinerary_id"]
    ctx = TripContext.from_trip_request(event["trip_request"])
    table = get_table()
    update_agent_status(table, itinerary_id, AGENT_KEY, "running")

    try:
        output = curate_experiences(make_grounded_search(get_cb_table()), ctx)
        update_agent_status(table, itinerary_id, AGENT_KEY, "completed")
        return output
    except Exception:
        logger.exception("Experience Curator agent failed")
        update_agent_status(table, itinerary_id, AGENT_KEY, "failed")
        raise
