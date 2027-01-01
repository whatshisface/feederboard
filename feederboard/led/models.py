"""Frame data specific to the low-resolution LED front end."""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..core.models import Aircraft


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
    friend_logo: Path | None = None
    airline_name: str = ''
    airline_name_offset: int = 0
    route_offset: int = 0
