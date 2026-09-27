"""Scene timing and stable list paging, independent of I/O and rendering."""
from __future__ import annotations
from dataclasses import dataclass
from .models import Aircraft, FlightMetadata
from .tracker import AircraftTracker, distance_nm

@dataclass
class EmptyFeedReconnect:
    """Request receiver resets when a previously active feed becomes empty."""

    retry_seconds: float = 60.0
    saw_aircraft: bool = False
    next_retry: float | None = None

    def update(self, has_aircraft: bool, now: float) -> bool:
        if has_aircraft:
            self.saw_aircraft = True
            self.next_retry = None
            return False
        if not self.saw_aircraft:
            return False
        if self.next_retry is None or now >= self.next_retry:
            self.next_retry = now + self.retry_seconds
            return True
        return False

    def limit_deadline(self, deadline: float) -> float:
        if self.next_retry is None:
            return deadline
        return min(deadline, self.next_retry)


@dataclass
class FlightRotation:
    """Keep a selected flight pinned while refreshing its available data."""

    index: int = 0
    current: Aircraft | None = None
    deadline: float = 0.0

    def choose(
        self, tracker: AircraftTracker, latitude: float, longitude: float,
        count: int, dwell_seconds: float, now: float,
    ) -> tuple[Aircraft, float] | None:
        if self.current is not None and now < self.deadline:
            updated = tracker.aircraft(self.current.hex_id)
            if updated is not None and updated.latitude is not None and updated.longitude is not None:
                self.current = updated
                return self.current, distance_nm(
                    latitude, longitude, self.current.latitude, self.current.longitude,
                )
            self.current = None

        nearby = tracker.closest(latitude, longitude, count)
        if not nearby:
            self.current = None
            self.deadline = now + dwell_seconds
            return None

        chosen = nearby[self.index % len(nearby)]
        self.index += 1
        self.current = chosen[0]
        self.deadline = now + dwell_seconds
        return chosen

    def is_dwelling(self, now: float) -> bool:
        return self.current is not None and now < self.deadline

    def next_aircraft(
        self, tracker: AircraftTracker, latitude: float, longitude: float,
        count: int,
    ) -> Aircraft | None:
        """Peek at the next rotation candidate without advancing the index."""
        nearby = tracker.closest(latitude, longitude, count)
        return nearby[self.index % len(nearby)][0] if nearby else None


@dataclass
class SupplementalSceneRotation:
    """Run the map and nearby-flight list between single-flight dwells."""

    next_cycle: float
    scene: str | None = None
    deadline: float = 0.0
    started_at: float = 0.0

    def update(
        self, now: float, flight_is_dwelling: bool, interval_seconds: float,
        overview_duration_seconds: float, list_duration_seconds: float,
    ) -> str | None:
        if self.scene is not None and now < self.deadline:
            return self.scene
        if self.scene == "overview":
            self.scene = None
            if list_duration_seconds > 0:
                self.scene = "list"
                self.started_at = now
                self.deadline = now + list_duration_seconds
                return self.scene
            if self.next_cycle <= now:
                self.next_cycle = now + interval_seconds
        if self.scene == "list":
            self.scene = None
            if self.next_cycle <= now:
                self.next_cycle = now + interval_seconds
        if now >= self.next_cycle and not flight_is_dwelling:
            self.next_cycle = now + interval_seconds
            if overview_duration_seconds > 0:
                self.scene = "overview"
                self.started_at = now
                self.deadline = now + overview_duration_seconds
            elif list_duration_seconds > 0:
                self.scene = "list"
                self.started_at = now
                self.deadline = now + list_duration_seconds
        return self.scene


@dataclass
class OverviewZoomRotation:
    """Cycle map radii using configured zoom factors."""

    levels: tuple[float, ...]
    index: int = 0

    def next(self, base_radius_miles: float) -> tuple[float, float]:
        zoom = self.levels[self.index % len(self.levels)]
        self.index += 1
        return zoom, base_radius_miles / zoom


@dataclass(frozen=True)
class FlightListSnapshot:
    """A fixed nearest-flight ranking that advances in five-row pages."""

    flights: tuple[tuple[Aircraft, float, FlightMetadata], ...]
    started_at: float
    page_seconds: float
    page_size: int = 5

    def page_index(self, now: float) -> int:
        last_page = max(0, (len(self.flights) - 1) // self.page_size)
        elapsed = max(0.0, now - self.started_at)
        return min(int(elapsed // self.page_seconds), last_page)

    def page(self, now: float) -> list[tuple[Aircraft, float, FlightMetadata]]:
        start = self.page_index(now) * self.page_size
        return list(self.flights[start:start + self.page_size])

    def live_page(
        self, now: float, tracker: AircraftTracker,
        latitude: float, longitude: float,
        metadata_updates: dict[str, FlightMetadata],
    ) -> list[tuple[Aircraft, float, FlightMetadata]]:
        """Refresh row values while retaining the snapshot's original order."""
        start = self.page_index(now) * self.page_size
        rows = []
        for index in range(start, min(start + self.page_size, len(self.flights))):
            saved_aircraft, saved_distance, saved_metadata = self.flights[index]
            aircraft = tracker.aircraft(saved_aircraft.hex_id)
            if aircraft is None or aircraft.latitude is None or aircraft.longitude is None:
                continue
            distance = saved_distance
            if aircraft.latitude is not None and aircraft.longitude is not None:
                distance = distance_nm(
                    latitude, longitude, aircraft.latitude, aircraft.longitude,
                )
            callsign = (aircraft.callsign or "").strip().upper()
            rows.append((
                aircraft, distance, metadata_updates.get((callsign, aircraft.hex_id), metadata_updates.get(callsign, saved_metadata if callsign == (saved_aircraft.callsign or "").upper() else FlightMetadata(callsign[:3]))),
            ))
        return rows

    def prefetch_indices(self, now: float) -> range:
        """Return rows on the current page and the immediately following page."""
        start = self.page_index(now) * self.page_size
        return range(start, min(start + self.page_size * 2, len(self.flights)))

    def next_page_at(self, now: float) -> float | None:
        page_index = self.page_index(now)
        if (page_index + 1) * self.page_size >= len(self.flights):
            return None
        return self.started_at + (page_index + 1) * self.page_seconds
