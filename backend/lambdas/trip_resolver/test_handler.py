"""Tests for the Trip Resolver Lambda."""
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.lambdas.trip_resolver.handler import handler, resolve


def _bedrock(payload) -> MagicMock:
    bedrock = MagicMock()
    text = payload if isinstance(payload, str) else json.dumps(payload)
    bedrock.converse.return_value = {"output": {"message": {"content": [{"text": text}]}}}
    return bedrock


REQUEST = {
    "query": "5 day trip to Rajasthan with forts",
    "source": "Bengaluru",
    "dates": {"start": "2027-02-10", "end": "2027-02-14"},
    "travelers": 4,
    "preferences": ["culture"],
}


def test_resolves_region_to_a_base_city():
    bedrock = _bedrock({
        "destination": {"name": "Jaipur", "state": "Rajasthan"},
        "origin": {"name": "Bengaluru", "state": "Karnataka"},
        "interests": ["forts", "culture"], "must_do": ["camel safari"], "pace": "packed",
        "stops": ["Jodhpur"], "scope_note": "Jaipur chosen as base.",
    })
    resolved = resolve(bedrock, REQUEST)
    assert resolved["destination"] == {"name": "Jaipur", "state": "Rajasthan"}
    assert resolved["stops"] == ["Jodhpur"]
    assert resolved["pace"] == "packed"
    # The source city the user typed is passed to the model so it is never guessed.
    assert "Bengaluru" in bedrock.converse.call_args.args[0][0]["content"][0]["text"]


def test_invalid_pace_defaults_to_balanced():
    resolved = resolve(_bedrock({"destination": {"name": "Hampi", "state": "Karnataka"}, "pace": "ludicrous"}), REQUEST)
    assert resolved["pace"] == "balanced"


def test_missing_destination_is_an_error():
    with pytest.raises(ValueError, match="destination"):
        resolve(_bedrock({"destination": {"name": ""}}), REQUEST)


def test_destination_equal_to_source_is_rejected():
    with pytest.raises(ValueError, match="same as the starting city"):
        resolve(_bedrock({"destination": {"name": "bengaluru", "state": "Karnataka"}}), REQUEST)


def test_unparseable_answer_is_an_error():
    with pytest.raises(ValueError):
        resolve(_bedrock("sorry, I cannot help"), REQUEST)


@patch("backend.lambdas.trip_resolver.handler.get_cb_table", return_value=MagicMock())
@patch("backend.lambdas.trip_resolver.handler.BedrockClient")
def test_handler_returns_enriched_trip_request(mock_client, _cb):
    mock_client.return_value = _bedrock({"destination": {"name": "Jaipur", "state": "Rajasthan"}})
    result = handler({"itinerary_id": "abc", "trip_request": dict(REQUEST)}, None)
    assert result["resolved"]["destination"]["name"] == "Jaipur"
    assert result["num_days"] == 5
    assert result["nights"] == 4
    assert result["travelers"] == 4
    assert result["source"] == "Bengaluru"


@patch("backend.lambdas.trip_resolver.handler.get_cb_table", return_value=MagicMock())
@patch("backend.lambdas.trip_resolver.handler.BedrockClient")
def test_handler_clamps_traveler_count(mock_client, _cb):
    mock_client.return_value = _bedrock({"destination": {"name": "Jaipur", "state": "Rajasthan"}})
    result = handler({"itinerary_id": "abc", "trip_request": {**REQUEST, "travelers": 500}}, None)
    assert result["travelers"] == 20
