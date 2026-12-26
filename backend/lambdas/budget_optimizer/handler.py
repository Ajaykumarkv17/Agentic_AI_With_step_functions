"""Budget Optimizer Agent Lambda handler.

Builds an economy and a comfort budget from REAL prices:

* the transport options and stays found by the Destination Researcher,
* day-to-day costs (meals, local transport, entry fees) researched on the
  live web through Amazon Nova Web Grounding.

All arithmetic is done in Python (:mod:`backend.shared.budget_model`), so
totals are reproducible.

Runtime: Python 3.12
Trigger: Step Functions task that runs after the Destination Researcher
Timeout: 90 seconds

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
from backend.shared.budget_model import build_tiers
from backend.shared.trip_context import TripContext

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

AGENT_KEY = "budget_optimizer"


def optimize_budget(gs, ctx: TripContext, destination_output: dict) -> dict:
    """Compute budget tiers from researched prices.

    Args:
        gs: A :class:`GroundedSearch` client.
        ctx: The trip context.
        destination_output: Output of the Destination Researcher.

    Returns:
        BudgetOutput dict.

    Raises:
        ValueError: If the destination output carries no priced transport.
    """
    options = destination_output.get("transport_options") or []
    stays = destination_output.get("accommodations") or []
    route = destination_output.get("route") or {}
    if not options and not route.get("distance_km"):
        raise ValueError("Destination research has no transport options to price")

    results, errors = research.run_parallel({"local": lambda: research.research_local_costs(gs, ctx)}, max_workers=1)
    local_result = results.get("local")
    local = local_result["data"] if local_result else {}

    plan = build_tiers(ctx, options, route, stays, local)

    notices = []
    if errors:
        notices.append(research_notice(AGENT_KEY, "Local cost research failed; food and local transport use conservative estimates."))
    if plan["estimated_fields"]:
        notices.append(research_notice(
            AGENT_KEY,
            "No web figure was found for: " + ", ".join(plan["estimated_fields"]) + ". Conservative estimates were used.",
        ))

    return {
        "agent": AGENT_KEY,
        "is_fallback": False,
        **plan,
        "local_costs": local,
        "notices": notices,
        "sources": local_result["sources"] if local_result else [],
        "fetched_at": local_result["fetched_at"] if local_result else None,
    }


def handler(event, context):
    """Lambda entry point invoked by Step Functions.

    Args:
        event: ``{"itinerary_id", "trip_request", "destination_output"}``.
        context: Lambda context (unused).

    Returns:
        BudgetOutput dict.
    """
    itinerary_id = event["itinerary_id"]
    ctx = TripContext.from_trip_request(event["trip_request"])
    table = get_table()
    update_agent_status(table, itinerary_id, AGENT_KEY, "running")

    try:
        output = optimize_budget(make_grounded_search(get_cb_table()), ctx, event["destination_output"])
        update_agent_status(table, itinerary_id, AGENT_KEY, "completed")
        return output
    except Exception:
        logger.exception("Budget Optimizer agent failed")
        update_agent_status(table, itinerary_id, AGENT_KEY, "failed")
        raise
