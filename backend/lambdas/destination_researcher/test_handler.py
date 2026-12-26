"""Tests for the Destination Researcher agent."""
from unittest.mock import MagicMock, patch

import pytest

from backend.conftest import FakeGroundedSearch
from backend.lambdas.destination_researcher.handler import handler, research_destination


def test_output_contains_real_transport_and_stays(ctx, fake_gs):
    out = research_destination(fake_gs, ctx)
    assert out["agent"] == "destination_researcher"
    assert out["is_fallback"] is False
    assert {o["mode"] for o in out["transport_options"]} == {"train", "flight", "bus", "car"}
    assert any(o["number"] == "16127" for o in out["transport_options"])
    assert [s["name"] for s in out["accommodations"]][0] == "Sri Ambal Grand"
    assert out["origin"]["name"] == "Chennai"
    assert out["destination"]["name"] == "Virudhunagar"


def test_origin_comes_from_the_trip_not_a_hardcoded_city(trip_request, fake_gs):
    from backend.shared.trip_context import TripContext
    trip_request["source"] = "Kochi"
    trip_request["resolved"]["origin"] = {"name": "Kochi", "state": "Kerala"}
    research_destination(fake_gs, TripContext.from_trip_request(trip_request))
    assert set(fake_gs.calls) == {"trains", "flights", "road", "stays"}


def test_sources_are_collected_for_the_ui(ctx, fake_gs):
    out = research_destination(fake_gs, ctx)
    assert {s["url"] for s in out["sources"]} == {f"https://example.com/{t}" for t in ("trains", "flights", "road", "stays")}
    assert out["fetched_at"]


def test_partial_failure_still_returns_data_with_notice(ctx):
    out = research_destination(FakeGroundedSearch(fail={"flights"}), ctx)
    assert "flights" in out["data_gaps"]
    assert not any(o["mode"] == "flight" for o in out["transport_options"])
    assert any("flight" in n["message"] for n in out["notices"])


def test_total_failure_raises_so_step_functions_can_fall_back(ctx):
    with pytest.raises(RuntimeError):
        research_destination(FakeGroundedSearch(fail={"trains", "flights", "road", "stays"}), ctx)


@patch("backend.lambdas.destination_researcher.handler.make_grounded_search")
@patch("backend.lambdas.destination_researcher.handler.get_cb_table")
@patch("backend.lambdas.destination_researcher.handler.get_table")
def test_handler_tracks_status(get_table, _cb, make_gs, trip_request, fake_gs):
    table = MagicMock()
    get_table.return_value = table
    make_gs.return_value = fake_gs
    out = handler({"itinerary_id": "id-1", "trip_request": trip_request}, None)
    statuses = [c.kwargs["ExpressionAttributeValues"][":status"] for c in table.update_item.call_args_list]
    assert statuses == ["running", "completed"]
    assert out["agent"] == "destination_researcher"


@patch("backend.lambdas.destination_researcher.handler.make_grounded_search")
@patch("backend.lambdas.destination_researcher.handler.get_cb_table")
@patch("backend.lambdas.destination_researcher.handler.get_table")
def test_handler_marks_failed_and_reraises(get_table, _cb, make_gs, trip_request):
    table = MagicMock()
    get_table.return_value = table
    make_gs.return_value = FakeGroundedSearch(fail={"trains", "flights", "road", "stays"})
    with pytest.raises(RuntimeError):
        handler({"itinerary_id": "id-1", "trip_request": trip_request}, None)
    assert table.update_item.call_args.kwargs["ExpressionAttributeValues"][":status"] == "failed"
