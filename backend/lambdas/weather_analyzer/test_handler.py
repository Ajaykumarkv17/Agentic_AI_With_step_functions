"""Tests for the Weather Analyzer agent."""
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from backend.conftest import CANNED, FakeGroundedSearch
from backend.lambdas.weather_analyzer.handler import (
    _compute_monsoon_warning,
    analyze_weather,
    build_advisories,
    handler,
)
from backend.shared.trip_context import TripContext
from backend.shared.test_open_meteo import FakeFetch, _daily

GEOCODE = {"results": [{"name": "Virudunagar", "admin1": "Tamil Nadu", "latitude": 9.58, "longitude": 77.95}]}


def _day(**kw):
    base = {"date": "2026-12-26", "temp_min_c": 22, "temp_max_c": 30, "precipitation_pct": 10, "precipitation_mm": 0}
    return {**base, **kw}


class TestAdvisories:
    def test_rain_heat_and_cold_rules(self):
        rainy, packing = build_advisories([_day(precipitation_pct=80)])
        assert any("Rain is likely" in a for a in rainy) and "Compact umbrella or rain jacket" in packing

        hot, packing = build_advisories([_day(temp_max_c=41)])
        assert any("41" in a for a in hot) and "Sunscreen and sunglasses" in packing

        cold, packing = build_advisories([_day(temp_min_c=6)])
        assert any("warm layers" in a for a in cold) and "Warm jacket" in packing

    def test_pleasant_weather_has_no_warnings(self):
        advisories, _ = build_advisories([_day()])
        assert advisories == []

    def test_empty_input(self):
        assert build_advisories([]) == ([], [])

    def test_monsoon_months(self):
        assert _compute_monsoon_warning("2026-07-01", "2026-07-03") is True
        assert _compute_monsoon_warning("2026-12-01", "2026-12-03") is False


class TestAnalyzeWeather:
    def test_real_forecast_for_near_dates(self, ctx):
        fetch = FakeFetch(geocode=GEOCODE, forecast=_daily(date(2026, 12, 26), 3, prob=75, rain_mm=12, code=63))
        with patch("backend.shared.open_meteo.utc_today", return_value=date(2026, 12, 25)):
            out = analyze_weather(ctx, fetch)
        assert out["data_basis"] == "forecast"
        assert out["is_fallback"] is False
        assert len(out["daily_forecasts"]) == 3
        assert out["daily_forecasts"][0]["destination"] == "Virudhunagar"
        assert out["advisories"]
        assert out["location"]["latitude"] == 9.58

    def test_unknown_spelling_uses_web_coordinates(self, ctx, fake_gs):
        fetch = FakeFetch(geocode={}, forecast=_daily(date(2026, 12, 26), 3))
        with patch("backend.shared.open_meteo.utc_today", return_value=date(2026, 12, 25)):
            out = analyze_weather(ctx, fetch, fake_gs)
        assert fake_gs.calls == ["coordinates"]
        assert out["location"]["latitude"] == CANNED["coordinates"]["latitude"]
        assert out["is_fallback"] is False

    def test_far_dates_are_labelled_historical(self, trip_request):
        trip_request["dates"] = {"start": "2027-03-10", "end": "2027-03-11"}
        ctx = TripContext.from_trip_request(trip_request)
        fetch = FakeFetch(geocode=GEOCODE, archive=_daily(date(2026, 3, 10), 2))
        with patch("backend.shared.open_meteo.utc_today", return_value=date(2026, 12, 25)):
            out = analyze_weather(ctx, fetch)
        assert out["data_basis"] == "historical_average"
        assert any("beyond the 16-day forecast" in n["message"] for n in out["notices"])

    def test_open_meteo_outage_falls_back_to_researched_climate(self, ctx, fake_gs):
        def down(url, key):
            raise RuntimeError("down")

        out = analyze_weather(ctx, down, fake_gs)
        assert out["is_fallback"] is True
        assert out["data_basis"] == "typical_month"
        assert len(out["daily_forecasts"]) == 3
        assert out["daily_forecasts"][0]["temp_max_c"] == 31

    def test_outage_without_fallback_client_raises(self, ctx):
        def down(url, key):
            raise RuntimeError("down")

        with pytest.raises(RuntimeError):
            analyze_weather(ctx, down, None)


@patch("backend.lambdas.weather_analyzer.handler.make_grounded_search")
@patch("backend.lambdas.weather_analyzer.handler.ApiClient")
@patch("backend.lambdas.weather_analyzer.handler.CircuitBreaker")
@patch("backend.lambdas.weather_analyzer.handler.get_cb_table")
@patch("backend.lambdas.weather_analyzer.handler.get_table")
def test_handler_tracks_status(get_table, _cb, _breaker, _api, make_gs, trip_request):
    table = MagicMock()
    get_table.return_value = table
    make_gs.return_value = FakeGroundedSearch()
    with patch("backend.lambdas.weather_analyzer.handler.analyze_weather", return_value={"agent": "weather_analyzer"}):
        out = handler({"itinerary_id": "id-1", "trip_request": trip_request}, None)
    statuses = [c.kwargs["ExpressionAttributeValues"][":status"] for c in table.update_item.call_args_list]
    assert statuses == ["running", "completed"]
    assert out["agent"] == "weather_analyzer"
