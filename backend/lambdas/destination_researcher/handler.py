"""Destination Researcher Agent Lambda handler.

Finds REAL ways to get from the traveller's starting city to the destination
and real places to stay, by searching the live web through Amazon Nova Web
Grounding:

* trains (real train numbers, timings and class fares),
* domestic flights (and the airport transfer),
* intercity buses and outstation taxis,
* hotels, hostels and homestays with current nightly rates.

Runtime: Python 3.12
Trigger: Step Functions parallel branch
Timeout: 120 seconds

Environment variables:
    ITINERARY_TABLE_NAME: DynamoDB ItineraryStore table name.
    CIRCUIT_BREAKER_TABLE_NAME: DynamoDB CircuitBreakerTable name.
    ARTIFACT_BUCKET_NAME: S3 bucket used for the research cache.
"""

import logging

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

AGENT_KEY = "destination_researcher"


def research_destination(gs, ctx: TripContext) -> dict:
    """Run all destination research in parallel and assemble the output.

    Args:
        gs: A :class:`GroundedSearch` client.
        ctx: The trip context.

    Returns:
        DestinationOutput dict.

    Raises:
        RuntimeError: If neither transport nor stays could be researched.
    """
    results, errors = research.run_parallel({
        "trains": lambda: research.research_trains(gs, ctx),
        "flights": lambda: research.research_flights(gs, ctx),
        "road": lambda: research.research_road(gs, ctx),
        "stays": lambda: research.research_stays(gs, ctx),
    }, max_workers=4)

    transport = research.build_transport_options(
        ctx, results.get("trains"), results.get("flights"), results.get("road"),
    )
    stays = results.get("stays", {}).get("data", {}).get("stays", [])

    if not transport["options"] and not stays:
        raise RuntimeError(f"Destination research returned no usable data: {errors}")

    notices = []
    for topic, label in (("trains", "train"), ("flights", "flight"), ("road", "bus and taxi"), ("stays", "accommodation")):
        if topic in errors:
            notices.append(research_notice("destination_researcher", f"Live {label} data could not be retrieved."))
    if not any(o["mode"] == "train" for o in transport["options"]) and "trains" in results:
        notes = results["trains"]["data"].get("notes")
        notices.append(research_notice("destination_researcher", f"No train options found. {notes or ''}".strip()))
    if any(r.get("stale") for r in results.values()):
        notices.append(research_notice("destination_researcher", "Some fares are from a recent cached search and may have changed."))
    if any(not r.get("grounded", True) for r in results.values()):
        notices.append(research_notice("destination_researcher", "Some results could not be verified against web sources."))

    sources = research.merge_sources(*(r["sources"] for r in results.values()))
    fetched = [r["fetched_at"] for r in results.values() if r.get("fetched_at")]

    return {
        "agent": AGENT_KEY,
        "is_fallback": False,
        "origin": {"name": ctx.source, "state": ctx.source_state},
        "destination": {"name": ctx.destination, "state": ctx.destination_state},
        "route": transport["route"],
        "hubs": transport["hubs"],
        "transport_options": transport["options"],
        "accommodations": stays,
        "notices": notices,
        "data_gaps": sorted(errors),
        "sources": sources,
        "fetched_at": max(fetched) if fetched else None,
    }


def handler(event, context):
    """Lambda entry point invoked by Step Functions.

    Args:
        event: ``{"itinerary_id": ..., "trip_request": {...}}`` where the trip
            request has already been resolved.
        context: Lambda context (unused).

    Returns:
        DestinationOutput dict.
    """
    itinerary_id = event["itinerary_id"]
    ctx = TripContext.from_trip_request(event["trip_request"])
    table = get_table()
    update_agent_status(table, itinerary_id, AGENT_KEY, "running")

    try:
        output = research_destination(make_grounded_search(get_cb_table()), ctx)
        update_agent_status(table, itinerary_id, AGENT_KEY, "completed")
        return output
    except Exception:
        logger.exception("Destination Researcher agent failed")
        update_agent_status(table, itinerary_id, AGENT_KEY, "failed")
        raise
