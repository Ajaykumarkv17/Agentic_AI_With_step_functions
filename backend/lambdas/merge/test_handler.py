"""Tests for the Merge Lambda (itinerary assembly)."""
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.lambdas.budget_optimizer.handler import optimize_budget
from backend.lambdas.destination_researcher.handler import research_destination
from backend.lambdas.experience_curator.handler import curate_experiences
from backend.lambdas.merge.handler import (
    _apply_travel_constraints,
    _floats_to_decimal,
    build_itinerary,
    build_leg,
    handler,
)
from backend.lambdas.weather_analyzer.handler import analyze_weather
from backend.shared.trip_context import TripContext


def _down(url, key):
    raise RuntimeError("open-meteo down")


@pytest.fixture
def agent_outputs(ctx, fake_gs):
    destination = research_destination(fake_gs, ctx)
    with patch("backend.lambdas.experience_curator.handler._load_holiday_calendar", return_value=[]):
        experience = curate_experiences(fake_gs, ctx)
    return [
        destination,
        analyze_weather(ctx, _down, fake_gs),
        experience,
        optimize_budget(fake_gs, ctx, destination),
    ]


def _planner(days: list[dict] | None = None) -> MagicMock:
    """A fake Bedrock client that returns the given planner JSON."""
    payload = {
        "days": days if days is not None else [
            {"date": d, "theme": f"Theme {d}", "slots": {
                "morning": {"activity": "Andal Temple", "type": "culture", "description": "Visit early.", "estimated_cost_inr": 999, "is_festival_event": False},
                "afternoon": {"activity": "Pilavakkal Dam", "type": "sightseeing", "description": "Scenic.", "estimated_cost_inr": 5, "is_festival_event": False},
                "evening": {"activity": "Fry & Try", "type": "food", "description": "Street food.", "estimated_cost_inr": 900, "is_festival_event": False},
            }} for d in ("2026-12-26", "2026-12-27", "2026-12-28")
        ],
        "highlighted_experiences": ["Andal Temple"],
        "local_tips": ["Carry cash"],
    }
    bedrock = MagicMock()
    bedrock.converse.return_value = {"output": {"message": {"content": [{"text": json.dumps(payload)}]}}}
    return bedrock


