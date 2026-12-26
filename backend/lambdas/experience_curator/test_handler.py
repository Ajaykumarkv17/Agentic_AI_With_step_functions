"""Tests for the Experience Curator agent."""
from unittest.mock import MagicMock, patch

import pytest

from backend.conftest import FakeGroundedSearch
from backend.lambdas.experience_curator.handler import (
    _load_holiday_calendar,
    curate_experiences,
    filter_holidays_for_dates,
    handler,
)

CALENDAR = [
    {"date": "2026-12-25", "name": "Christmas"},
    {"date": "2026-12-27", "name": "Local Holiday", "type": "regional", "region": "Tamil Nadu",
     "travel_impact": {"transport_demand": "high", "closures": ["banks"]}},
    {"date": "bad-date", "name": "Broken"},
    {"name": "No date"},
]


class TestHolidayFilter:
    def test_includes_only_dates_in_range(self):
        result = filter_holidays_for_dates(CALENDAR, "2026-12-26", "2026-12-28")
        assert [h["name"] for h in result] == ["Local Holiday"]

    def test_range_is_inclusive(self):
        assert len(filter_holidays_for_dates(CALENDAR, "2026-12-25", "2026-12-25")) == 1

    def test_invalid_input_returns_empty(self):
        assert filter_holidays_for_dates(CALENDAR, "", "") == []
        assert filter_holidays_for_dates(CALENDAR, "nope", "2026-12-28") == []

    def test_bundled_calendar_loads_without_s3(self):
        calendar = _load_holiday_calendar()
        assert len(calendar) > 10
        assert all("date" in h for h in calendar)


def test_output_has_real_experiences_and_events(ctx, fake_gs):
    with patch("backend.lambdas.experience_curator.handler._load_holiday_calendar", return_value=CALENDAR):
        out = curate_experiences(fake_gs, ctx)
    names = [e["name"] for e in out["experiences"]]
    assert "Andal Temple" in names and "Samayal Mess" in names
    assert {e["type"] for e in out["experiences"]} <= {"food", "culture", "adventure", "relaxation", "shopping", "sightseeing"}
    events = {e["name"]: e["source"] for e in out["festival_events"]}
    assert events == {"Pongal fair": "web", "Local Holiday": "holiday_calendar"}


def test_calendar_duplicates_of_web_events_are_not_repeated(ctx, fake_gs):
    calendar = [{"date": "2026-12-27", "name": "Pongal Fair", "type": "regional"}]
    with patch("backend.lambdas.experience_curator.handler._load_holiday_calendar", return_value=calendar):
        out = curate_experiences(fake_gs, ctx)
    assert [e["name"] for e in out["festival_events"]] == ["Pongal fair"]


def test_partial_failure_keeps_other_results(ctx):
    with patch("backend.lambdas.experience_curator.handler._load_holiday_calendar", return_value=[]):
        out = curate_experiences(FakeGroundedSearch(fail={"food", "events"}), ctx)
    assert out["experiences"] and all(e["type"] != "food" for e in out["experiences"])
    assert set(out["data_gaps"]) == {"food", "events"}


def test_total_failure_raises(ctx):
    with patch("backend.lambdas.experience_curator.handler._load_holiday_calendar", return_value=[]):
        with pytest.raises(RuntimeError):
            curate_experiences(FakeGroundedSearch(fail={"attractions", "food", "events"}), ctx)


@patch("backend.lambdas.experience_curator.handler.make_grounded_search")
@patch("backend.lambdas.experience_curator.handler.get_cb_table")
@patch("backend.lambdas.experience_curator.handler.get_table")
def test_handler_tracks_status(get_table, _cb, make_gs, trip_request, fake_gs):
    table = MagicMock()
    get_table.return_value = table
    make_gs.return_value = fake_gs
    out = handler({"itinerary_id": "id-1", "trip_request": trip_request}, None)
    statuses = [c.kwargs["ExpressionAttributeValues"][":status"] for c in table.update_item.call_args_list]
    assert statuses == ["running", "completed"]
    assert out["agent"] == "experience_curator"
