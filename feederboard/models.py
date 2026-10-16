from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional


@dataclass
class Aircraft:
    hex_id: str
    last_seen: datetime
    callsign: Optional[str] = None
    altitude_ft: Optional[int] = None
    groundspeed_kts: Optional[float] = None
    track_deg: Optional[float] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    vertical_rate_fpm: Optional[int] = None
    on_ground: Optional[bool] = None

    position_seen: Optional[datetime] = None
    trail: tuple[tuple[float, float], ...] = ()

    @property
    def label(self) -> str:
        return self.callsign or self.hex_id


@dataclass(frozen=True)
class DisplayFrame:
    aircraft: Aircraft
    distance_nm: float
    lines: tuple[str, ...]
    bearing_deg: Optional[float] = None
    marketing_icao: Optional[str] = None
    origin: Optional[str] = None
    destination: Optional[str] = None
    aircraft_type: Optional[str] = None
    registration: Optional[str] = None
    marketed_ident: Optional[str] = None


@dataclass(frozen=True)
class FlightMetadata:
    marketing_icao: str
    origin: Optional[str] = None
    destination: Optional[str] = None
    aircraft_type: Optional[str] = None
    registration: Optional[str] = None
    flight_id: Optional[str] = None
    hex_id: Optional[str] = None
    source: Optional[str] = None
    marketed_ident: Optional[str] = None
    identity_basis: Optional[str] = None
    codeshares: tuple[str, ...] = ()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
