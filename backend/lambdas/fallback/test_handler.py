"""Tests for the Fallback Lambda."""
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.lambdas.fallback.handler import AGENT_FALLBACK_PROMPTS, handler

EVENT = {
    "itinerary_id": "id-1",
    "trip_request": {"query": "Trip", "source": "Chennai"},
    "agent_name": "experience_curator",
    "error": {"Error": "States.TaskFailed"},
}


def _client(payload) -> MagicMock:
    client = MagicMock()
    text = payload if isinstance(payload, str) else json.dumps(payload)
    client.converse.return_value = {"output": {"message": {"content": [{"text": text}]}}}
    return client


@patch.dict("os.environ", {"ITINERARY_TABLE_NAME": "t"})
@patch("backend.lambdas.fallback.handler.update_agent_status")
@patch("backend.lambdas.fallback.handler._get_table")
@patch("backend.lambdas.fallback.handler.boto3")
def test_returns_labelled_best_effort_output(mock_boto3, _table, status):
    mock_boto3.client.return_value = _client({"experiences": [{"name": "Famous Temple", "type": "culture"}], "festival_events": []})
    out = handler(EVENT, None)
    assert out["agent"] == "experience_curator"
    assert out["is_fallback"] is True
    assert out["fallback_source"] == "best_effort"
    assert out["experiences"][0]["name"] == "Famous Temple"
    assert out["notice"]["type"] == "best_effort"
    assert status.call_args.args[2:] == ("experience_curator", "fallback")


@patch.dict("os.environ", {"ITINERARY_TABLE_NAME": "t"})
@patch("backend.lambdas.fallback.handler.update_agent_status")
@patch("backend.lambdas.fallback.handler._get_table")
@patch("backend.lambdas.fallback.handler.boto3")
def test_model_cannot_override_agent_identity(mock_boto3, _table, _status):
    mock_boto3.client.return_value = _client({"agent": "somebody_else", "is_fallback": False, "experiences": []})
    out = handler(EVENT, None)
    assert out["agent"] == "experience_curator" and out["is_fallback"] is True


@patch.dict("os.environ", {"ITINERARY_TABLE_NAME": "t"})
@patch("backend.lambdas.fallback.handler.update_agent_status")
@patch("backend.lambdas.fallback.handler._get_table")
@patch("backend.lambdas.fallback.handler.boto3")
def test_unparseable_model_output_still_returns_a_notice(mock_boto3, _table, _status):
    mock_boto3.client.return_value = _client("sorry")
    out = handler(EVENT, None)
    assert out["is_fallback"] is True
    assert "incomplete" in out["notice"]["message"]


@patch.dict("os.environ", {"ITINERARY_TABLE_NAME": "t"})
@patch("backend.lambdas.fallback.handler.update_agent_status", side_effect=RuntimeError("ddb down"))
@patch("backend.lambdas.fallback.handler._get_table")
@patch("backend.lambdas.fallback.handler.boto3")
def test_status_write_failure_does_not_block_fallback(mock_boto3, _table, _status):
    mock_boto3.client.return_value = _client({"experiences": []})
    assert handler(EVENT, None)["is_fallback"] is True


def test_every_agent_has_a_prompt_that_forbids_invented_identifiers():
    assert set(AGENT_FALLBACK_PROMPTS) == {"destination_researcher", "budget_optimizer", "weather_analyzer", "experience_curator"}
    for config in AGENT_FALLBACK_PROMPTS.values():
        assert "Never invent" in config["instructions"]