class TestBuildItinerary:
    def test_one_day_per_date_with_three_slots(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert [d["date"] for d in it["days"]] == ["2026-12-26", "2026-12-27", "2026-12-28"]
        assert all(set(d["slots"]) == {"morning", "afternoon", "evening"} for d in it["days"])
        assert it["summary"]["planner"] == "llm"

    def test_costs_are_snapped_to_researched_prices(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        day2 = it["days"][1]["slots"]
        assert day2["morning"]["estimated_cost_inr"] == 0       # Andal Temple is free, not the model's 999
        assert day2["afternoon"]["estimated_cost_inr"] == 20    # researched Rs 20, not the model's 5
        assert day2["morning"]["verified"] is True

    def test_meal_cost_is_capped_by_the_tier_ceiling(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        ceiling = next(t for t in agent_outputs[3]["budget_tiers"] if t["tier"] == it["summary"]["budget_tier_selected"])["assumptions"]["meal_cost_ceiling_pp_inr"]
        assert it["days"][1]["slots"]["evening"]["estimated_cost_inr"] <= ceiling

    def test_total_equals_days_plus_contingency(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        subtotal = sum(d["day_cost_inr"] for d in it["days"])
        contingency = it["summary"]["cost_breakdown"]["contingency"]
        assert it["summary"]["total_cost_inr"] == pytest.approx(subtotal + contingency, abs=3)
        assert it["summary"]["per_person_inr"] == round(it["summary"]["total_cost_inr"] / 2)
        breakdown = it["summary"]["cost_breakdown"]
        assert sum(breakdown.values()) == pytest.approx(it["summary"]["total_cost_inr"], abs=3)

    def test_transport_uses_the_selected_real_train(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        out, ret = it["transport_plan"]["outbound"], it["transport_plan"]["return"]
        assert (out["mode"], out["number"], out["from"], out["to"]) == ("train", "16127", "Chennai", "Virudhunagar")
        assert out["cost_inr"] == 660  # 2 travellers x Rs 330 sleeper
        assert (ret["from"], ret["to"]) == ("Virudhunagar", "Chennai")
        assert it["days"][0]["transport"]["direction"] == "outbound"
        assert it["days"][-1]["transport"]["direction"] == "return"

    def test_stay_charged_for_nights_only(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert it["days"][0]["accommodation"] and it["days"][1]["accommodation"]
        assert it["days"][-1]["accommodation"] is None
        assert it["days"][-1]["cost_breakdown"]["accommodation"] == 0

    def test_weather_comes_from_the_weather_agent(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert it["days"][0]["weather"]["temp_max"] == 31
        assert it["days"][0]["weather"]["basis"] == "typical_month"

    def test_trip_header_and_sources(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert it["trip"]["source"] == "Chennai" and it["trip"]["destination"] == "Virudhunagar"
        assert it["trip"]["travelers"] == 2 and it["trip"]["rooms"] == 1
        assert len(it["sources"]) >= 4
        assert it["data_fetched_at"]

    def test_pricing_disclaimer_is_always_present(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert any(n["type"] == "info" and "live web research" in n["message"] for n in it["notices"])

    def test_over_budget_adds_notice_and_status(self, trip_request, ctx, agent_outputs):
        trip_request["budget"] = 500
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert it["summary"]["budget_status"]["within_budget"] is False
        assert any("above your budget" in n["message"] for n in it["notices"])

    def test_planner_failure_uses_deterministic_scheduler(self, trip_request, agent_outputs):
        bedrock = MagicMock()
        bedrock.converse.side_effect = RuntimeError("throttled")
        it = build_itinerary("id-1", trip_request, agent_outputs, bedrock)
        assert it["summary"]["planner"] == "deterministic"
        assert any(n["type"] == "best_effort" for n in it["notices"])
        assert all(s["activity"] for d in it["days"] for s in d["slots"].values())

    def test_invalid_planner_json_uses_deterministic_scheduler(self, trip_request, agent_outputs):
        bedrock = MagicMock()
        bedrock.converse.return_value = {"output": {"message": {"content": [{"text": "not json"}]}}}
        assert build_itinerary("id-1", trip_request, agent_outputs, bedrock)["summary"]["planner"] == "deterministic"

    def test_missing_budget_output_degrades_gracefully(self, trip_request, agent_outputs):
        it = build_itinerary("id-1", trip_request, agent_outputs[:3], _planner())
        assert it["transport_plan"]["outbound"] is None
        assert any(n["section"] == "transport" for n in it["notices"])

    def test_fallback_agent_output_produces_a_notice(self, trip_request, agent_outputs):
        agent_outputs[1] = {"agent": "weather_analyzer", "is_fallback": True,
                            "notice": {"section": "weather_analyzer", "message": "rough estimates", "type": "best_effort"}}
        it = build_itinerary("id-1", trip_request, agent_outputs, _planner())
        assert any(n["message"] == "rough estimates" for n in it["notices"])
        assert it["days"][0]["weather"]["conditions"] == "Unavailable"


class TestLegs:
    def test_overnight_service_departs_the_evening_before(self, ctx):
        option = {"mode": "train", "name": "Nellai SF", "number": "12631", "departure": "20:50", "arrival": "04:43",
                  "arrival_day_offset": 1, "duration_hours": 7.88, "from": "Chennai Egmore", "to": "Virudhunagar Jn", "transfer": None}
        leg = build_leg(option, {"total_inr": 730, "fare_class": "SL", "fare_per_person_inr": 365}, ctx, "outbound")
        assert leg["departure_date"] == "2026-12-25"
        assert leg["arrival_date"] == "2026-12-26"
        assert leg["reaches_destination_at"] == "04:43"

    def test_return_leg_runs_on_the_last_day(self, ctx):
        option = {"mode": "bus", "name": "KPN", "departure": "21:00", "arrival": "05:00", "arrival_day_offset": 1, "transfer": None}
        leg = build_leg(option, {"total_inr": 100}, ctx, "return")
        assert leg["departure_date"] == "2026-12-28"
        assert leg["arrival_date"] == "2026-12-29"
        assert leg["from"] == "Virudhunagar" and leg["to"] == "Chennai"

    def test_airport_transfer_time_is_added_to_arrival(self, ctx):
        option = {"mode": "flight", "name": "IndiGo", "arrival": "21:20", "arrival_day_offset": 0,
                  "transfer": {"duration_hours": 1.0, "cost_inr": 1200, "mode": "taxi"}}
        assert build_leg(option, {"total_inr": 1}, ctx, "outbound")["reaches_destination_at"] == "22:20"

    def test_late_arrival_turns_day_one_into_transit(self, ctx):
        days = [{"date": "2026-12-26", "slots": {n: {"activity": "x", "type": "culture"} for n in ("morning", "afternoon", "evening")}},
                {"date": "2026-12-27", "slots": {n: {"activity": "y", "type": "culture"} for n in ("morning", "afternoon", "evening")}}]
        outbound = {"arrival_date": "2026-12-26", "reaches_destination_at": "19:23", "name": "Guruvayur Exp", "number": "16127", "mode": "train"}
        _apply_travel_constraints(days, ctx, outbound, {"mode": "train"})
        assert days[0]["slots"]["morning"]["type"] == "transit"
        assert days[0]["slots"]["afternoon"]["type"] == "transit"
        assert days[0]["slots"]["evening"]["type"] == "culture"
        assert days[-1]["slots"]["evening"]["activity"] == "Head home to Chennai"

    def test_early_arrival_keeps_day_one_activities(self, ctx):
        days = [{"date": "2026-12-26", "slots": {n: {"activity": "x", "type": "culture"} for n in ("morning", "afternoon", "evening")}}]
        outbound = {"arrival_date": "2026-12-26", "reaches_destination_at": "05:10", "name": "Exp", "number": "1", "mode": "train"}
        _apply_travel_constraints(days, ctx, outbound, None)
        assert days[0]["slots"]["morning"]["type"] == "culture"


class TestHandler:
    @patch.dict("os.environ", {"ITINERARY_TABLE_NAME": "t", "CIRCUIT_BREAKER_TABLE_NAME": "cb", "ARTIFACT_BUCKET_NAME": "bucket"})
    @patch("backend.lambdas.merge.handler._get_s3_client")
    @patch("backend.lambdas.merge.handler._get_cb_table")
    @patch("backend.lambdas.merge.handler._get_table")
    @patch("backend.lambdas.merge.handler.BedrockClient")
    def test_persists_to_dynamodb_and_s3(self, bedrock_cls, get_table, _cb, get_s3, trip_request, agent_outputs):
        bedrock_cls.return_value = _planner()
        table, s3 = MagicMock(), MagicMock()
        get_table.return_value, get_s3.return_value = table, s3
        event = {"itinerary_id": "id-1", "trip_request": trip_request,
                 "agent_outputs": agent_outputs[:3], "budget_output": agent_outputs[3]}

        result = handler(event, None)

        assert result["itinerary_id"] == "id-1"
        values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
        assert values[":status"] == "completed"
        assert s3.put_object.call_count == 5  # itinerary + four agent outputs

    @patch.dict("os.environ", {"ITINERARY_TABLE_NAME": "t", "CIRCUIT_BREAKER_TABLE_NAME": "cb", "ARTIFACT_BUCKET_NAME": ""})
    @patch("backend.lambdas.merge.handler._get_cb_table")
    @patch("backend.lambdas.merge.handler._get_table")
    @patch("backend.lambdas.merge.handler.BedrockClient")
    def test_failure_marks_itinerary_failed(self, _bedrock, get_table, _cb, trip_request):
        table = MagicMock()
        get_table.return_value = table
        with pytest.raises(Exception):
            handler({"itinerary_id": "id-1", "trip_request": {**trip_request, "resolved": None}, "agent_outputs": []}, None)
        assert table.update_item.call_args.kwargs["ExpressionAttributeValues"][":status"] == "failed"


def test_floats_are_converted_for_dynamodb():
    from decimal import Decimal
    assert _floats_to_decimal({"a": [1.5, {"b": 2.25}], "c": 3}) == {"a": [Decimal("1.5"), {"b": Decimal("2.25")}], "c": 3}
