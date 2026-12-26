"""Tests for the Budget Optimizer agent."""
from unittest.mock import MagicMock, patch

import pytest

from backend.conftest import FakeGroundedSearch
from backend.lambdas.budget_optimizer.handler import handler, optimize_budget
from backend.lambdas.destination_researcher.handler import research_destination


@pytest.fixture
def destination_output(ctx, fake_gs):
    return research_destination(fake_gs, ctx)


def test_prices_the_real_options_found_by_the_destination_agent(ctx, fake_gs, destination_output):
    out = optimize_budget(fake_gs, ctx, destination_output)
    assert out["agent"] == "budget_optimizer"
    economy = out["budget_tiers"][0]
    assert economy["assumptions"]["transport"]["number"] == "16127"
    assert economy["breakdown"]["transport"] == 1320
    assert out["selected_tier"] in {"economy", "comfort"}


def test_only_local_costs_are_researched(ctx, destination_output):
    gs = FakeGroundedSearch()
    optimize_budget(gs, ctx, destination_output)
    assert gs.calls == ["local_costs"]


def test_overage_is_flagged_when_even_economy_exceeds_budget(trip_request, destination_output):
    from backend.shared.trip_context import TripContext
    trip_request["budget"] = 1000
    out = optimize_budget(FakeGroundedSearch(), TripContext.from_trip_request(trip_request), destination_output)
    assert out["overage_flag"] is True
    assert out["overage_amount_inr"] > 0
    assert out["savings_tips"]


def test_local_cost_failure_uses_flagged_estimates(ctx, destination_output):
    out = optimize_budget(FakeGroundedSearch(fail={"local_costs"}), ctx, destination_output)
    assert out["estimated_fields"]
    assert any("estimates" in n["message"] for n in out["notices"])


def test_no_transport_data_raises_for_fallback(ctx, fake_gs):
    with pytest.raises(ValueError):
        optimize_budget(fake_gs, ctx, {"transport_options": [], "accommodations": [], "route": {}})


@patch("backend.lambdas.budget_optimizer.handler.make_grounded_search")
@patch("backend.lambdas.budget_optimizer.handler.get_cb_table")
@patch("backend.lambdas.budget_optimizer.handler.get_table")
def test_handler_tracks_status(get_table, _cb, make_gs, trip_request, destination_output, fake_gs):
    table = MagicMock()
    get_table.return_value = table
    make_gs.return_value = fake_gs
    out = handler({"itinerary_id": "id-1", "trip_request": trip_request, "destination_output": destination_output}, None)
    statuses = [c.kwargs["ExpressionAttributeValues"][":status"] for c in table.update_item.call_args_list]
    assert statuses == ["running", "completed"]
    assert out["budget_tiers"]
