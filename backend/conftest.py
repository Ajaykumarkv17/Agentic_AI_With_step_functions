"""Shared pytest fixtures: a fake web-grounded search client with canned answers."""

import pytest

from backend.shared.trip_context import TripContext

# Raw answers in the shape the model is asked to return (before normalisation).
CANNED = {
    "trains": {
        "origin_station": {"name": "Chennai Egmore", "code": "MS"},
        "destination_station": {"name": "Virudhunagar Junction", "code": "VPT", "is_nearest_railhead": False},
        "transfer_to_destination": None,
        "direct_train_available": True,
        "trains": [
            {"number": "16127", "name": "Guruvayur Express", "departure": "11:07", "arrival": "19:23",
             "duration_hours": "8h 16m", "runs_on": "Daily", "fares_inr": {"SL": 330, "3A": "₹940", "2A": 1300}},
            {"number": "12631", "name": "Nellai SF Express", "departure": "20:50", "arrival": "04:43",
             "duration_hours": 7.88, "runs_on": "Daily", "fares_inr": {"SL": 365, "3A": 940}},
            {"number": "20665", "name": "Vande Bharat", "departure": "15:10", "arrival": "21:20",
             "duration_hours": 6.17, "runs_on": "Mon,Wed", "fares_inr": {}},
        ],
        "notes": "",
    },
    "flights": {
        "origin_airport": {"name": "Chennai Airport", "code": "MAA"},
        "destination_airport": {"name": "Madurai Airport", "code": "IXM"},
        "transfer_to_destination": {"mode": "taxi", "distance_km": 50, "cost_inr": 1200, "duration_hours": 1.0, "description": "Taxi"},
        "flights": [
            {"airline": "IndiGo", "flight_number": "6E2593", "departure": "20:15", "arrival": "21:20",
             "duration_hours": 1.08, "stops": 0, "fare_inr": 6200},
        ],
        "notes": "",
    },
    "road": {
        "distance_km": 500, "drive_hours": 8, "taxi_one_way_inr": 6000,
        "buses": [
            {"operator": "IntrCity", "bus_type": "AC Sleeper", "departure": "21:10", "arrival": "05:40",
             "duration_hours": 8.5, "fare_inr": 700},
            {"operator": "KPN", "bus_type": "AC Seater", "departure": "22:00", "arrival": "06:00",
             "duration_hours": 8, "fare_inr": 750},
            {"operator": "SRS", "bus_type": "Sleeper", "departure": "21:30", "arrival": "05:30",
             "duration_hours": 8, "fare_inr": 800},
        ],
        "notes": "",
    },
    "stays": {
        "stays": [
            {"name": "Sri Ambal Grand", "type": "guest house", "area": "Town", "price_band": "budget",
             "cost_per_night_inr": 1100, "rating": 3.6, "highlights": ["Near station"]},
            {"name": "JK Residency", "type": "hotel", "area": "Town", "price_band": "mid",
             "cost_per_night_inr": 3200, "rating": 4.2, "highlights": ["Garden"]},
            {"name": "Hotel Sriram", "type": "hotel", "area": "Town", "price_band": "mid",
             "cost_per_night_inr": 2500, "rating": 4.0, "highlights": []},
        ],
        "notes": "",
    },
    "local_costs": {
        "food_per_person_per_day_inr": {"budget": 250, "mid": 600, "premium": 1200},
        "local_transport": {"budget_per_person_per_day_inr": 100, "cab_full_day_inr": 1500, "notes": ""},
        "activity_spend_per_person_per_day_inr": {"budget": 100, "mid": 300},
        "notes": "",
    },
    "attractions": {
        "attractions": [
            {"name": "Andal Temple", "type": "temple", "description": "Divya Desam temple.", "area": "Srivilliputhur",
             "entry_fee_inr": 0, "opening_hours": "06:00-13:00", "time_needed_hours": 2, "best_time_of_day": "morning", "closed_on": None},
            {"name": "Pilavakkal Dam", "type": "nature", "description": "Scenic reservoir.", "area": "Pilavakkal",
             "entry_fee_inr": "₹20", "opening_hours": "09:00-18:00", "time_needed_hours": 2, "best_time_of_day": "afternoon", "closed_on": None},
            {"name": "Ayyanar Falls", "type": "adventure", "description": "Waterfall.", "area": "Rajapalayam",
             "entry_fee_inr": 30, "opening_hours": "08:00-17:00", "time_needed_hours": 3, "best_time_of_day": "morning", "closed_on": None},
        ]
    },
    "food": {
        "food": [
            {"name": "Samayal Mess", "what_to_try": "Meals", "area": "Town", "cost_per_person_inr": 250, "meal": "lunch"},
            {"name": "Fry & Try", "what_to_try": "Street food", "area": "Town", "cost_per_person_inr": 950, "meal": "dinner"},
        ]
    },
    "events": {
        "events": [
            {"name": "Pongal fair", "date": "2026-12-27", "description": "Local fair", "location": "Town"},
            {"name": "Wrong-date fair", "date": "2026-08-14", "description": "Elsewhere in time", "location": "Town"},
        ]
    },
    "coordinates": {"name": "Virudhunagar", "latitude": 9.5872, "longitude": 77.9514},
    "climate": {"temp_max_c": 31, "temp_min_c": 23, "rain_chance_pct": 20, "conditions": "Partly cloudy", "notes": ""},
}


class FakeGroundedSearch:
    """Stands in for GroundedSearch and returns CANNED answers by topic."""

    def __init__(self, fail: set[str] | None = None, canned: dict | None = None):
        self.fail = fail or set()
        self.canned = canned or CANNED
        self.calls: list[str] = []

    def research(self, topic, task, schema, cache_key=None, ttl_seconds=0, max_tokens=0):
        self.calls.append(topic)
        if topic in self.fail:
            raise RuntimeError(f"{topic} unavailable")
        return {
            "data": self.canned[topic],
            "sources": [{"url": f"https://example.com/{topic}", "domain": "example.com"}],
            "queries": [f"{topic} query"],
            "grounded": True,
            "fetched_at": "2026-12-25T10:00:00+00:00",
            "from_cache": False,
            "stale": False,
        }


@pytest.fixture
def trip_request() -> dict:
    return {
        "query": "A good 2 day trip to Virudhunagar",
        "source": "Chennai",
        "dates": {"start": "2026-12-26", "end": "2026-12-28"},
        "budget": 12000,
        "travelers": 2,
        "preferences": ["food", "culture"],
        "resolved": {
            "destination": {"name": "Virudhunagar", "state": "Tamil Nadu"},
            "origin": {"name": "Chennai", "state": "Tamil Nadu"},
            "interests": ["food"],
            "must_do": [],
            "pace": "balanced",
            "stops": [],
            "scope_note": None,
        },
    }


@pytest.fixture
def ctx(trip_request) -> TripContext:
    return TripContext.from_trip_request(trip_request)


@pytest.fixture
def fake_gs() -> FakeGroundedSearch:
    return FakeGroundedSearch()
