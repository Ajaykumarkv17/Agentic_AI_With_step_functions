"""Tests for the Open-Meteo weather client (network replaced by a fake)."""
from datetime import date

import pytest

from backend.shared import open_meteo

TODAY = date(2026, 12, 25)


def _daily(start: date, days: int, tmax=32.0, tmin=23.0, rain_mm=0.0, code=2, prob=10):
    from datetime import timedelta
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    return {
        "time": dates,
        "weather_code": [code] * days,
        "temperature_2m_max": [tmax] * days,
        "temperature_2m_min": [tmin] * days,
        "precipitation_sum": [rain_mm] * days,
        "precipitation_probability_max": [prob] * days,
        "wind_speed_10m_max": [12.0] * days,
    }


class FakeFetch:
    def __init__(self, forecast=None, archive=None, geocode=None):
        self.forecast, self.archive, self.geocode = forecast, archive, geocode
        self.urls: list[str] = []

    def __call__(self, url, cache_key):
        self.urls.append(url)
        if "geocoding" in url:
            return self.geocode or {}
        if "archive-api" in url:
            return {"daily": self.archive}
        return {"daily": self.forecast}


class TestGeocode:
    def test_returns_first_match(self):
        fetch = FakeFetch(geocode={"results": [{"name": "Pushkar", "admin1": "Rajasthan", "latitude": 26.5, "longitude": 74.5}]})
        assert open_meteo.geocode("Pushkar", fetch)["state"] == "Rajasthan"

    def test_state_hint_disambiguates(self):
        fetch = FakeFetch(geocode={"results": [
            {"name": "Pushkar", "admin1": "Jammu and Kashmir", "latitude": 1, "longitude": 1},
            {"name": "Pushkar", "admin1": "Rajasthan", "latitude": 26.5, "longitude": 74.5},
        ]})
        assert open_meteo.geocode("Pushkar", fetch, "Rajasthan")["latitude"] == 26.5

    def test_unknown_place(self):
        assert open_meteo.geocode("Nowhere", FakeFetch(geocode={})) is None


class TestDailyWeather:
    def test_near_dates_use_the_real_forecast(self):
        fetch = FakeFetch(forecast=_daily(date(2026, 12, 26), 3, tmax=31.4, prob=70, code=63))
        days = open_meteo.daily_weather(9.5, 77.9, date(2026, 12, 26), date(2026, 12, 28), fetch, today=TODAY)
        assert [d["basis"] for d in days] == ["forecast"] * 3
        assert days[0]["temp_max_c"] == 31.4
        assert days[0]["conditions"] == "Rain"
        assert days[0]["precipitation_pct"] == 70
        assert not any("archive" in u for u in fetch.urls)

    def test_far_dates_use_historical_average(self):
        fetch = FakeFetch(archive=_daily(date(2025, 2, 10), 2, tmax=30.0, tmin=20.0, rain_mm=5.0))
        days = open_meteo.daily_weather(9.5, 77.9, date(2027, 2, 10), date(2027, 2, 11), fetch, today=TODAY)
        assert [d["basis"] for d in days] == ["historical_average"] * 2
        assert days[0]["precipitation_pct"] == 100.0  # rained on every sampled year
        assert sum("archive-api" in u for u in fetch.urls) == open_meteo.HISTORY_YEARS

    def test_trip_spanning_the_forecast_window_mixes_bases(self):
        fetch = FakeFetch(
            forecast=_daily(date(2026, 12, 30), 1),
            archive=_daily(date(2025, 1, 15), 1),
        )
        days = open_meteo.daily_weather(9.5, 77.9, date(2026, 12, 30), date(2027, 1, 15), fetch, today=TODAY)
        bases = [d["basis"] for d in days]
        assert bases[0] == "forecast"
        assert "historical_average" in bases

    def test_forecast_failure_falls_back_to_history(self):
        class Boom(FakeFetch):
            def __call__(self, url, cache_key):
                if "api.open-meteo.com/v1/forecast" in url:
                    raise RuntimeError("down")
                return super().__call__(url, cache_key)

        fetch = Boom(archive=_daily(date(2025, 12, 26), 2))
        days = open_meteo.daily_weather(9.5, 77.9, date(2026, 12, 26), date(2026, 12, 27), fetch, today=TODAY)
        assert [d["basis"] for d in days] == ["historical_average"] * 2

    def test_leap_day_shifts_safely(self):
        assert open_meteo._shift_year(date(2028, 2, 29), 1) == date(2027, 2, 28)

    @pytest.mark.parametrize("code,label", [(0, "Clear sky"), (95, "Thunderstorm"), (None, "Unknown"), (1234, "Mixed conditions")])
    def test_weather_code_labels(self, code, label):
        assert open_meteo.describe_weather_code(code) == label
