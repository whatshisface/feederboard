"""Cached flight metadata with FlightRadar24 primary and FlightAware fallback."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .models import FlightMetadata

DISK_CACHE_SECONDS = 365 * 24 * 60 * 60
CACHE_VERSION = 3
DEFAULT_CACHE_DATABASE = "feederboard-cache.sqlite3"

# These operators fly marketed services for other airlines. Their AeroAPI
# codeshares can therefore supply the passenger-facing carrier identity.
REGIONAL_ICAOS = frozenset({"RPA", "ENY", "PDT", "JIA", "ASH", "SKW", "EDV"})
PREFERRED_REGIONAL_PARTNERS = ("AAL", "DAL", "UAL")


def _icao_prefix(value: object) -> str | None:
    value = str(value or "").strip().upper()
    prefix = value[:3]
    return prefix if len(prefix) == 3 and prefix.isalpha() else None


def _airport_code(flight: dict[str, Any], name: str) -> str | None:
    """Prefer IATA, then ICAO, from either AeroAPI airport response shape."""
    for key in (f"{name}_iata", f"{name}_icao", name):
        value = flight.get(key)
        if isinstance(value, dict):
            value = value.get("code_iata") or value.get("code_icao") or value.get("code")
        if value:
            return str(value).upper()
    return None


def metadata_from_response(
    payload: dict[str, Any], fallback: str, operating_icao: str | None = None,
) -> FlightMetadata:
    """Extract marketed identity, route, and type from one AeroAPI response."""
    for flight in payload.get("flights", []):
        primary = _icao_prefix(flight.get("ident_icao"))
        actual = _icao_prefix(flight.get("actual_ident_icao"))
        operating = _icao_prefix(operating_icao) or actual or primary
        carrier = primary or fallback

        if operating in REGIONAL_ICAOS:
            candidates = []
            if primary and primary != operating:
                candidates.append(primary)
            for codeshare in flight.get("codeshares", []) or []:
                candidate = _icao_prefix(
                    codeshare.get("ident_icao") if isinstance(codeshare, dict) else codeshare
                )
                if candidate and candidate != operating:
                    candidates.append(candidate)
            preferred = next(
                (partner for partner in PREFERRED_REGIONAL_PARTNERS if partner in candidates),
                None,
            )
            carrier = preferred or (candidates[0] if candidates else fallback)
        return FlightMetadata(
            carrier or fallback,
            _airport_code(flight, "origin"),
            _airport_code(flight, "destination"),
            str(flight["aircraft_type"]).upper() if flight.get("aircraft_type") else None,
            str(flight["registration"]).upper() if flight.get("registration") else None,
        )
    return FlightMetadata(fallback)


def metadata_from_flightradar_response(
    payload: dict[str, Any], fallback: str,
) -> FlightMetadata:
    """Extract display metadata from a Flight Summary Light response."""
    for flight in payload.get("data", []):
        return FlightMetadata(
            _icao_prefix(flight.get("painted_as"))
            or _icao_prefix(flight.get("operating_as"))
            or fallback,
            str(flight["orig_icao"]).upper() if flight.get("orig_icao") else None,
            str(flight.get("dest_icao_actual") or flight.get("dest_icao")).upper()
            if flight.get("dest_icao_actual") or flight.get("dest_icao") else None,
            str(flight["type"]).upper() if flight.get("type") else None,
            str(flight.get("reg") or flight.get("registration")).upper()
            if flight.get("reg") or flight.get("registration") else None,
        )
    return FlightMetadata(fallback)


class CacheDatabase:
    """SQLite storage for flight metadata and permanent airport mappings."""

    def __init__(
        self,
        path: str = DEFAULT_CACHE_DATABASE,
        legacy_metadata_path: str | None = "marketed_carriers.json",
        legacy_airport_path: str | None = "airport_codes.json",
    ) -> None:
        database_path = Path(path)
        is_new = not database_path.exists()
        self._connection = sqlite3.connect(database_path)
        self._connection.execute("PRAGMA synchronous = NORMAL")
        self._connection.executescript("""
            CREATE TABLE IF NOT EXISTS flight_metadata (
                callsign TEXT PRIMARY KEY,
                carrier TEXT NOT NULL,
                origin TEXT,
                destination TEXT,
                aircraft_type TEXT,
                registration TEXT,
                expires_at REAL NOT NULL,
                version INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS airport_codes (
                icao TEXT PRIMARY KEY,
                iata TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS aircraft_metadata (
                icao TEXT PRIMARY KEY,
                aircraft_type TEXT,
                registration TEXT,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_flight_metadata_expires_at
                ON flight_metadata (expires_at);
        """)
        columns = {
            row[1] for row in self._connection.execute(
                "PRAGMA table_info(flight_metadata)"
            )
        }
        if "registration" not in columns:
            self._connection.execute(
                "ALTER TABLE flight_metadata ADD COLUMN registration TEXT"
            )
        if is_new:
            self._import_legacy(legacy_metadata_path, legacy_airport_path)
        self._connection.execute(
            "DELETE FROM flight_metadata WHERE version != ? OR expires_at <= ?",
            (CACHE_VERSION, time.time()),
        )
        self._connection.commit()

    @staticmethod
    def _read_legacy(path: str | None) -> dict[str, Any]:
        if not path:
            return {}
        try:
            contents = json.loads(Path(path).read_text(encoding="utf-8"))
            return contents if isinstance(contents, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _import_legacy(
        self, metadata_path: str | None, airport_path: str | None,
    ) -> None:
        now = time.time()
        for callsign, saved in self._read_legacy(metadata_path).items():
            if (not isinstance(saved, dict) or saved.get("version") != CACHE_VERSION
                    or saved.get("expires_at", 0) <= now
                    or not _icao_prefix(saved.get("carrier"))):
                continue
            self._connection.execute(
                """INSERT OR REPLACE INTO flight_metadata
                   (callsign, carrier, origin, destination, aircraft_type,
                    registration, expires_at, version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(callsign).strip().upper(), saved["carrier"], saved.get("origin"),
                    saved.get("destination"), saved.get("aircraft_type"),
                    saved.get("registration"), saved["expires_at"], CACHE_VERSION,
                ),
            )
        for icao, iata in self._read_legacy(airport_path).items():
            icao = str(icao).strip().upper()
            iata = str(iata).strip().upper()
            if icao and iata:
                self._connection.execute(
                    "INSERT OR REPLACE INTO airport_codes (icao, iata) VALUES (?, ?)",
                    (icao, iata),
                )
        self._connection.commit()

    def get_flight(self, callsign: str) -> FlightMetadata | None:
        row = self._connection.execute(
            """SELECT carrier, origin, destination, aircraft_type, registration
               FROM flight_metadata
               WHERE callsign = ? AND version = ? AND expires_at > ?""",
            (callsign, CACHE_VERSION, time.time()),
        ).fetchone()
        return FlightMetadata(*row) if row else None

    def put_flight(
        self, callsign: str, metadata: FlightMetadata, expires_at: float,
    ) -> None:
        self._connection.execute(
            """INSERT OR REPLACE INTO flight_metadata
               (callsign, carrier, origin, destination, aircraft_type,
                registration, expires_at, version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                callsign, metadata.marketing_icao, metadata.origin,
                metadata.destination, metadata.aircraft_type,
                metadata.registration, expires_at, CACHE_VERSION,
            ),
        )
        self._connection.commit()

    def get_airport(self, icao: str) -> str | None:
        row = self._connection.execute(
            "SELECT iata FROM airport_codes WHERE icao = ?", (icao,),
        ).fetchone()
        return str(row[0]) if row else None

    def put_airport(self, icao: str, iata: str) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO airport_codes (icao, iata) VALUES (?, ?)",
            (icao, iata),
        )
        self._connection.commit()

    def get_aircraft(self, icao: str) -> tuple[str | None, str | None] | None:
        row = self._connection.execute(
            "SELECT aircraft_type, registration FROM aircraft_metadata WHERE icao = ?",
            (icao,),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def put_aircraft(
        self, icao: str, aircraft_type: str | None, registration: str | None,
    ) -> None:
        self._connection.execute(
            """INSERT INTO aircraft_metadata
                   (icao, aircraft_type, registration, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(icao) DO UPDATE SET
                   aircraft_type = COALESCE(excluded.aircraft_type, aircraft_metadata.aircraft_type),
                   registration = COALESCE(excluded.registration, aircraft_metadata.registration),
                   updated_at = excluded.updated_at""",
            (icao, aircraft_type, registration, time.time()),
        )
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()


class AirportCodeResolver:
    """Permanently cache FlightRadar24 Airports Light ICAO-to-IATA results."""

    def __init__(
        self, api_key: str | None, database: CacheDatabase,
    ) -> None:
        self._api_key = api_key
        self._database = database

    def cached(self, code: str | None) -> str | None:
        """Translate from the permanent cache without making an API request."""
        code = str(code or "").strip().upper()
        if not code:
            return None
        if len(code) == 3:
            return code
        return self._database.get_airport(code) or code

    def resolve(self, code: str | None) -> str | None:
        code = str(code or "").strip().upper()
        if not code:
            return None
        if len(code) == 3:
            return code
        cached_code = self._database.get_airport(code)
        if cached_code:
            return cached_code
        if not self._api_key:
            return code

        request = Request(
            f"https://fr24api.flightradar24.com/api/static/airports/{quote(code)}/light",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Accept": "application/json",
                "Accept-Version": "v1",
                "User-Agent": "FR24 API Python SDK/1.0.0",
            },
        )
        try:
            with urlopen(request, timeout=2.5) as response:
                payload = json.load(response)
        except (OSError, ValueError, json.JSONDecodeError):
            return code

        iata = str(payload.get("iata") or code).strip().upper()
        self._database.put_airport(code, iata)
        return iata


def marketed_icao_from_response(payload: dict[str, Any]) -> str | None:
    """Backward-compatible helper for the carrier-only part of a lookup."""
    metadata = metadata_from_response(payload, "")
    return metadata.marketing_icao or None


class MarketingCarrierResolver:
    """Resolve operating callsigns online, persisting successes for one year."""

    def __init__(
        self, flightradar_api_key: str | None = None,
        flightaware_api_key: str | None = None,
        cache_database_path: str = DEFAULT_CACHE_DATABASE,
        cache_seconds: float = 300,
        legacy_metadata_path: str | None = "marketed_carriers.json",
        legacy_airport_path: str | None = "airport_codes.json",
        flightradar_enabled: bool = True,
        flightaware_enabled: bool = True,
    ) -> None:
        self._flightradar_api_key = flightradar_api_key if flightradar_enabled else None
        self._flightaware_api_key = flightaware_api_key if flightaware_enabled else None
        self._cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, FlightMetadata | None]] = {}
        self._database = CacheDatabase(
            cache_database_path, legacy_metadata_path, legacy_airport_path,
        )
        self._airports = AirportCodeResolver(self._flightradar_api_key, self._database)

    def with_aircraft_cache(
        self, icao: str, metadata: FlightMetadata,
        observed_registration: str | None = None,
    ) -> FlightMetadata:
        """Merge and retain already-seen aircraft data without any API call."""
        icao = str(icao or "").strip().upper()
        observed_registration = str(observed_registration or "").strip().upper() or None
        cached = self._database.get_aircraft(icao) if icao else None
        cached_type, cached_registration = cached or (None, None)
        aircraft_type = metadata.aircraft_type or cached_type
        registration = metadata.registration or observed_registration or cached_registration
        if icao and (aircraft_type or registration):
            if cached != (aircraft_type, registration):
                self._database.put_aircraft(icao, aircraft_type, registration)
        return FlightMetadata(
            metadata.marketing_icao, metadata.origin, metadata.destination,
            aircraft_type, registration,
        )

    def _normalize_airports(
        self, metadata: FlightMetadata, allow_api: bool,
    ) -> FlightMetadata:
        convert = self._airports.resolve if allow_api else self._airports.cached
        return FlightMetadata(
            metadata.marketing_icao,
            convert(metadata.origin),
            convert(metadata.destination),
            metadata.aircraft_type,
            metadata.registration,
        )

    def _cached_lookup(self, callsign: str) -> FlightMetadata | None:
        now = time.monotonic()
        saved = self._database.get_flight(callsign)
        if saved:
            return saved
        cached = self._cache.get(callsign)
        if cached and cached[0] > now:
            return cached[1]
        return None

    def cached_or_fallback(self, callsign: str | None, fallback: str) -> FlightMetadata:
        """Return cache data only, without delaying a display mode with network I/O."""
        callsign = (callsign or "").strip().upper()
        cached = self._cached_lookup(callsign)
        return (
            self._normalize_airports(cached, allow_api=False)
            if cached else FlightMetadata(fallback)
        )

    def _resolve_flightradar(self, callsign: str, fallback: str) -> FlightMetadata | None:
        if not self._flightradar_api_key:
            return None
        now = datetime.now(timezone.utc).replace(microsecond=0)
        query = urlencode({
            "callsigns": callsign,
            "flight_datetime_from": (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "flight_datetime_to": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sort": "desc",
            "limit": 1,
        })
        request = Request(
            f"https://fr24api.flightradar24.com/api/flight-summary/light?{query}",
            headers={
                "Authorization": f"Bearer {self._flightradar_api_key}",
                "Accept": "application/json",
                "Accept-Version": "v1",
                "User-Agent": "FR24 API Python SDK/1.0.0",
            },
        )
        try:
            with urlopen(request, timeout=2.5) as response:
                payload = json.load(response)
            if not payload.get("data"):
                return None
            metadata = metadata_from_flightradar_response(payload, fallback)
            return FlightMetadata(
                metadata.marketing_icao,
                self._airports.resolve(metadata.origin),
                self._airports.resolve(metadata.destination),
                metadata.aircraft_type,
                metadata.registration,
            )
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _resolve_flightaware(self, callsign: str, fallback: str) -> FlightMetadata | None:
        if not self._flightaware_api_key:
            return None
        request = Request(
            f"https://aeroapi.flightaware.com/aeroapi/flights/{quote(callsign)}",
            headers={
                "x-apikey": self._flightaware_api_key,
                "Accept": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=2.5) as response:
                payload = json.load(response)
            if not payload.get("flights"):
                return None
            return metadata_from_response(payload, fallback, callsign[:3])
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def resolve(self, callsign: str | None, fallback: str) -> FlightMetadata:
        callsign = (callsign or "").strip().upper()
        if not callsign:
            return FlightMetadata(fallback)
        now = time.monotonic()
        cached = self._cached_lookup(callsign)
        if cached:
            normalized = self._normalize_airports(cached, allow_api=True)
            if normalized != cached:
                self._database.put_flight(
                    callsign, normalized, time.time() + DISK_CACHE_SECONDS,
                )
            return normalized
        in_memory = self._cache.get(callsign)
        if in_memory and in_memory[0] > now:
            return FlightMetadata(fallback)
        if not self._flightradar_api_key and not self._flightaware_api_key:
            return FlightMetadata(fallback)
        result = (
            self._resolve_flightradar(callsign, fallback)
            or self._resolve_flightaware(callsign, fallback)
        )
        if result:
            result = self._normalize_airports(result, allow_api=True)
        self._cache[callsign] = (now + self._cache_seconds, result)
        if result:
            self._database.put_flight(
                callsign, result, time.time() + DISK_CACHE_SECONDS,
            )
        return result or FlightMetadata(fallback)

    def close(self) -> None:
        self._database.close()
