"""Scene timing and stable list paging, independent of I/O and rendering."""
from __future__ import annotations
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..core.airports import airport_label
from ..core.identity import manufacturer_for_aircraft_type, military_service_for_flight, operator_logo
from ..core.models import Aircraft, FlightMetadata
from ..core.presentation import display_carrier, passenger_ident
from ..core.selection import FilteredTracker
from ..core.tracker import AircraftTracker, distance_nm

from .presentation import flight_list_identifier

MetadataReader = Callable[[Aircraft], FlightMetadata]


def _callsign_metadata(aircraft):
    return FlightMetadata((aircraft.callsign or '').strip().upper()[:3])


def ranked_list_rows(nearby, metadata_for: MetadataReader, limit, highlights):
    """Keep priority and distance order, deferring hex-only rows until needed."""
    identified, fillers = [], []
    for aircraft, distance in nearby:
        metadata = metadata_for(aircraft)
        row = aircraft, distance, metadata
        if aircraft.hex_id in highlights or flight_list_identifier(aircraft, metadata) != aircraft.hex_id:
            identified.append(row)
            if len(identified) == limit:
                break
        elif len(fillers) < limit:
            fillers.append(row)
    return (identified + fillers)[:limit]


def single_candidates(tracker: FilteredTracker, latitude, longitude, count, metadata_for: MetadataReader):
    """Rank only at dwell boundaries, using local metadata and true distances."""
    priorities, identified, fillers = [], [], []
    cutoff = float('inf')
    for aircraft, distance in tracker.closest(latitude, longitude, None):
        if tracker.priority(aircraft):
            priorities.append((aircraft, distance))
            continue
        if len(priorities) >= count or distance > cutoff:
            break
        metadata = metadata_for(aircraft)
        if passenger_ident(aircraft, metadata) == aircraft.hex_id:
            if len(fillers) < count:
                fillers.append((aircraft, distance))
            continue

        carrier = display_carrier(aircraft, metadata)
        mark = (military_service_for_flight(aircraft.callsign, carrier)
                or operator_logo(carrier) or manufacturer_for_aircraft_type(metadata.aircraft_type))
        details = (bool(mark) + bool(metadata.aircraft_type)
                   + bool(airport_label(metadata.origin)) + bool(airport_label(metadata.destination)))
        score = distance * (1 - .05 * details)
        identified.append((score, aircraft, distance))
        if len(identified) + len(priorities) == count:
            # Even a fully described flight can reduce its ranking distance by only 20%.
            cutoff = max(row[0] for row in identified) / .8
    identified.sort(key=lambda row: row[0])
    if priorities or identified:
        return priorities + [(a, d) for _, a, d in identified[:max(0, count - len(priorities))]]
    return fillers


@dataclass
class FlightRotation:
    """Keep a selected flight pinned while refreshing its available data."""

    index: int = 0
    current: Aircraft | None = None
    deadline: float = 0.0
    metadata_for: MetadataReader | None = None
    following_id: str | None = None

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

        nearby = (single_candidates(tracker, latitude, longitude, count, self.metadata_for)
                  if self.metadata_for else tracker.closest(latitude, longitude, count))
        if not nearby:
            self.following_id = None
            self.current = None
            self.deadline = now + dwell_seconds
            return None

        chosen = nearby[self.index % len(nearby)]
        self.index += 1
        self.following_id = nearby[self.index % len(nearby)][0].hex_id
        self.current = chosen[0]
        self.deadline = now + dwell_seconds
        return chosen

    def is_dwelling(self, now: float) -> bool:
        return self.current is not None and now < self.deadline

    def next_aircraft(self, tracker: AircraftTracker) -> Aircraft | None:
        """Prefetch the next ranked flight only while it remains eligible."""
        return tracker.aircraft(self.following_id) if self.following_id else None


