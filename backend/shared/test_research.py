"""Tests for research normalisation and transport assembly."""
import pytest

from backend.conftest import CANNED, FakeGroundedSearch
from backend.shared import research


class TestCoercion:
    @pytest.mark.parametrize("value,expected", [
        (1200, 1200.0), ("₹1,200", 1200.0), ("300-400", 350.0), ("~ 85 rupees", 85.0), (None, None), ("free", None), (True, None),
    ])
    def test_to_number(self, value, expected):
        assert research.to_number(value) == expected

    @pytest.mark.parametrize("value,expected", [
        ("08h 16m", 8.27), ("7:30", 7.5), (7.5, 7.5), ("45 min", 0.75), ("2 hrs", 2.0), (None, None), ("n/a", None),
    ])
    def test_to_hours(self, value, expected):
        assert research.to_hours(value) == expected

    @pytest.mark.parametrize("value,expected", [
        ("20:50", "20:50"), ("8:05 pm", "20:05"), ("12:10 AM", "00:10"), ("soon", None), (None, None), ("25:00", None),
    ])
    def test_to_clock(self, value, expected):
        assert research.to_clock(value) == expected

    def test_activity_type_aliases(self):
        assert research.normalise_activity_type("Temple") == "culture"
        assert research.normalise_activity_type("nature") == "sightseeing"
        assert research.normalise_activity_type("food") == "food"
        assert research.normalise_activity_type("???") == "sightseeing"


class TestTransport:
    def _options(self, ctx, fake_gs):
        results = {
            "trains": research.research_trains(fake_gs, ctx),
            "flights": research.research_flights(fake_gs, ctx),
            "road": research.research_road(fake_gs, ctx),
        }
        return research.build_transport_options(ctx, results["trains"], results["flights"], results["road"])

    def test_trains_are_normalised(self, ctx, fake_gs):
        result = research.research_trains(fake_gs, ctx)
        first = result["data"]["trains"][0]
        assert first["number"] == "16127"
        assert first["duration_hours"] == 8.27
        assert first["fares_inr"] == {"SL": 330, "3A": 940, "2A": 1300}
        assert result["grounded"] is True

    def test_build_transport_options_covers_every_mode(self, ctx, fake_gs):
        out = self._options(ctx, fake_gs)
        modes = {o["mode"] for o in out["options"]}
        assert modes == {"train", "flight", "bus", "car"}
        assert out["route"]["distance_km"] == 500
        assert out["hubs"]["destination_airport"]["code"] == "IXM"

    def test_overnight_train_arrives_next_day(self, ctx, fake_gs):
        out = self._options(ctx, fake_gs)
        nellai = next(o for o in out["options"] if o["number"] == "12631")
        assert nellai["arrival_day_offset"] == 1
        assert next(o for o in out["options"] if o["number"] == "16127")["arrival_day_offset"] == 0

    def test_train_without_fares_is_kept_but_unpriced(self, ctx, fake_gs):
        vande = next(o for o in self._options(ctx, fake_gs)["options"] if o["number"] == "20665")
        assert vande["fare_inr"] is None

    def test_taxi_is_priced_per_vehicle(self, ctx, fake_gs):
        taxi = next(o for o in self._options(ctx, fake_gs)["options"] if o["mode"] == "car")
        assert taxi["fare_unit"] == "per_vehicle"
        assert taxi["fare_inr"] == 6000

    def test_flight_carries_airport_transfer(self, ctx, fake_gs):
        flight = next(o for o in self._options(ctx, fake_gs)["options"] if o["mode"] == "flight")
        assert flight["transfer"]["cost_inr"] == 1200

    def test_outlier_bus_fares_are_dropped(self, ctx):
        canned = {**CANNED, "road": {**CANNED["road"], "buses": CANNED["road"]["buses"] + [
            {"operator": "Package Tour", "bus_type": "x", "departure": "08:00", "arrival": "20:00", "duration_hours": 12, "fare_inr": 9000},
        ]}}
        gs = FakeGroundedSearch(canned=canned)
        out = research.build_transport_options(ctx, None, None, research.research_road(gs, ctx))
        assert "Package Tour" not in {o["name"] for o in out["options"]}

    def test_missing_sources_are_tolerated(self, ctx):
        out = research.build_transport_options(ctx, None, None, None)
        assert out == {"options": [], "route": {}, "hubs": {}}


class TestOtherResearch:
    def test_stays_get_price_bands_and_types(self, ctx, fake_gs):
        stays = research.research_stays(fake_gs, ctx)["data"]["stays"]
        assert stays[0]["type"] == "guesthouse"
        assert {s["price_band"] for s in stays} <= {"budget", "mid", "premium"}

    def test_implausible_nightly_rates_are_dropped(self, ctx):
        base = {"type": "hotel", "area": "Town", "rating": 4.0, "highlights": []}
        stays = [{**base, "name": f"S{i}", "cost_per_night_inr": p} for i, p in enumerate([1500, 2000, 2500, 3000, 90000])]
        gs = FakeGroundedSearch(canned={**CANNED, "stays": {"stays": stays}})
        names = [s["name"] for s in research.research_stays(gs, ctx)["data"]["stays"]]
        assert "S4" not in names and len(names) == 4

    def test_attractions_are_typed_and_priced(self, ctx, fake_gs):
        items = research.research_attractions(fake_gs, ctx)["data"]["attractions"]
        assert [i["type"] for i in items] == ["culture", "sightseeing", "adventure"]
        assert items[1]["cost_inr"] == 20

    def test_events_outside_the_trip_dates_are_dropped(self, ctx, fake_gs):
        events = research.research_events(fake_gs, ctx)["data"]["events"]
        assert [e["name"] for e in events] == ["Pongal fair"]

    def test_coordinates_outside_india_are_rejected(self, ctx):
        gs = FakeGroundedSearch(canned={**CANNED, "coordinates": {"name": "X", "latitude": 48.8, "longitude": 2.3}})
        assert research.research_coordinates(gs, ctx)["data"]["latitude"] is None

    def test_run_parallel_isolates_failures(self):
        results, errors = research.run_parallel({"ok": lambda: {"v": 1}, "bad": lambda: 1 / 0})
        assert results == {"ok": {"v": 1}}
        assert "bad" in errors

    def test_merge_sources_dedupes_by_url(self):
        merged = research.merge_sources([{"url": "a"}, {"url": "b"}], [{"url": "a"}])
        assert [s["url"] for s in merged] == ["a", "b"]
