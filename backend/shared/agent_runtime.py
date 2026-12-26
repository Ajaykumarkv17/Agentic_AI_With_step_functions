"""Small helpers shared by every agent Lambda."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import boto3

from backend.shared.circuit_breaker import CircuitBreaker
from backend.shared.grounded_search import GroundedSearch


def get_table():
    """Return the ItineraryStore DynamoDB table."""
    return boto3.resource("dynamodb").Table(os.environ["ITINERARY_TABLE_NAME"])


def get_cb_table():
    """Return the CircuitBreakerTable DynamoDB table."""
    return boto3.resource("dynamodb").Table(os.environ["CIRCUIT_BREAKER_TABLE_NAME"])


def update_agent_status(table, itinerary_id: str, agent_key: str, status: str) -> None:
    """Record an agent's status (``running``, ``completed``, ``failed``...)."""
    table.update_item(
        Key={"itinerary_id": itinerary_id},
        UpdateExpression="SET agents_status.#agent = :status, updated_at = :now",
        ExpressionAttributeNames={"#agent": agent_key},
        ExpressionAttributeValues={
            ":status": status,
            ":now": datetime.now(timezone.utc).isoformat(),
        },
    )


def make_grounded_search(cb_table) -> GroundedSearch:
    """Create a web-grounded search client protected by a circuit breaker."""
    return GroundedSearch(circuit_breaker=CircuitBreaker("nova_grounding", cb_table, failure_threshold=8))


def research_notice(topic: str, message: str) -> dict:
    """Build a data-gap notice that the merge step can surface to the user."""
    return {"section": topic, "message": message, "type": "data_gap"}
