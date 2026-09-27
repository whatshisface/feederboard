"""Parsing for BaseStation's comma-separated SBS-1 messages."""
from __future__ import annotations

from datetime import datetime
import math
import re
from typing import Optional

from .models import Aircraft, utcnow


def _text(value: str) -> Optional[str]:
    value = value.strip()
    return value or None


def _integer(value: str) -> Optional[int]:
    try:
        return int(value.strip()) if value.strip() else None
    except ValueError:
        return None


def _number(value: str) -> Optional[float]:
    try:
        number = float(value.strip()) if value.strip() else None
        return number if number is not None and math.isfinite(number) else None
    except ValueError:
        return None


def parse_message(line: str, seen_at: Optional[datetime] = None) -> Optional[Aircraft]:
    """Parse a MSG record into the fields useful to the display.

    BaseStation publishes 22 comma-separated fields. It also sometimes sends
    other record types (for example SEL); those are intentionally ignored.
    """
    fields = line.rstrip("\r\n").split(",")
    if len(fields) < 22 or fields[0] != "MSG":
        return None
    hex_id = _text(fields[4])
    if not hex_id or not re.fullmatch(r"[0-9A-Fa-f]{6}", hex_id):
        return None
    on_ground = None
    if fields[21].strip() in {"-1", "0", "1"}:
        on_ground = fields[21].strip() in {"-1", "1"}
    latitude, longitude = _number(fields[14]), _number(fields[15])
    if (latitude is None or longitude is None
            or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
        latitude = longitude = None
    track = _number(fields[13])
    speed = _number(fields[12])
    return Aircraft(
        hex_id=hex_id.upper(),
        last_seen=seen_at or utcnow(),
        callsign=_text(fields[10]),
        altitude_ft=_integer(fields[11]),
        groundspeed_kts=speed if speed is not None and speed >= 0 else None,
        track_deg=track if track is not None and 0 <= track < 360 else None,
        latitude=latitude,
        longitude=longitude,
        vertical_rate_fpm=_integer(fields[16]),
        on_ground=on_ground,
    )
