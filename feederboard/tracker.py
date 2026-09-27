from __future__ import annotations

import math
import threading
from collections import deque
from datetime import datetime, timedelta
from dataclasses import replace

from .models import Aircraft, utcnow

EARTH_RADIUS_NM = 3440.065


def distance_nm(latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float) -> float:
    """Return the great-circle distance in nautical miles (haversine)."""
    lat_a, lon_a, lat_b, lon_b = map(math.radians, (latitude_a, longitude_a, latitude_b, longitude_b))
    d_lat, d_lon = lat_b - lat_a, lon_b - lon_a
    half_chord = math.sin(d_lat / 2) ** 2 + math.cos(lat_a) * math.cos(lat_b) * math.sin(d_lon / 2) ** 2
    return EARTH_RADIUS_NM * 2 * math.asin(min(1.0, math.sqrt(half_chord)))


def bearing_deg(latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float) -> float:
    """Return the initial great-circle bearing, clockwise from true north."""
    lat_a, lat_b = map(math.radians, (latitude_a, latitude_b))
    delta_longitude = math.radians(longitude_b - longitude_a)
    y = math.sin(delta_longitude) * math.cos(lat_b)
    x = math.cos(lat_a) * math.sin(lat_b) - math.sin(lat_a) * math.cos(lat_b) * math.cos(delta_longitude)
    return math.degrees(math.atan2(y, x)) % 360


class AircraftTracker:
    def __init__(self, stale_seconds: float = 120, position_stale_seconds: float = 60,
                 trail_points: int = 64, trail_duration_seconds: float = 120) -> None:
        self._aircraft: dict[str, Aircraft] = {}
        self._stale_after = timedelta(seconds=stale_seconds)
        self._position_after = timedelta(seconds=position_stale_seconds)
        self._trail_points = trail_points
        self._trail_after = timedelta(seconds=trail_duration_seconds)
        self._trail_interval = timedelta(seconds=trail_duration_seconds / max(1, trail_points - 1))
        self._trail_history: dict[str, deque[tuple[datetime, float, float]]] = {}
        self._lock = threading.Lock()
        self._updates = threading.Condition()
        self._generation = 0
        self.observer = None

    def update(self, update: Aircraft) -> None:
        """Merge sparse SBS updates; a position-only message keeps its callsign."""
        fields = ("callsign", "altitude_ft", "groundspeed_kts", "track_deg", "latitude", "longitude", "vertical_rate_fpm", "on_ground")
        with self._lock:
            self._remove_stale_locked()
            update = replace(update)
            previous = self._aircraft.get(update.hex_id)
            positioned = (update.latitude is not None and update.longitude is not None
                          and math.isfinite(update.latitude) and math.isfinite(update.longitude)
                          and -90 <= update.latitude <= 90 and -180 <= update.longitude <= 180)
            if not positioned:
                update.latitude = update.longitude = None
            update.position_seen = update.last_seen if positioned else (previous.position_seen if previous else None)
            update.trail = previous.trail if previous else ()
            if positioned and self._trail_points:
                history = self._trail_history.setdefault(update.hex_id, deque(maxlen=self._trail_points))
                point = (update.last_seen, update.latitude, update.longitude)
                if history and history[-1][1:] == point[1:]:
                    history[-1] = point
                elif not history or update.last_seen - history[-1][0] >= self._trail_interval:
                    history.append(point)
                update.trail = self._trail_coordinates(update, history)
            if previous:
                for field in fields:
                    value = getattr(update, field)
                    if value is None:
                        setattr(update, field, getattr(previous, field))
            changed = previous is None or any(getattr(update, field) != getattr(previous, field) for field in fields)
            self._aircraft[update.hex_id] = update
            self._remove_stale_locked()
        if self.observer:
            self.observer(update)
        if changed:
            with self._updates:
                self._generation += 1
                self._updates.notify_all()

    def generation(self) -> int:
        with self._updates:
            return self._generation

    def wait_for_change(self, generation: int, timeout: float) -> int:
        """Block until ADS-B data changes, or until a rotation deadline passes."""
        with self._updates:
            self._updates.wait_for(lambda: self._generation != generation, timeout)
            return self._generation

    def closest(
        self, latitude: float, longitude: float, count: int | None,
    ) -> list[tuple[Aircraft, float]]:
        with self._lock:
            self._remove_stale_locked()
            ranked = [
                (aircraft, distance_nm(latitude, longitude, aircraft.latitude, aircraft.longitude))
                for aircraft in self._aircraft.values()
                if aircraft.latitude is not None and aircraft.longitude is not None
            ]
        return sorted(ranked, key=lambda item: item[1])[:count]

    def aircraft(self, hex_id: str) -> Aircraft | None:
        """Return the latest non-stale data for one aircraft."""
        with self._lock:
            self._remove_stale_locked()
            aircraft = self._aircraft.get(hex_id)
            return replace(aircraft) if aircraft else None

    def all_aircraft(self) -> list[Aircraft]:
        """Return current non-stale aircraft, including those without position."""
        with self._lock:
            self._remove_stale_locked()
            return [replace(aircraft) for aircraft in self._aircraft.values()]

    def _trail_coordinates(self, aircraft: Aircraft,
                           history: deque[tuple[datetime, float, float]]) -> tuple[tuple[float, float], ...]:
        """Include the latest position without letting rapid updates evict older samples."""
        points = tuple((latitude, longitude) for _, latitude, longitude in history)
        current = (aircraft.latitude, aircraft.longitude)
        if not points or points[-1] != current:
            points = (*points, current)
        return points[-self._trail_points:]

    def _remove_stale_locked(self) -> None:
        now = utcnow()
        position_cutoff = now - self._position_after
        trail_cutoff = now - self._trail_after
        for key, aircraft in list(self._aircraft.items()):
            if aircraft.position_seen is not None and aircraft.position_seen < position_cutoff:
                self._aircraft[key] = replace(aircraft, latitude=None, longitude=None, trail=())
                self._trail_history.pop(key, None)
            elif key in self._trail_history:
                history = self._trail_history[key]
                if history and history[0][0] < trail_cutoff:
                    while history and history[0][0] < trail_cutoff:
                        history.popleft()
                    self._aircraft[key] = replace(aircraft, trail=self._trail_coordinates(aircraft, history))
        cutoff = now - self._stale_after
        for hex_id in [key for key, aircraft in self._aircraft.items() if aircraft.last_seen < cutoff]:
            del self._aircraft[hex_id]
            self._trail_history.pop(hex_id, None)
