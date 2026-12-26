"""Trip context shared by every agent.

The Trip Resolver Lambda turns the free-text query into a concrete
destination and stores it under ``trip_request["resolved"]``. Every agent then
builds a :class:`TripContext` from the same enriched request so that they all
reason about the same origin, destination and dates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date


def parse_iso_date(value: str) -> date:
    """Parse a ``YYYY-MM-DD`` string (a longer ISO timestamp is accepted)."""
    return date.fromisoformat(str(value)[:10])


@dataclass(frozen=True)
class TripContext:
    """Normalised view of a trip request."""

    query: str
    source: str
    source_state: str
    destination: str
    destination_state: str
    start: date
    end: date
    travelers: int
    budget: float
    preferences: list[str] = field(default_factory=list)
    interests: list[str] = field(default_factory=list)
    must_do: list[str] = field(default_factory=list)
    pace: str = "balanced"

    @property
    def num_days(self) -> int:
        """Number of calendar days including start and end."""
        return (self.end - self.start).days + 1

    @property
    def nights(self) -> int:
        """Number of nights at the destination."""
        return max(self.num_days - 1, 0)

    @property
    def rooms(self) -> int:
        """Rooms needed assuming double occupancy."""
        return max(1, math.ceil(self.travelers / 2))

    @property
    def cabs(self) -> int:
        """Cars needed assuming four passengers per cab."""
        return max(1, math.ceil(self.travelers / 4))

    @property
    def destination_label(self) -> str:
        """Destination with its state, e.g. ``"Virudhunagar, Tamil Nadu"``."""
        return f"{self.destination}, {self.destination_state}" if self.destination_state else self.destination

    @property
    def source_label(self) -> str:
        """Origin with its state when known."""
        return f"{self.source}, {self.source_state}" if self.source_state else self.source

    @classmethod
    def from_trip_request(cls, trip_request: dict) -> "TripContext":
        """Build a context from a (resolved) trip request dict."""
        resolved = trip_request.get("resolved") or {}
        dest = resolved.get("destination") or {}
        origin = resolved.get("origin") or {}
        dates = trip_request.get("dates") or {}
        source = (origin.get("name") or trip_request.get("source") or "").strip()
        destination = (dest.get("name") or "").strip()
        if not destination:
            raise ValueError("Trip request has no resolved destination")
        if not source:
            raise ValueError("Trip request has no source city")
        return cls(
            query=str(trip_request.get("query", "")),
            source=source,
            source_state=str(origin.get("state") or ""),
            destination=destination,
            destination_state=str(dest.get("state") or ""),
            start=parse_iso_date(dates["start"]),
            end=parse_iso_date(dates["end"]),
            travelers=max(1, int(trip_request.get("travelers") or 1)),
            budget=float(trip_request.get("budget") or 0),
            preferences=list(trip_request.get("preferences") or []),
            interests=list(resolved.get("interests") or []),
            must_do=list(resolved.get("must_do") or []),
            pace=str(resolved.get("pace") or "balanced"),
        )
