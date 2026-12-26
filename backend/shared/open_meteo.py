"""Real weather data from Open-Meteo (https://open-meteo.com).

Open-Meteo is a free weather API that needs no API key. This module offers:

* :func:`geocode` - resolve a place name in India to coordinates.
* :func:`daily_weather` - one entry per travel date. Dates within the 16-day
  forecast window use the real forecast. Dates further out use the average of
  the same calendar dates in the previous three years (climate normals),
  clearly labelled ``historical_average``.

Open-Meteo's free tier is meant for non-commercial use. For a commercial
product use their paid plan.
"""

from __future__ import annotations

import logging
import urllib.parse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Callable

logger = logging.getLogger(__name__)

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# Open-Meteo allows 15 days ahead counted from the UTC date. Stay one day inside
# that limit so a local date that is already "tomorrow" in UTC cannot overshoot.
FORECAST_WINDOW_DAYS = 14
HISTORY_YEARS = 3
RAINY_DAY_MM = 1.0

# WMO weather interpretation codes
_WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
    65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain", 71: "Light snow",
    73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light rain showers",
    81: "Rain showers", 82: "Violent rain showers", 85: "Snow showers",
    86: "Heavy snow showers", 95: "Thunderstorm", 96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}

# A fetcher takes a URL and returns parsed JSON. Injected so that callers can
# route requests through the circuit-breaker backed ApiClient (or a test fake).
Fetcher = Callable[[str, str], dict]


def utc_today() -> date:
    """Today's date in UTC, the clock Open-Meteo's forecast window uses."""
    return datetime.now(timezone.utc).date()


def describe_weather_code(code: int | None) -> str:
    """Return a human readable label for a WMO weather code."""
    if code is None:
        return "Unknown"
    return _WMO.get(int(code), "Mixed conditions")


def _url(base: str, params: dict) -> str:
    return f"{base}?{urllib.parse.urlencode(params)}"


def geocode(name: str, fetch: Fetcher, state_hint: str | None = None) -> dict | None:
    """Resolve an Indian place name to coordinates.

    Args:
        name: Place name, e.g. ``"Virudhunagar"``.
        fetch: Callable ``(url, cache_key) -> dict``.
        state_hint: Optional state used to disambiguate duplicates.

    Returns:
        Dict with ``name``, ``state``, ``latitude``, ``longitude``,
        ``timezone``; or ``None`` when nothing matches.
    """
    url = _url(GEOCODE_URL, {"name": name, "count": 10, "language": "en", "format": "json", "countryCode": "IN"})
    payload = fetch(url, f"geocode_{name.lower().replace(' ', '-')}")
    results = payload.get("results") or []
    if not results:
        return None
    chosen = results[0]
    if state_hint:
        hint = state_hint.lower()
        for result in results:
            if hint in str(result.get("admin1", "")).lower():
                chosen = result
                break
    return {
        "name": chosen.get("name", name),
        "state": chosen.get("admin1"),
        "latitude": chosen["latitude"],
        "longitude": chosen["longitude"],
        "timezone": chosen.get("timezone", "Asia/Kolkata"),
    }


