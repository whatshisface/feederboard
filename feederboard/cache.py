"""SQLite persistence and atomic, restart-safe API request budgets."""
from __future__ import annotations
import json
import math
from pathlib import Path
import sqlite3
import time
from typing import Any
from .models import FlightMetadata

CACHE_VERSION = 4
DEFAULT_CACHE_DATABASE = "feederboard-cache.sqlite3"


def _icao_prefix(value):
    value = str(value or "").strip().upper()[:3]
    return value if len(value) == 3 and value.isalpha() else None


class CacheDatabase:
    """SQLite storage for flight, airport, and aircraft metadata."""

    def __init__(
        self,
        path: str = DEFAULT_CACHE_DATABASE,
        legacy_metadata_path: str | None = "marketed_carriers.json",
        legacy_airport_path: str | None = "airport_codes.json",
    ) -> None:
        database_path = Path(path)
        is_new = not database_path.exists()
        self._connection = sqlite3.connect(database_path)
        try:
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = NORMAL")
            existing = {row[1] for row in self._connection.execute("PRAGMA table_info(flight_metadata)")}
            if existing and "lookup_icao" not in existing:
                # A callsign-only entry cannot establish the identity of today's aircraft.
                self._connection.execute("DROP TABLE flight_metadata")
            self._connection.executescript("""
                CREATE TABLE IF NOT EXISTS flight_metadata (
                    callsign TEXT NOT NULL,
                    lookup_icao TEXT NOT NULL DEFAULT '',
                    flight_id TEXT,
                    hex_id TEXT,
                    source TEXT,
                    carrier TEXT NOT NULL,
                    origin TEXT,
                    destination TEXT,
                    aircraft_type TEXT,
                    registration TEXT,
                    expires_at REAL NOT NULL,
                    version INTEGER NOT NULL,
                    PRIMARY KEY(callsign, lookup_icao)
                );
                CREATE TABLE IF NOT EXISTS airport_metadata (
                    icao TEXT PRIMARY KEY,
                    iata TEXT NOT NULL,
                    name TEXT
                );
                CREATE TABLE IF NOT EXISTS aircraft_metadata (
                    icao TEXT PRIMARY KEY,
                    aircraft_type TEXT,
                    registration TEXT,
                    updated_at REAL NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_flight_metadata_expires_at
                    ON flight_metadata (expires_at);
            """)
            aircraft_columns = {row[1] for row in self._connection.execute("PRAGMA table_info(aircraft_metadata)")}
            if "verified" not in aircraft_columns:
                self._connection.execute("ALTER TABLE aircraft_metadata ADD COLUMN verified INTEGER NOT NULL DEFAULT 0")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS api_usage (
                hour INTEGER NOT NULL, provider TEXT NOT NULL, endpoint TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0, successes INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0, denied INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(hour, provider, endpoint))""")
            self._connection.execute("DELETE FROM api_usage WHERE hour < ?", (int(time.time() // 3600) - 24 * 90,))
            columns = {
                row[1] for row in self._connection.execute(
                    "PRAGMA table_info(flight_metadata)"
                )
            }
            if "registration" not in columns:
                self._connection.execute(
                    "ALTER TABLE flight_metadata ADD COLUMN registration TEXT"
                )
            old_airport_table = self._connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'airport_codes'"
            ).fetchone()
            if old_airport_table:
                self._connection.execute(
                    """INSERT OR IGNORE INTO airport_metadata (icao, iata)
                       SELECT icao, iata FROM airport_codes"""
                )
                self._connection.execute("DROP TABLE airport_codes")
            if is_new:
                self._import_legacy(legacy_metadata_path, legacy_airport_path)
            self._connection.execute(
                "DELETE FROM flight_metadata WHERE version != ? OR expires_at <= ?",
                (CACHE_VERSION, time.time()),
            )
            self._connection.commit()
        except Exception:
            self._connection.close()
            raise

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
                    or type(saved.get("expires_at")) not in (int, float)
                    or not math.isfinite(saved["expires_at"])
                    or saved["expires_at"] <= now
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
                    "INSERT OR REPLACE INTO airport_metadata (icao, iata) VALUES (?, ?)",
                    (icao, iata),
                )
        self._connection.commit()

    def get_flight(self, callsign: str, icao: str = "") -> FlightMetadata | None:
        row = self._connection.execute(
            """SELECT carrier, origin, destination, aircraft_type, registration,
                      flight_id, hex_id, source FROM flight_metadata
               WHERE callsign = ? AND lookup_icao = ? AND version = ? AND expires_at > ?""",
            (callsign, icao, CACHE_VERSION, time.time()),
        ).fetchone()
        return FlightMetadata(*row) if row else None

    def put_flight(self, callsign: str, metadata: FlightMetadata, expires_at: float,
                   icao: str = "") -> None:
        with self._connection:
            self._connection.execute("DELETE FROM flight_metadata WHERE expires_at <= ?", (time.time(),))
            self._connection.execute(
                """INSERT OR REPLACE INTO flight_metadata
                   (callsign, lookup_icao, carrier, origin, destination, aircraft_type,
                    registration, flight_id, hex_id, source, expires_at, version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (callsign, icao, metadata.marketing_icao, metadata.origin, metadata.destination,
                 metadata.aircraft_type, metadata.registration, metadata.flight_id,
                 metadata.hex_id, metadata.source, expires_at, CACHE_VERSION),
            )

    def update_airports(self, callsign: str, icao: str, metadata: FlightMetadata) -> None:
        # Normalizing airport labels must not extend a flight's original lifetime.
        with self._connection:
            self._connection.execute(
                "UPDATE flight_metadata SET origin = ?, destination = ? WHERE callsign = ? AND lookup_icao = ?",
                (metadata.origin, metadata.destination, callsign, icao),
            )

    def get_airport(self, icao: str) -> str | None:
        metadata = self.get_airport_metadata(icao)
        return metadata[0] if metadata else None

    def get_airport_metadata(self, icao: str) -> tuple[str, str | None] | None:
        row = self._connection.execute(
            "SELECT iata, name FROM airport_metadata WHERE icao = ?", (icao,),
        ).fetchone()
        return (str(row[0]), str(row[1]) if row[1] else None) if row else None

    def put_airport(self, icao: str, iata: str, name: str | None = None) -> None:
        self._connection.execute(
            """INSERT INTO airport_metadata (icao, iata, name) VALUES (?, ?, ?)
               ON CONFLICT(icao) DO UPDATE SET
                   iata = excluded.iata,
                   name = COALESCE(excluded.name, airport_metadata.name)""",
            (icao, iata, name),
        )
        self._connection.commit()

    def airports_missing_names(self) -> list[str]:
        return [
            str(row[0]) for row in self._connection.execute(
                """SELECT icao FROM airport_metadata
                   WHERE name IS NULL OR trim(name) = '' ORDER BY icao"""
            )
        ]

    def get_aircraft(self, icao: str) -> tuple[str | None, str | None] | None:
        row = self._connection.execute(
            "SELECT aircraft_type, registration FROM aircraft_metadata WHERE icao = ? AND verified = 1",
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
                   aircraft_type = COALESCE(excluded.aircraft_type, CASE WHEN aircraft_metadata.verified = 1 THEN aircraft_metadata.aircraft_type END),
                   registration = COALESCE(excluded.registration, CASE WHEN aircraft_metadata.verified = 1 THEN aircraft_metadata.registration END),
                   updated_at = excluded.updated_at, verified = 1""",
            (icao, aircraft_type, registration, time.time()),
        )
        self._connection.commit()

    def reserve_request(self, provider: str, endpoint: str, hourly_limit: int,
                        daily_limit: int, now: float | None = None) -> bool:
        hour = int((time.time() if now is None else now) // 3600)
        day_start = hour // 24 * 24
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute("DELETE FROM api_usage WHERE hour < ?", (hour - 24 * 90,))
            hourly = self._connection.execute(
                "SELECT COALESCE(SUM(requests), 0) FROM api_usage WHERE hour = ?", (hour,),
            ).fetchone()[0]
            daily = self._connection.execute(
                "SELECT COALESCE(SUM(requests), 0) FROM api_usage WHERE hour >= ? AND hour < ?",
                (day_start, day_start + 24),
            ).fetchone()[0]
            allowed = not ((hourly_limit and hourly >= hourly_limit) or (daily_limit and daily >= daily_limit))
            self._connection.execute(
                """INSERT INTO api_usage (hour, provider, endpoint, requests, denied)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(hour, provider, endpoint) DO UPDATE SET
                   requests = requests + excluded.requests, denied = denied + excluded.denied""",
                (hour, provider, endpoint, int(allowed), int(not allowed)),
            )
        return allowed

    def record_response(self, provider: str, endpoint: str, success: bool, hour: int) -> None:
        with self._connection:
            self._connection.execute(
                """UPDATE api_usage SET successes = successes + ?, errors = errors + ?
                   WHERE hour = ? AND provider = ? AND endpoint = ?""",
                (int(success), int(not success), hour, provider, endpoint),
            )

    def usage(self) -> list[dict]:
        day_start = int(time.time() // 86400) * 24
        return [dict(zip(('provider', 'endpoint', 'requests', 'successes', 'errors', 'denied'), row))
                for row in self._connection.execute(
                    """SELECT provider, endpoint, SUM(requests), SUM(successes), SUM(errors), SUM(denied)
                       FROM api_usage WHERE hour >= ? AND hour < ? GROUP BY provider, endpoint""",
                    (day_start, day_start + 24))]

    def close(self) -> None:
        self._connection.close()