@dataclass
class SceneRotation:
    """Repeat explicitly timed single → map → list phases, skipping zeroes."""

    epoch: float | None = None
    started_at: float = 0.0
    deadline: float = 0.0

    def update(self, now: float, single_seconds: float, map_seconds: float,
               list_seconds: float, fixed: str = 'auto') -> str:
        durations = [('single', single_seconds), ('map', map_seconds), ('list', list_seconds)]
        if fixed != 'auto' and dict(durations).get(fixed, 0) > 0:
            durations = [(name, seconds if name == fixed else 0) for name, seconds in durations]
        total = sum(seconds for _, seconds in durations)
        if total == 0:
            self.started_at = self.deadline = now
            return 'off'
        if self.epoch is None:
            self.epoch = now
        elapsed = max(0, now - self.epoch)
        cycle = int(elapsed // total)
        offset = elapsed - cycle * total
        start = self.epoch + cycle * total
        for name, seconds in durations:
            if seconds > 0 and offset < seconds:
                self.started_at, self.deadline = start, start + seconds
                return name
            offset -= seconds
            start += seconds
        # Floating-point rounding at a boundary starts the following cycle.
        self.epoch = now
        return self.update(now, single_seconds, map_seconds, list_seconds, fixed)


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
    """Stable flight ordering, reconciled before advancing through full pages."""

    flights: tuple[tuple[Aircraft, float, FlightMetadata], ...]
    started_at: float
    page_seconds: float
    page_size: int = 5

    def page_count(self, flight_count: int | None = None) -> int:
        count = len(self.flights) if flight_count is None else flight_count
        return max(1, (count + self.page_size - 1) // self.page_size)

    def refresh(
        self, tracker: AircraftTracker, latitude: float, longitude: float, limit: int,
        *, metadata_for: MetadataReader | None = None, highlights=(),
    ) -> FlightListSnapshot:
        """Remove ineligible flights and backfill without reordering survivors.

        Preserve the phase deadline when the number of pages changes. Reading
        the tracker here never initiates enrichment or other network requests.
        """
        nearby = tracker.closest(latitude, longitude, None)
        available = {aircraft.hex_id for aircraft, _ in nearby}
        retained = [row for row in self.flights if row[0].hex_id in available][:limit]
        included = {row[0].hex_id for row in retained}
        if len(retained) < limit and len(available) > len(retained):
            additions = ((a, d) for a, d in nearby if a.hex_id not in included)
            retained.extend(ranked_list_rows(additions, metadata_for or _callsign_metadata,
                                             limit - len(retained), highlights))
            # Keep survivors stable within each group while filling a vacancy.
            retained.sort(key=lambda row: row[0].hex_id not in highlights
                          and flight_list_identifier(row[0], row[2]) == row[0].hex_id)
        if [row[0].hex_id for row in retained] == [row[0].hex_id for row in self.flights]:
            return self
        duration = self.page_seconds * self.page_count()
        return replace(self, flights=tuple(retained),
                       page_seconds=duration / self.page_count(len(retained)))

    def page_index(self, now: float, *, flight_count: int | None = None) -> int:
        last_page = self.page_count(flight_count) - 1
        elapsed = max(0.0, now - self.started_at)
        return min(int(elapsed // self.page_seconds), last_page)

    def _page_start(self, page_index: int, flight_count: int) -> int:
        # Overlap the final page instead of leaving trailing empty rows.
        return min(page_index * self.page_size, max(0, flight_count - self.page_size))

    def page(self, now: float) -> list[tuple[Aircraft, float, FlightMetadata]]:
        start = self._page_start(self.page_index(now), len(self.flights))
        return list(self.flights[start:start + self.page_size])

    def live_page(
        self, now: float, tracker: AircraftTracker,
        latitude: float, longitude: float,
        metadata_updates: dict[str | tuple[str, str], FlightMetadata],
    ) -> list[tuple[Aircraft, float, FlightMetadata]]:
        """Refresh row values while retaining the snapshot's original order."""
        rows = []
        for saved_aircraft, _, saved_metadata in self.flights:
            aircraft = tracker.aircraft(saved_aircraft.hex_id)
            if aircraft is None or aircraft.latitude is None or aircraft.longitude is None:
                continue
            distance = distance_nm(latitude, longitude, aircraft.latitude, aircraft.longitude)
            callsign = (aircraft.callsign or "").strip().upper()
            fallback = (saved_metadata if callsign == (saved_aircraft.callsign or '').strip().upper()
                        else FlightMetadata(callsign[:3]))
            metadata = metadata_updates.get((callsign, aircraft.hex_id),
                                            metadata_updates.get(callsign, fallback))
            rows.append((aircraft, distance, metadata))
        # Compact before slicing, including callers that have not yet refreshed.
        start = self._page_start(self.page_index(now, flight_count=len(rows)), len(rows))
        return rows[start:start + self.page_size]

    def prefetch_indices(self, now: float) -> range:
        """Return rows on the current page and the immediately following page."""
        page = self.page_index(now)
        start = self._page_start(page, len(self.flights))
        next_start = self._page_start(page + 1, len(self.flights))
        return range(start, min(next_start + self.page_size, len(self.flights)))

    def next_page_at(self, now: float) -> float | None:
        page_index = self.page_index(now)
        if (page_index + 1) * self.page_size >= len(self.flights):
            return None
        return self.started_at + (page_index + 1) * self.page_seconds