def _date_range(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _shift_year(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:  # 29 Feb
        return d.replace(year=d.year - years, day=28)


def _forecast_days(lat: float, lon: float, days: list[date], fetch: Fetcher) -> dict[date, dict]:
    """Real forecast for dates inside the forecast window."""
    url = _url(FORECAST_URL, {
        "latitude": lat,
        "longitude": lon,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,precipitation_sum,wind_speed_10m_max",
        "timezone": "auto",
        "start_date": days[0].isoformat(),
        "end_date": days[-1].isoformat(),
    })
    daily = fetch(url, f"forecast_{lat:.2f}_{lon:.2f}_{days[0]}_{days[-1]}").get("daily") or {}
    out: dict[date, dict] = {}
    for i, iso in enumerate(daily.get("time", [])):
        out[date.fromisoformat(iso)] = {
            "temp_min_c": _round(daily["temperature_2m_min"][i]),
            "temp_max_c": _round(daily["temperature_2m_max"][i]),
            "precipitation_pct": _round(daily["precipitation_probability_max"][i]),
            "precipitation_mm": _round(daily["precipitation_sum"][i]),
            "wind_kmh": _round(daily["wind_speed_10m_max"][i]),
            "conditions": describe_weather_code(daily["weather_code"][i]),
            "basis": "forecast",
        }
    return out


def _historical_days(lat: float, lon: float, days: list[date], fetch: Fetcher) -> dict[date, dict]:
    """Average the same calendar dates over the previous few years."""
    samples: dict[date, list[dict]] = {d: [] for d in days}
    for years_back in range(1, HISTORY_YEARS + 1):
        shifted = [_shift_year(d, years_back) for d in days]
        url = _url(ARCHIVE_URL, {
            "latitude": lat,
            "longitude": lon,
            "start_date": shifted[0].isoformat(),
            "end_date": shifted[-1].isoformat(),
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max",
            "timezone": "auto",
        })
        try:
            daily = fetch(url, f"archive_{lat:.2f}_{lon:.2f}_{shifted[0]}_{shifted[-1]}").get("daily") or {}
        except Exception:
            logger.warning("Open-Meteo archive request failed for -%dy", years_back, exc_info=True)
            continue
        by_shifted = {s.isoformat(): original for s, original in zip(shifted, days)}
        for i, iso in enumerate(daily.get("time", [])):
            original = by_shifted.get(iso)
            if original is not None:
                samples[original].append({
                    key: daily[key][i]
                    for key in ("weather_code", "temperature_2m_max", "temperature_2m_min",
                                "precipitation_sum", "wind_speed_10m_max")
                })

    out: dict[date, dict] = {}
    for d, rows in samples.items():
        rows = [r for r in rows if r["temperature_2m_max"] is not None]
        if not rows:
            continue
        n = len(rows)
        rainy = sum(1 for r in rows if (r["precipitation_sum"] or 0) >= RAINY_DAY_MM)
        code = Counter(r["weather_code"] for r in rows if r["weather_code"] is not None).most_common(1)
        out[d] = {
            "temp_min_c": _round(sum(r["temperature_2m_min"] for r in rows) / n),
            "temp_max_c": _round(sum(r["temperature_2m_max"] for r in rows) / n),
            "precipitation_pct": _round(100 * rainy / n),
            "precipitation_mm": _round(sum((r["precipitation_sum"] or 0) for r in rows) / n),
            "wind_kmh": _round(sum((r["wind_speed_10m_max"] or 0) for r in rows) / n),
            "conditions": describe_weather_code(code[0][0] if code else None),
            "basis": "historical_average",
        }
    return out


def _round(value) -> float | None:
    return None if value is None else round(float(value), 1)


def daily_weather(
    lat: float,
    lon: float,
    start: date,
    end: date,
    fetch: Fetcher,
    today: date | None = None,
) -> list[dict]:
    """Return one weather entry per date between ``start`` and ``end``.

    Args:
        lat: Latitude.
        lon: Longitude.
        start: First travel date.
        end: Last travel date.
        fetch: Callable ``(url, cache_key) -> dict``.
        today: Override for the current date (tests).

    Returns:
        List of dicts with ``date`` plus temperature, rain, conditions and a
        ``basis`` of ``forecast`` or ``historical_average``.
    """
    today = today or utc_today()
    days = _date_range(start, end)
    horizon = today + timedelta(days=FORECAST_WINDOW_DAYS)
    near = [d for d in days if today <= d <= horizon]
    far = [d for d in days if d not in near]

    results: dict[date, dict] = {}
    if near:
        try:
            results.update(_forecast_days(lat, lon, near, fetch))
        except Exception:
            logger.warning("Open-Meteo forecast failed; using climate averages", exc_info=True)
            far = days
    missing = [d for d in days if d not in results]
    if missing or far:
        want = sorted(set(far) | set(missing))
        results.update(_historical_days(lat, lon, want, fetch))

    return [{"date": d.isoformat(), **results[d]} for d in days if d in results]
