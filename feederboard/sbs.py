"""Parsing for BaseStation's comma-separated SBS-1 messages."""
from __future__ import annotations

from datetime import datetime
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
        return float(value.strip()) if value.strip() else None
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
    if not hex_id:
        return None
    on_ground = None
    if fields[21].strip() in {"-1", "0", "1"}:
        on_ground = fields[21].strip() == "1"
    return Aircraft(
        hex_id=hex_id.upper(),
        last_seen=seen_at or utcnow(),
        callsign=_text(fields[10]),
        altitude_ft=_integer(fields[11]),
        groundspeed_kts=_number(fields[12]),
        track_deg=_number(fields[13]),
        latitude=_number(fields[14]),
        longitude=_number(fields[15]),
        vertical_rate_fpm=_integer(fields[16]),
        on_ground=on_ground,
    )
