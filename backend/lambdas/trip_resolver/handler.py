"""Trip Resolver Lambda handler.

First step after validation. Turns the free-text request into one concrete
base destination (plus the traveller's interests) so that all four agents
research the same place. The resolved details are stored under
``trip_request["resolved"]``.

Runtime: Python 3.12
Trigger: Step Functions ResolveTrip state
Timeout: 30 seconds

Environment variables:
    ITINERARY_TABLE_NAME: DynamoDB ItineraryStore table name.
    CIRCUIT_BREAKER_TABLE_NAME: DynamoDB CircuitBreakerTable name.
"""

import json
import logging
from datetime import date

from backend.shared.agent_runtime import get_cb_table
from backend.shared.bedrock_client import BedrockClient
from backend.shared.circuit_breaker import CircuitBreaker
from backend.shared.grounded_search import GroundingError, extract_json
from backend.shared.prompts import build_system_prompt, build_user_message

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

AGENT_NAME = "Trip Resolver"
AGENT_ROLE = "Turn a traveller's free-text request into one concrete base destination in India."
AGENT_INSTRUCTIONS = """\
You receive the traveller's description, their starting city, dates, group size and preferences.
Decide the single base destination for the trip and extract what the traveller cares about.

Rules:
- The destination must be one real town or city in India where the traveller will stay (not a state or region).
- If the request names a state or region (for example "Rajasthan"), choose the best base city for the stated
  number of days and interests, and explain the choice in scope_note.
- If several places are named, use the first or best-connected one as the base and list the others in stops
  (they will be treated as day trips).
- Never use the starting city as the destination unless the traveller clearly wants a staycation.
- Use the proper English spelling of towns and the full state name.
- interests: lowercase themes taken from the request and preferences, for example food, temples, trekking.
- must_do: specific things the traveller explicitly asked for.
- pace: relaxed, balanced or packed, inferred from the request (default balanced).

Respond with JSON only:
{
  "destination": {"name": "", "state": ""},
  "origin": {"name": "", "state": ""},
  "interests": [""],
  "must_do": [""],
  "pace": "balanced",
  "stops": [""],
  "scope_note": ""
}"""

MAX_TRAVELERS = 20


def _compact(values, limit: int = 8) -> list[str]:
    return [str(v).strip()[:60] for v in (values or []) if str(v).strip()][:limit]


def resolve(bedrock: BedrockClient, trip_request: dict) -> dict:
    """Ask the model for the base destination and interests.

    Args:
        bedrock: Bedrock client.
        trip_request: Validated trip request.

    Returns:
        The ``resolved`` dict.

    Raises:
        ValueError: If no usable destination can be determined.
    """
    prompt = (
        f"Traveller description: {trip_request['query']}\n"
        f"Starting city: {trip_request['source']}\n"
        f"Dates: {trip_request['dates']['start']} to {trip_request['dates']['end']}\n"
        f"Travellers: {trip_request.get('travelers', 1)}\n"
        f"Preferences: {', '.join(trip_request.get('preferences') or []) or 'none'}"
    )
    system_prompt = build_system_prompt(AGENT_NAME, AGENT_ROLE, AGENT_INSTRUCTIONS)
    response = bedrock.converse(build_user_message(prompt), system_prompt, max_tokens=700, temperature=0)
    try:
        text = "".join(b.get("text", "") for b in response["output"]["message"]["content"])
        raw = extract_json(text)
    except (KeyError, TypeError, GroundingError) as exc:
        raise ValueError(f"Could not interpret the trip request: {exc}") from exc

    destination = raw.get("destination") or {}
    name = str(destination.get("name") or "").strip()
    if not name:
        raise ValueError("Could not determine a destination from the trip description")
    origin = raw.get("origin") or {}
    origin_name = str(origin.get("name") or trip_request["source"]).strip()
    if name.lower() == origin_name.lower():
        raise ValueError("The destination is the same as the starting city")

    return {
        "destination": {"name": name[:80], "state": str(destination.get("state") or "").strip()[:60]},
        "origin": {"name": origin_name[:80], "state": str(origin.get("state") or "").strip()[:60]},
        "interests": _compact(raw.get("interests")),
        "must_do": _compact(raw.get("must_do")),
        "pace": raw.get("pace") if raw.get("pace") in {"relaxed", "balanced", "packed"} else "balanced",
        "stops": _compact(raw.get("stops"), 5),
        "scope_note": str(raw.get("scope_note") or "").strip()[:300] or None,
    }


def handler(event, context):
    """Resolve the trip request and return the enriched request.

    Args:
        event: ``{"itinerary_id": ..., "trip_request": {...}}``.
        context: Lambda context (unused).

    Returns:
        The trip request with ``resolved``, ``travelers``, ``num_days`` and
        ``nights`` added.
    """
    trip_request = dict(event["trip_request"])
    dates = trip_request["dates"]
    num_days = (date.fromisoformat(dates["end"][:10]) - date.fromisoformat(dates["start"][:10])).days + 1
    travelers = max(1, min(int(trip_request.get("travelers") or 1), MAX_TRAVELERS))
    trip_request["travelers"] = travelers

    bedrock = BedrockClient(CircuitBreaker("bedrock_nova_pro", get_cb_table()))
    resolved = resolve(bedrock, trip_request)
    logger.info("Resolved trip: %s", json.dumps(resolved))

    trip_request["resolved"] = resolved
    trip_request["num_days"] = num_days
    trip_request["nights"] = max(num_days - 1, 0)
    return trip_request
