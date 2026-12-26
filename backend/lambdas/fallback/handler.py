"""Fallback Lambda handler for failed agent recovery.

Invoked by Step Functions Catch blocks when an agent fails after all
retries. It asks Amazon Nova Lite for a clearly labelled best-effort answer
that follows the same schema as the failed agent, so the itinerary can still
be assembled. Fallback data is flagged ``is_fallback`` and the merge step
shows the user a notice.

Runtime: Python 3.12
Trigger: Step Functions Catch block
Timeout: 30 seconds

Environment variables:
    ITINERARY_TABLE_NAME: DynamoDB ItineraryStore table name.
"""

import json
import logging
import os

import boto3

from backend.shared.agent_runtime import update_agent_status
from backend.shared.grounded_search import GroundingError, extract_json
from backend.shared.prompts import build_system_prompt, build_user_message

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

FALLBACK_MODEL = "us.amazon.nova-lite-v1:0"

_COMMON_RULES = (
    "Live data is unavailable, so give conservative estimates from general knowledge. "
    "Never invent train numbers, flight numbers or the names of specific hotels: use null "
    "for anything you are not sure exists. Money is in INR. "
)

AGENT_FALLBACK_PROMPTS: dict[str, dict[str, str]] = {
    "destination_researcher": {
        "name": "Destination Researcher (Fallback)",
        "role": "Estimate how to travel from the starting city to the destination.",
        "instructions": (
            _COMMON_RULES
            + "Describe 2 to 3 realistic ways to travel (train, bus, flight, taxi) and 3 typical stay types. "
            "Respond ONLY with JSON:\n"
            '{"transport_options": [{"id": str, "mode": "train|flight|bus|car", "name": str, "number": null, '
            '"from": str, "to": str, "departure": null, "arrival": null, "duration_hours": float, '
            '"arrival_day_offset": 0, "fares_by_class": {"SL|3A|BUS|ECO|CAB": int}, "fare_inr": int, '
            '"fare_unit": "per_person|per_vehicle", "frequency": str, "transfer": null}], '
            '"accommodations": [{"name": str, "type": "hotel|hostel|homestay|guesthouse", "area": str, '
            '"price_band": "budget|mid|premium", "cost_per_night_inr": int, "rating": null}], '
            '"route": {"distance_km": float, "drive_hours": float}}'
        ),
    },
    "budget_optimizer": {
        "name": "Budget Optimizer (Fallback)",
        "role": "Estimate a rough budget in INR.",
        "instructions": (
            _COMMON_RULES
            + "Respond ONLY with JSON:\n"
            '{"budget_tiers": [{"tier": "economy|comfort", "total_inr": int, "per_person_inr": int, '
            '"breakdown": {"transport": int, "accommodation": int, "food": int, "local_transport": int, '
            '"activities": int, "contingency": int}, "assumptions": {}}], "selected_tier": "economy", '
            '"overage_flag": bool, "overage_amount_inr": int, "savings_tips": [str]}'
        ),
    },
    "weather_analyzer": {
        "name": "Weather Analyzer (Fallback)",
        "role": "Describe typical weather for the destination and dates.",
        "instructions": (
            _COMMON_RULES
            + "Respond ONLY with JSON:\n"
            '{"daily_forecasts": [{"date": "YYYY-MM-DD", "destination": str, "temp_min_c": float, '
            '"temp_max_c": float, "precipitation_pct": int, "conditions": str, "basis": "typical_month"}], '
            '"advisories": [str], "packing_suggestions": [str], "monsoon_warning": bool, '
            '"data_basis": "typical_month"}'
        ),
    },
    "experience_curator": {
        "name": "Experience Curator (Fallback)",
        "role": "Suggest well-known things to do at the destination.",
        "instructions": (
            _COMMON_RULES
            + "Only name landmarks and dishes that are famous and certain to exist. Respond ONLY with JSON:\n"
            '{"experiences": [{"name": str, "type": "food|culture|adventure|relaxation|shopping|sightseeing", '
            '"description": str, "area": str, "cost_inr": int, "best_time_of_day": "morning|afternoon|evening|any"}], '
            '"festival_events": []}'
        ),
    },
}


def _get_table():
    """Return the ItineraryStore DynamoDB table."""
    return boto3.resource("dynamodb").Table(os.environ["ITINERARY_TABLE_NAME"])


def _notice(agent_name: str, message: str) -> dict:
    return {"section": agent_name, "message": message, "type": "best_effort"}


def _generate_with_nova_lite(agent_name: str, trip_request: dict) -> dict:
    """Ask Nova Lite for a best-effort answer in the agent's schema.

    Args:
        agent_name: The agent that failed.
        trip_request: The (resolved) trip request.

    Returns:
        Parsed JSON dict.

    Raises:
        ValueError: If the answer cannot be parsed.
    """
    config = AGENT_FALLBACK_PROMPTS.get(agent_name)
    if not config:
        logger.warning("No fallback prompt for agent %s", agent_name)
        return {}

    system_prompt = build_system_prompt(config["name"], config["role"], config["instructions"])
    response = boto3.client("bedrock-runtime").converse(
        modelId=FALLBACK_MODEL,
        messages=build_user_message(f"Trip request: {json.dumps(trip_request, default=str)}"),
        system=[{"text": system_prompt}],
        inferenceConfig={"maxTokens": 2500, "temperature": 0},
    )
    try:
        text = "".join(b.get("text", "") for b in response["output"]["message"]["content"])
        return extract_json(text)
    except (KeyError, TypeError, GroundingError) as exc:
        raise ValueError(f"Failed to parse Nova Lite fallback response: {exc}") from exc


def handler(event, context):
    """Lambda entry point invoked by a Step Functions Catch block.

    Args:
        event: ``{"itinerary_id", "trip_request", "agent_name", "error"?}``.
        context: Lambda context (unused).

    Returns:
        Agent-shaped output with ``is_fallback: true`` and a notice.
    """
    itinerary_id = event["itinerary_id"]
    trip_request = event["trip_request"]
    agent_name = event["agent_name"]
    logger.info("Fallback invoked for agent=%s itinerary=%s error=%s", agent_name, itinerary_id, json.dumps(event.get("error", {}), default=str))

    try:
        update_agent_status(_get_table(), itinerary_id, agent_name, "fallback")
    except Exception:
        logger.exception("Could not record fallback status")

    label = agent_name.replace("_", " ").title()
    try:
        generated = _generate_with_nova_lite(agent_name, trip_request)
        generated.pop("agent", None)
        generated.pop("is_fallback", None)
        return {
            "agent": agent_name,
            "is_fallback": True,
            "fallback_source": "best_effort",
            "notice": _notice(agent_name, f"{label} could not reach live data, so this section uses rough estimates."),
            **generated,
        }
    except Exception:
        logger.exception("Nova Lite fallback also failed for agent=%s", agent_name)
        return {
            "agent": agent_name,
            "is_fallback": True,
            "fallback_source": "best_effort",
            "notice": _notice(agent_name, f"{label} could not be generated. This section is incomplete."),
        }
