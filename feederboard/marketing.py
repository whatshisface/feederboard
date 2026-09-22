"""Cached FlightAware AeroAPI lookup for a flight's marketed carrier."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any
from urllib.parse import quote
from urllib.request import Request, urlopen

from .models import FlightMetadata

MAJOR_ICAOS = frozenset({"AAL", "DAL", "UAL", "SWA", "ASA", "JBU", "FFT", "NKS"})
DISK_CACHE_SECONDS = 365 * 24 * 60 * 60


def _icao_prefix(value: object) -> str | None:
    value = str(value or "").upper()
    prefix = value[:3]
    return prefix if prefix in MAJOR_ICAOS else None


def _airport_code(flight: dict[str, Any], name: str) -> str | None:
    """Prefer IATA, then ICAO, from either AeroAPI airport response shape."""
    for key in (f"{name}_iata", f"{name}_icao", name):
        value = flight.get(key)
        if isinstance(value, dict):
            value = value.get("code_iata") or value.get("code_icao") or value.get("code")
        if value:
            return str(value).upper()
    return None


def metadata_from_response(payload: dict[str, Any], fallback: str) -> FlightMetadata:
    """Extract marketed identity, route, and type from one AeroAPI response."""
    for flight in payload.get("flights", []):
        # `ident_icao` is AeroAPI's primary published flight ident. Codeshares
        # are considered after it, preserving the airline's primary listing.
        candidate = _icao_prefix(flight.get("ident_icao"))
        if candidate:
            carrier = candidate
        else:
            carrier = None
        for codeshare in flight.get("codeshares", []) or []:
            candidate = _icao_prefix(codeshare.get("ident_icao") if isinstance(codeshare, dict) else codeshare)
            if candidate:
                carrier = carrier or candidate
        return FlightMetadata(
            carrier or fallback,
            _airport_code(flight, "origin"),
            _airport_code(flight, "destination"),
            str(flight["aircraft_type"]).upper() if flight.get("aircraft_type") else None,
        )
    return FlightMetadata(fallback)


def marketed_icao_from_response(payload: dict[str, Any]) -> str | None:
    """Backward-compatible helper for the carrier-only part of a lookup."""
    metadata = metadata_from_response(payload, "")
    return metadata.marketing_icao or None


class MarketingCarrierResolver:
    """Resolve operating callsigns online, persisting successes for one year."""
    def __init__(self, api_key: str | None, cache_path: str = "marketed_carriers.json", cache_seconds: float = 300) -> None:
        self._api_key = api_key
        self._cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, FlightMetadata | None]] = {}
        self._disk_cache_path = Path(cache_path)
        self._disk_cache = self._load_disk_cache()

    def _load_disk_cache(self) -> dict[str, dict[str, Any]]:
        try:
            contents = json.loads(self._disk_cache_path.read_text(encoding="utf-8"))
            return contents if isinstance(contents, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_disk_cache(self) -> None:
        try:
            self._disk_cache_path.write_text(json.dumps(self._disk_cache, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:
            # A read-only install should continue showing flights without cache.
            pass

    def _cached_lookup(self, callsign: str) -> FlightMetadata | None:
        now = time.monotonic()
        saved = self._disk_cache.get(callsign)
        if isinstance(saved, dict) and saved.get("expires_at", 0) > time.time() and _icao_prefix(saved.get("carrier")):
            return FlightMetadata(saved["carrier"], saved.get("origin"), saved.get("destination"), saved.get("aircraft_type"))
        cached = self._cache.get(callsign)
        if cached and cached[0] > now:
            return cached[1]
        return None

    def cached_or_fallback(self, callsign: str | None, fallback: str) -> FlightMetadata:
        """Return cache data only, without delaying a display mode with network I/O."""
        callsign = (callsign or "").strip().upper()
        return self._cached_lookup(callsign) or FlightMetadata(fallback)

    def resolve(self, callsign: str | None, fallback: str) -> FlightMetadata:
        callsign = (callsign or "").strip().upper()
        if not callsign:
            return FlightMetadata(fallback)
        now = time.monotonic()
        cached = self._cached_lookup(callsign)
        if cached:
            return cached
        in_memory = self._cache.get(callsign)
        if in_memory and in_memory[0] > now:
            return FlightMetadata(fallback)
        if not self._api_key:
            return FlightMetadata(fallback)
        try:
            request = Request(
                f"https://aeroapi.flightaware.com/aeroapi/flights/{quote(callsign)}",
                headers={"x-apikey": self._api_key, "Accept": "application/json"},
            )
            with urlopen(request, timeout=2.5) as response:
                result = metadata_from_response(json.load(response), fallback)
        except (OSError, ValueError, json.JSONDecodeError):
            result = None
        self._cache[callsign] = (now + self._cache_seconds, result)
        if result:
            self._disk_cache[callsign] = {
                "carrier": result.marketing_icao, "origin": result.origin,
                "destination": result.destination, "aircraft_type": result.aircraft_type,
                "expires_at": time.time() + DISK_CACHE_SECONDS,
            }
            self._save_disk_cache()
        return result or FlightMetadata(fallback)
