"""Tests for the deterministic budget model."""
import pytest

from backend.shared import research
from backend.shared.budget_model import (
    build_tiers,
    leg_cost,
    option_base_fare,
    pick_stay,
    pick_transport,
)
from backend.shared.trip_context import TripContext


@pytest.fixture
def inputs(ctx, fake_gs):
    transport = research.build_transport_options(
        ctx,
        research.research_trains(fake_gs, ctx),
        research.research_flights(fake_gs, ctx),
        research.research_road(fake_gs, ctx),
    )
    stays = research.research_stays(fake_gs, ctx)["data"]["stays"]
    local = research.research_local_costs(fake_gs, ctx)["data"]
    return transport, stays, local


def _train(**kw):
    base = {"mode": "train", "fares_by_class": {"SL": 300, "3A": 800}, "duration_hours": 8, "fare_unit": "per_person", "transfer": None}
    return {**base, **kw}


class TestFares:
    def test_economy_prefers_sleeper_and_comfort_prefers_3ac(self):
        assert option_base_fare(_train(), "economy") == (300.0, "SL")
        assert option_base_fare(_train(), "comfort") == (800.0, "3A")

    def test_unpriced_option(self):
        assert option_base_fare(_train(fares_by_class={}), "economy") == (None, None)

    def test_leg_cost_multiplies_by_travelers_and_adds_transfer(self, ctx):
        option = _train(transfer={"mode": "taxi", "cost_inr": 1000, "duration_hours": 1})
        leg = leg_cost(option, "economy", ctx)  # 2 travellers, 1 cab
        assert leg["fare_total_inr"] == 600
        assert leg["transfer_total_inr"] == 1000
        assert leg["total_inr"] == 1600
        assert leg["total_hours"] == 9

    def test_per_vehicle_fares_use_cab_count(self, trip_request):
        trip_request["travelers"] = 6  # two cabs
        ctx = TripContext.from_trip_request(trip_request)
        leg = leg_cost({"mode": "car", "fares_by_class": {"CAB": 5000}, "fare_unit": "per_vehicle", "duration_hours": 8}, "economy", ctx)
        assert leg["fare_total_inr"] == 10000
        assert leg["fare_per_person_inr"] is None

    def test_unpriced_options_are_never_selected(self, ctx):
        options = [_train(fares_by_class={}), _train(fares_by_class={"SL": 500}, id="priced")]
        assert pick_transport(options, "economy", ctx)["option"]["id"] == "priced"

    def test_comfort_values_time_more_than_economy(self, ctx):
        slow_cheap = _train(id="slow", fares_by_class={"SL": 300, "3A": 300}, duration_hours=20)
        fast_dear = _train(id="fast", fares_by_class={"SL": 700, "3A": 700}, duration_hours=5)
        assert pick_transport([slow_cheap, fast_dear], "economy", ctx)["option"]["id"] == "slow"
        assert pick_transport([slow_cheap, fast_dear], "comfort", ctx)["option"]["id"] == "fast"


class TestStays:
    STAYS = [
        {"name": "A", "cost_per_night_inr": 500, "rating": 2.5, "price_band": "budget"},
        {"name": "B", "cost_per_night_inr": 900, "rating": 3.8, "price_band": "budget"},
        {"name": "C", "cost_per_night_inr": 3000, "rating": 4.4, "price_band": "mid"},
        {"name": "D", "cost_per_night_inr": 9000, "rating": 4.9, "price_band": "premium"},
    ]

    def test_economy_picks_cheapest_decent_stay(self):
        assert pick_stay(self.STAYS, "economy")["name"] == "B"

    def test_comfort_picks_well_rated_mid_range(self):
        assert pick_stay(self.STAYS, "comfort")["name"] == "C"

    def test_no_priced_stays(self):
        assert pick_stay([{"name": "X", "cost_per_night_inr": None}], "economy") is None


class TestTiers:
    def test_two_tiers_with_consistent_totals(self, ctx, inputs):
        transport, stays, local = inputs
        plan = build_tiers(ctx, transport["options"], transport["route"], stays, local)
        economy, comfort = plan["budget_tiers"]
        assert (economy["tier"], comfort["tier"]) == ("economy", "comfort")
        for tier in plan["budget_tiers"]:
            parts = tier["breakdown"]
            assert tier["total_inr"] == pytest.approx(sum(parts.values()), abs=2)
            assert tier["per_person_inr"] == round(tier["total_inr"] / ctx.travelers)
        assert economy["total_inr"] < comfort["total_inr"]

    def test_economy_uses_real_train_fare_round_trip(self, ctx, inputs):
        transport, stays, local = inputs
        economy = build_tiers(ctx, transport["options"], transport["route"], stays, local)["budget_tiers"][0]
        # 2 travellers x Rs 330 sleeper x 2 directions
        assert economy["breakdown"]["transport"] == 1320
        assert economy["assumptions"]["transport"]["number"] == "16127"

    def test_accommodation_uses_rooms_and_nights(self, ctx, inputs):
        transport, stays, local = inputs
        economy = build_tiers(ctx, transport["options"], transport["route"], stays, local)["budget_tiers"][0]
        # 2 travellers share 1 room, 3 calendar days = 2 nights at the cheapest decent stay (Rs 1100)
        assert economy["breakdown"]["accommodation"] == 2200

    def test_selected_tier_follows_budget(self, trip_request, inputs):
        transport, stays, local = inputs
        trip_request["budget"] = 1_000_000
        rich = build_tiers(TripContext.from_trip_request(trip_request), transport["options"], transport["route"], stays, local)
        assert rich["selected_tier"] == "comfort" and not rich["overage_flag"]

        trip_request["budget"] = 500
        poor = build_tiers(TripContext.from_trip_request(trip_request), transport["options"], transport["route"], stays, local)
        assert poor["selected_tier"] == "economy"
        assert poor["overage_flag"] is True
        assert poor["overage_amount_inr"] > 0
        assert any("over your budget" in tip for tip in poor["savings_tips"])

    def test_missing_local_costs_are_estimated_and_flagged(self, ctx, inputs):
        transport, stays, _ = inputs
        plan = build_tiers(ctx, transport["options"], transport["route"], stays, {})
        assert any("food" in f for f in plan["estimated_fields"])

    def test_falls_back_to_distance_estimate_without_priced_options(self, ctx, inputs):
        _, stays, local = inputs
        plan = build_tiers(ctx, [], {"distance_km": 500, "drive_hours": 8}, stays, local)
        assert plan["budget_tiers"][0]["assumptions"]["transport"]["estimated"] is True
        assert any("distance" in f for f in plan["estimated_fields"])

    def test_raises_when_nothing_can_be_priced(self, ctx, inputs):
        _, stays, local = inputs
        with pytest.raises(ValueError):
            build_tiers(ctx, [], {}, stays, local)

    def test_meal_ceiling_guards_against_bad_prices(self, ctx, inputs):
        transport, stays, local = inputs
        plan = build_tiers(ctx, transport["options"], transport["route"], stays, local)
        assert plan["budget_tiers"][0]["assumptions"]["meal_cost_ceiling_pp_inr"] == 360  # 60% of mid-range Rs 600
