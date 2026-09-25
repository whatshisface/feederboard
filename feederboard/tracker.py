from __future__ import annotations

import math
import threading
from datetime import timedelta
from typing import Iterable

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
    def __init__(self, stale_seconds: float = 120) -> None:
        self._aircraft: dict[str, Aircraft] = {}
        self._stale_after = timedelta(seconds=stale_seconds)
        self._lock = threading.Lock()
        self._updates = threading.Condition()
        self._generation = 0

    def update(self, update: Aircraft) -> None:
        """Merge sparse SBS updates; a position-only message keeps its callsign."""
        fields = ("callsign", "altitude_ft", "groundspeed_kts", "track_deg", "latitude", "longitude", "vertical_rate_fpm", "on_ground")
        with self._lock:
            previous = self._aircraft.get(update.hex_id)
            if previous:
                for field in fields:
                    value = getattr(update, field)
                    if value is None:
                        setattr(update, field, getattr(previous, field))
            changed = previous is None or any(getattr(update, field) != getattr(previous, field) for field in fields)
            self._aircraft[update.hex_id] = update
            self._remove_stale_locked()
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
            return self._aircraft.get(hex_id)

    def all_aircraft(self) -> list[Aircraft]:
        """Return current non-stale aircraft, including those without position."""
        with self._lock:
            self._remove_stale_locked()
            return list(self._aircraft.values())

    def _remove_stale_locked(self) -> None:
        cutoff = utcnow() - self._stale_after
        for hex_id in [key for key, aircraft in self._aircraft.items() if aircraft.last_seen < cutoff]:
            del self._aircraft[hex_id]
