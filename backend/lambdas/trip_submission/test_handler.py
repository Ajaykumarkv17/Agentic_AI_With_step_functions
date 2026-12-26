"""Unit tests for the Trip Submission Lambda handler."""
import json
import os
import uuid
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from backend.lambdas.trip_submission.handler import (
    _MAX_QUERY_LENGTH,
    _MAX_TRAVELERS,
    _MAX_TRIP_DAYS,
    handler,
    validate_trip_request,
)

START = (date.today() + timedelta(days=20)).isoformat()
END = (date.today() + timedelta(days=24)).isoformat()


def _body(**overrides) -> dict:
    body = {
        "query": "Trip to Goa",
        "source": "Chennai",
        "dates": {"start": START, "end": END},
        "budget": 50000,
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


class TestValidateTripRequest:
    def test_valid_request_returns_no_errors(self):
        assert validate_trip_request(_body()) == []

    def test_valid_request_with_preferences_and_travelers(self):
        assert validate_trip_request(_body(preferences=["food"], travelers=3)) == []

    def test_missing_query(self):
        assert any("'query' is required" in e for e in validate_trip_request(_body(query=None)))

    def test_blank_query(self):
        assert any("'query' is required" in e for e in validate_trip_request(_body(query="   ")))

    def test_query_exceeds_max_length(self):
        errors = validate_trip_request(_body(query="x" * (_MAX_QUERY_LENGTH + 1)))
        assert any("at most" in e for e in errors)

    def test_non_string_query(self):
        assert any("must be a string" in e for e in validate_trip_request(_body(query=123)))

    def test_missing_source(self):
        assert any("'source'" in e and "required" in e for e in validate_trip_request(_body(source=None)))

    def test_blank_source(self):
        assert any("'source'" in e for e in validate_trip_request(_body(source="  ")))

    def test_travelers_out_of_range(self):
        assert any("'travelers'" in e for e in validate_trip_request(_body(travelers=0)))
        assert any("'travelers'" in e for e in validate_trip_request(_body(travelers=_MAX_TRAVELERS + 1)))
        assert any("'travelers'" in e for e in validate_trip_request(_body(travelers="two")))

    def test_missing_dates(self):
        errors = validate_trip_request(_body(dates=None))
        assert any("'dates.start' is required" in e for e in errors)
        assert any("'dates.end' is required" in e for e in errors)

    def test_end_before_start(self):
        errors = validate_trip_request(_body(dates={"start": END, "end": START}))
        assert any("must not be before" in e for e in errors)

    def test_past_start_date_rejected(self):
        past = (date.today() - timedelta(days=10)).isoformat()
        errors = validate_trip_request(_body(dates={"start": past, "end": past}))
        assert any("in the past" in e for e in errors)

    def test_trip_too_long(self):
        end = (date.today() + timedelta(days=20 + _MAX_TRIP_DAYS)).isoformat()
        assert any("at most" in e for e in validate_trip_request(_body(dates={"start": START, "end": end})))

    def test_bad_date_format(self):
        assert any("YYYY-MM-DD" in e for e in validate_trip_request(_body(dates={"start": "26/12/2026", "end": "28/12/2026"})))

    def test_budget_rules(self):
        assert any("'budget' is required" in e for e in validate_trip_request(_body(budget=None)))
        assert any("positive" in e for e in validate_trip_request(_body(budget=-1)))
        assert any("positive" in e for e in validate_trip_request(_body(budget=0)))
        assert any("must be a number" in e for e in validate_trip_request(_body(budget="lots")))

    def test_all_fields_missing(self):
        assert len(validate_trip_request({})) == 5  # query, source, dates.start, dates.end, budget


class TestHandler:
    ENV = {
        "ITINERARY_TABLE_NAME": "test-table",
        "STATE_MACHINE_ARN": "arn:aws:states:us-east-1:123456789012:stateMachine:test",
    }

    @staticmethod
    def _event(body=None, raw=None):
        return {"body": raw if raw is not None else json.dumps(body)}

    @staticmethod
    def _wire(mock_boto3):
        table, sfn = MagicMock(), MagicMock()
        mock_boto3.resource.return_value.Table.return_value = table
        mock_boto3.client.return_value = sfn
        return table, sfn

    @patch.dict(os.environ, ENV)
    @patch("backend.lambdas.trip_submission.handler.boto3")
    def test_successful_submission_stores_source_and_travelers(self, mock_boto3):
        table, sfn = self._wire(mock_boto3)
        result = handler(self._event(_body(travelers=3, preferences=["food"])), None)

        assert result["statusCode"] == 200
        assert uuid.UUID(json.loads(result["body"])["itinerary_id"]).version == 4
        item = table.put_item.call_args[1]["Item"]
        assert item["status"] == "started"
        assert item["trip_request"]["source"] == "Chennai"
        assert item["trip_request"]["travelers"] == 3
        assert item["trip_request"]["preferences"] == ["food"]
        assert set(item["agents_status"]) == {
            "destination_researcher", "budget_optimizer", "weather_analyzer", "experience_curator",
        }
        sfn_input = json.loads(sfn.start_execution.call_args[1]["input"])
        assert sfn_input["trip_request"]["source"] == "Chennai"

    @patch.dict(os.environ, ENV)
    @patch("backend.lambdas.trip_submission.handler.boto3")
    def test_travelers_default_to_one(self, mock_boto3):
        table, _ = self._wire(mock_boto3)
        handler(self._event(_body()), None)
        assert table.put_item.call_args[1]["Item"]["trip_request"]["travelers"] == 1

    def test_invalid_json_body(self):
        result = handler(self._event(raw="not json"), None)
        assert result["statusCode"] == 400
        assert "Invalid JSON" in json.loads(result["body"])["error"]

    def test_missing_body(self):
        assert handler({"body": None}, None)["statusCode"] == 400

    def test_validation_failure_returns_400_with_details(self):
        result = handler(self._event({}), None)
        body = json.loads(result["body"])
        assert result["statusCode"] == 400
        assert body["error"] == "Validation failed"
        assert len(body["details"]) == 5

    def test_cors_headers_present(self):
        result = handler(self._event({}), None)
        assert result["headers"]["Access-Control-Allow-Origin"] == "*"
