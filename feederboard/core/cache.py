"""SQLite persistence and atomic, restart-safe API result budgets."""
from __future__ import annotations
from dataclasses import replace
import json
import math
from pathlib import Path
import sqlite3
import time
from typing import Any, NamedTuple
from .airports import airport_code, known_airport_code, route_quality
from .identity import ON_DEMAND_OPERATORS, is_military_flight, is_registration_callsign
from .models import FlightMetadata

CACHE_VERSION = 5
DEFAULT_FLIGHT_CACHE_SECONDS = 30 * 24 * 60 * 60
DEFAULT_CACHE_DATABASE = "feederboard-cache.sqlite3"
SHORT_FLIGHT_CACHE_SECONDS = 5 * 60 * 60
ON_DEMAND_FLIGHT_CACHE_SECONDS = 24 * 60 * 60


class RouteGeneration(NamedTuple):
    expires_at: float
    updated_at: float


def flight_cache_expiry(callsign: str, carrier: str, origin: str | None, destination: str | None,
                        *, now: float, expires_at: float, registration: str | None = None) -> float:
    """Cap a new entry's configured or supplier-provided expiry."""
    callsign, carrier = callsign.strip().upper(), str(carrier or '').strip().upper()
    if (route_quality(origin, destination) < 3 or is_registration_callsign(callsign, registration)
            or is_military_flight(callsign, carrier)):
        return min(expires_at, now + SHORT_FLIGHT_CACHE_SECONDS)
    if carrier in ON_DEMAND_OPERATORS or (callsign[:3] in ON_DEMAND_OPERATORS and callsign[3:4].isdigit()):
        return min(expires_at, now + ON_DEMAND_FLIGHT_CACHE_SECONDS)
    return expires_at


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
            self._connection.executescript("""
                CREATE TABLE IF NOT EXISTS flight_metadata (
                    callsign TEXT PRIMARY KEY,
                    flight_id TEXT,
                    source TEXT,
                    carrier TEXT NOT NULL,
                    origin TEXT,
                    destination TEXT,
                    aircraft_type TEXT,
                    expires_at REAL NOT NULL,
                    version INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS airport_metadata (
                    icao TEXT PRIMARY KEY,
                    iata TEXT NOT NULL,
                    name TEXT,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS aircraft_metadata (
                    icao TEXT PRIMARY KEY,
                    aircraft_type TEXT,
                    registration TEXT,
                    updated_at REAL NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS peer_identity (
                    id INTEGER PRIMARY KEY CHECK(id=1), node TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS peer_provenance (
                    kind TEXT NOT NULL, key TEXT NOT NULL, origin_node TEXT NOT NULL,
                    received_at REAL NOT NULL, PRIMARY KEY(kind,key));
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
            self._connection.execute("""CREATE TABLE IF NOT EXISTS fr24_credit_usage (
                token_hash TEXT PRIMARY KEY, attempted_at REAL, checked_at REAL,
                credits REAL, error TEXT, check_session TEXT NOT NULL DEFAULT '')""")
            credit_columns = {row[1] for row in self._connection.execute('PRAGMA table_info(fr24_credit_usage)')}
            if 'check_session' not in credit_columns:
                self._connection.execute("ALTER TABLE fr24_credit_usage ADD COLUMN check_session TEXT NOT NULL DEFAULT ''")
            self._connection.executescript('''
                CREATE TABLE IF NOT EXISTS flightaware_spend_usage (
                    token_hash TEXT PRIMARY KEY, attempted_at REAL, checked_at REAL,
                    day_start INTEGER, month_start INTEGER, day_cost INTEGER, month_cost INTEGER,
                    error TEXT);
                CREATE TABLE IF NOT EXISTS flightaware_spend_reservations (
                    id INTEGER PRIMARY KEY, attempted_at REAL NOT NULL, cost INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_flightaware_spend_time
                    ON flightaware_spend_reservations(attempted_at);
            ''')
            usage_columns = {row[1] for row in self._connection.execute('PRAGMA table_info(api_usage)')}
            for column in ('results', 'reserved'):
                if column not in usage_columns:
                    self._connection.execute(f'ALTER TABLE api_usage ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0')
            self._connection.execute("DELETE FROM api_usage WHERE hour < ?", (int(time.time() // 3600) - 24 * 90,))
            self._connection.commit()
            self._migrate_metadata()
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

    def _migrate_metadata(self):
        # Serialize metadata migrations with other connections.
        with self._connection:
            self._connection.execute('BEGIN IMMEDIATE')
            now = time.time()
            columns = {row[1] for row in self._connection.execute('PRAGMA table_info(flight_metadata)')}
            if {'lookup_icao', 'hex_id', 'registration'} & columns or not {'flight_id', 'source'} <= columns:
                if {'lookup_icao', 'hex_id', 'registration'} <= columns:
                    # Rescue verified aircraft details before removing identity
                    # columns, without overwriting newer permanent aircraft data.
                    rows = self._connection.execute("""SELECT hex_id, aircraft_type, registration
                        FROM flight_metadata WHERE hex_id != '' AND hex_id = lookup_icao
                        ORDER BY expires_at DESC""").fetchall()
                    for hex_id, aircraft_type, registration in rows:
                        if not (aircraft_type or registration):
                            continue
                        self._connection.execute("""INSERT INTO aircraft_metadata
                            (icao, aircraft_type, registration, updated_at, verified)
                            VALUES (?, ?, ?, ?, 1) ON CONFLICT(icao) DO UPDATE SET
                            aircraft_type = CASE WHEN aircraft_metadata.verified = 1
                                THEN COALESCE(aircraft_metadata.aircraft_type, excluded.aircraft_type)
                                ELSE excluded.aircraft_type END,
                            registration = CASE WHEN aircraft_metadata.verified = 1
                                THEN COALESCE(aircraft_metadata.registration, excluded.registration)
                                ELSE excluded.registration END, verified = 1""",
                            (hex_id, aircraft_type, registration, now))
                self._connection.execute("""CREATE TABLE flight_metadata_new (
                    callsign TEXT PRIMARY KEY, flight_id TEXT, source TEXT,
                    carrier TEXT NOT NULL, origin TEXT, destination TEXT, aircraft_type TEXT,
                    expires_at REAL NOT NULL, version INTEGER NOT NULL, updated_at REAL NOT NULL)""")
                # Retain the freshest route/type for each flight number, without
                # renewing its expiry or transferring an old aircraft's identity.
                flight_id = 'flight_id' if 'flight_id' in columns else 'NULL'
                source = 'source' if 'source' in columns else 'NULL'
                updated_at = 'updated_at' if 'updated_at' in columns else 'NULL'
                self._connection.execute(f"""INSERT OR REPLACE INTO flight_metadata_new
                    SELECT callsign, {flight_id}, {source}, carrier, origin, destination,
                           aircraft_type, expires_at, ?, COALESCE(NULLIF({updated_at}, 0), ?)
                    FROM flight_metadata
                    WHERE expires_at > ? ORDER BY expires_at ASC, callsign ASC""",
                    (CACHE_VERSION, now, now))
                self._connection.execute('DROP TABLE flight_metadata')
                self._connection.execute('ALTER TABLE flight_metadata_new RENAME TO flight_metadata')
            # Serialize additive migrations too, without invalidating the 30-day cache.
            columns = {row[1] for row in self._connection.execute('PRAGMA table_info(flight_metadata)')}
            for name in ('marketed_ident', 'identity_basis', 'codeshares'):
                if name not in columns:
                    self._connection.execute(f'ALTER TABLE flight_metadata ADD COLUMN {name} TEXT')
            self._connection.execute('CREATE INDEX IF NOT EXISTS idx_flight_metadata_expires_at ON flight_metadata (expires_at)')
            for table in ('flight_metadata', 'airport_metadata'):
                columns = {row[1] for row in self._connection.execute(f'PRAGMA table_info({table})')}
                if 'updated_at' not in columns:
                    self._connection.execute(f'ALTER TABLE {table} ADD COLUMN updated_at REAL NOT NULL DEFAULT 0')
                self._connection.execute(f'UPDATE {table} SET updated_at = ? WHERE updated_at IS NULL OR updated_at = 0',
                                         (now,))
            # Older provider adapters could cache coordinate strings in route fields.
            for endpoint in ('origin', 'destination'):
                self._connection.execute(f'''UPDATE flight_metadata SET {endpoint} = NULL
                    WHERE length(trim({endpoint})) NOT BETWEEN 3 AND 4
                       OR trim({endpoint}) GLOB '*[^A-Za-z0-9]*' ''')
            if self._connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='airport_codes'").fetchone():
                self._connection.execute('''INSERT OR IGNORE INTO airport_metadata (icao, iata, updated_at)
                                            SELECT icao, iata, ? FROM airport_codes''', (now,))
                self._connection.execute('DROP TABLE airport_codes')
            routes = self._connection.execute('''SELECT callsign, origin, destination
                FROM flight_metadata WHERE source = 'airframes' AND expires_at > ?''', (now,)).fetchall()
            for callsign, origin, destination in routes:
                cleaned = (self.airframes_airport(origin), self.airframes_airport(destination))
                if cleaned != (origin, destination):
                    self._connection.execute('UPDATE flight_metadata SET origin = ?, destination = ? WHERE callsign = ?',
                                             (*cleaned, callsign))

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
            callsign = str(callsign).strip().upper()
            origin, destination = airport_code(saved.get('origin')), airport_code(saved.get('destination'))
            expiry = flight_cache_expiry(callsign, saved['carrier'], origin, destination,
                                         now=now, expires_at=saved['expires_at'])
            self._connection.execute(
                """INSERT OR REPLACE INTO flight_metadata
                   (callsign, carrier, origin, destination, aircraft_type,
                    expires_at, version, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    callsign, saved["carrier"], origin, destination, saved.get("aircraft_type"),
                    expiry, CACHE_VERSION, now,
                ),
            )
        for icao, iata in self._read_legacy(airport_path).items():
            icao = str(icao).strip().upper()
            iata = str(iata).strip().upper()
            if icao and iata:
                self._connection.execute(
                    "INSERT OR REPLACE INTO airport_metadata (icao, iata, updated_at) VALUES (?, ?, ?)",
                    (icao, iata, now),
                )
        self._connection.commit()

    def get_flight(self, callsign: str) -> FlightMetadata | None:
        now = time.time()
        row = self._connection.execute(
            """SELECT carrier, origin, destination, aircraft_type, flight_id, source,
                      marketed_ident, identity_basis, codeshares
               FROM flight_metadata WHERE callsign = ? AND version = ? AND expires_at > ?""",
            (callsign, CACHE_VERSION, now),
        ).fetchone()
        if row is None:
            return None
        return FlightMetadata(*row[:4], flight_id=row[4], source=row[5],
                              marketed_ident=row[6], identity_basis=row[7],
                              codeshares=tuple(json.loads(row[8])) if row[8] else ())

    def put_flight(self, callsign: str, metadata: FlightMetadata, expires_at: float,
                   *, only_if_missing: bool = False, only_if_better: bool = False) -> bool:
        now = time.time()
        normalize_airport = self.airframes_airport if metadata.source == 'airframes' else airport_code
        metadata = replace(metadata, origin=normalize_airport(metadata.origin),
                           destination=normalize_airport(metadata.destination))
        expires_at = flight_cache_expiry(callsign, metadata.marketing_icao, metadata.origin, metadata.destination,
                                         now=now, expires_at=expires_at, registration=metadata.registration)
        with self._connection:
            if only_if_missing or only_if_better:
                self._connection.execute('BEGIN IMMEDIATE')
                route = self._connection.execute('''SELECT origin, destination FROM flight_metadata
                    WHERE callsign = ? AND version = ? AND expires_at > ?''', (callsign, CACHE_VERSION, now)).fetchone()
                if route is not None and (only_if_missing or
                        route_quality(*route) >= route_quality(metadata.origin, metadata.destination)):
                    return False
            self._connection.execute("DELETE FROM peer_provenance WHERE kind='flights' AND key=?", (callsign,))
            self._connection.execute("DELETE FROM flight_metadata WHERE expires_at <= ?", (now,))
            self._connection.execute(
                """INSERT OR REPLACE INTO flight_metadata
                   (callsign, carrier, origin, destination, aircraft_type,
                    flight_id, source, expires_at, version, marketed_ident, identity_basis, codeshares,
                    updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (callsign, metadata.marketing_icao, metadata.origin, metadata.destination,
                 metadata.aircraft_type, metadata.flight_id, metadata.source, expires_at, CACHE_VERSION,
                 metadata.marketed_ident, metadata.identity_basis, json.dumps(metadata.codeshares), now),
            )
            return True

    def route_repair_generation(self, callsign: str, cached: FlightMetadata) -> RouteGeneration | None:
        """Identify the incomplete, unexpired row that a tap is about to repair."""
        row = self._connection.execute('''SELECT expires_at, updated_at FROM flight_metadata
            WHERE callsign = ? AND version = ? AND expires_at > ?
            AND origin IS ? AND destination IS ?
            AND (NULLIF(trim(origin), '') IS NULL OR NULLIF(trim(destination), '') IS NULL)''',
            (callsign, CACHE_VERSION, time.time(), cached.origin, cached.destination)).fetchone()
        return RouteGeneration(*row) if row else None

    def fill_missing_route(self, callsign: str, metadata: FlightMetadata, generation: RouteGeneration) -> None:
        """Repair endpoints only, without renewing or replacing cached metadata."""
        now = time.time()
        with self._connection:
            self._connection.execute('''UPDATE flight_metadata
                SET origin = COALESCE(NULLIF(trim(origin), ''), ?),
                    destination = COALESCE(NULLIF(trim(destination), ''), ?), updated_at = ?
                WHERE callsign = ? AND expires_at = ? AND updated_at = ?
                      AND expires_at > ? AND version = ?
                      AND ((NULLIF(trim(origin), '') IS NULL AND ? IS NOT NULL)
                           OR (NULLIF(trim(destination), '') IS NULL AND ? IS NOT NULL))''',
                (metadata.origin, metadata.destination, now, callsign, *generation, now, CACHE_VERSION,
                 metadata.origin, metadata.destination))

    def update_airports(self, callsign: str, metadata: FlightMetadata) -> None:
        # Normalizing airport labels must not extend a flight's original lifetime.
        with self._connection:
            self._connection.execute(
                "UPDATE flight_metadata SET origin = ?, destination = ? WHERE callsign = ?",
                (metadata.origin, metadata.destination, callsign),
            )

    def prepare_identity_backfill(self) -> None:
        """Persist explicit one-shot attempts, never scheduled by the app."""
        with self._connection:
            self._connection.execute('''CREATE TABLE IF NOT EXISTS identity_backfill_attempts (
                callsign TEXT NOT NULL, expires_at REAL NOT NULL, attempted_at REAL NOT NULL,
                outcome TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(callsign, expires_at))''')

    def claim_identity_backfill(self, callsign: str, expires_at: float, *, retry_rate_limited=False) -> bool:
        """Claim this cache generation atomically before making a paid request."""
        with self._connection:
            self._connection.execute('BEGIN IMMEDIATE')
            valid = self._connection.execute('''SELECT 1 FROM flight_metadata
                WHERE callsign = ? AND expires_at = ? AND expires_at > ? AND version = ?
                AND (marketed_ident IS NULL OR trim(marketed_ident) = '')''',
                (callsign, expires_at, time.time(), CACHE_VERSION)).fetchone()
            if not valid:
                return False
            if retry_rate_limited:
                self._connection.execute('''UPDATE identity_backfill_attempts
                    SET outcome = 'pending', attempted_at = ?
                    WHERE callsign = ? AND expires_at = ? AND outcome = 'rate_limited'
                    AND attempted_at <= ?''', (time.time(), callsign, expires_at, time.time() - 60))
                if self._connection.execute('SELECT changes()').fetchone()[0]:
                    return True
            return bool(self._connection.execute('''INSERT OR IGNORE INTO identity_backfill_attempts
                (callsign, expires_at, attempted_at) VALUES (?, ?, ?)''',
                (callsign, expires_at, time.time())).rowcount)

    def finish_identity_backfill(
        self, callsign: str, expires_at: float, outcome: str, metadata: FlightMetadata | None = None,
    ) -> bool:
        """Change only identity fields, leaving expiry and all other data intact."""
        with self._connection:
            self._connection.execute('BEGIN IMMEDIATE')
            updated = False
            if metadata and metadata.marketed_ident:
                previous = self.get_flight(callsign)
                aliases = tuple(dict.fromkeys((*(previous.codeshares if previous else ()),
                                               *metadata.codeshares)))
                updated = bool(self._connection.execute('''UPDATE flight_metadata
                    SET carrier = ?, marketed_ident = ?, identity_basis = 'fr24_backfill', codeshares = ?, updated_at = ?
                    WHERE callsign = ? AND expires_at = ? AND expires_at > ? AND version = ?
                    AND (marketed_ident IS NULL OR trim(marketed_ident) = '')''',
                    (metadata.marketing_icao, metadata.marketed_ident, json.dumps(aliases), time.time(),
                     callsign, expires_at, time.time(), CACHE_VERSION)).rowcount)
                outcome = 'updated' if updated else 'changed'
            self._connection.execute('''UPDATE identity_backfill_attempts SET outcome = ?
                WHERE callsign = ? AND expires_at = ?''', (outcome, callsign, expires_at))
            return updated

    def release_identity_backfill(self, callsign: str, expires_at: float) -> None:
        """A denied request consumed no lookup, so a later manual run may try it."""
        with self._connection:
            self._connection.execute('''DELETE FROM identity_backfill_attempts
                WHERE callsign = ? AND expires_at = ? AND outcome = 'pending' ''',
                (callsign, expires_at))

    def airframes_airport(self, value) -> str | None:
        def cached(code):
            return self._connection.execute('SELECT 1 FROM airport_metadata WHERE icao = ? OR iata = ? LIMIT 1',
                                            (code, code)).fetchone()

        return known_airport_code(value, cached)

    def get_airport(self, icao: str) -> str | None:
        metadata = self.get_airport_metadata(icao)
        return metadata[0] if metadata else None

    def get_airport_metadata(self, icao: str) -> tuple[str, str | None] | None:
        row = self._connection.execute(
            "SELECT iata, name FROM airport_metadata WHERE icao = ?", (icao,),
        ).fetchone()
        return (str(row[0]), str(row[1]) if row[1] else None) if row else None

    def put_airport(self, icao: str, iata: str, name: str | None = None) -> None:
        self._connection.execute("DELETE FROM peer_provenance WHERE kind='airports' AND key=?", (icao,))
        self._connection.execute(
            """INSERT INTO airport_metadata (icao, iata, name, updated_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(icao) DO UPDATE SET
                   iata = excluded.iata,
                   name = COALESCE(excluded.name, airport_metadata.name),
                   updated_at = excluded.updated_at""",
            (icao, iata, name, time.time()),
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
        self._connection.execute("DELETE FROM peer_provenance WHERE kind='aircraft' AND key=?", (icao,))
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

    def claim_credit_check(self, key, now, interval, session=""):
        with self._connection:
            self._connection.execute('BEGIN IMMEDIATE')
            self._connection.execute('INSERT OR IGNORE INTO fr24_credit_usage (token_hash) VALUES (?)', (key,))
            cursor = self._connection.execute("""UPDATE fr24_credit_usage
                SET attempted_at = ?, check_session = ?, error = 'FR24 usage check pending'
                WHERE token_hash = ? AND (attempted_at IS NULL OR attempted_at <= ?
                    OR (check_session != ? AND attempted_at <= ?))""",
                (now, session, key, now - interval, session, now - 60))
        return bool(cursor.rowcount)

    def finish_credit_check(self, key, attempted_at, *, credits=None, error=None):
        with self._connection:
            if error:
                self._connection.execute('UPDATE fr24_credit_usage SET error = ? WHERE token_hash = ? AND attempted_at = ?',
                                         (error, key, attempted_at))
            else:
                self._connection.execute("""UPDATE fr24_credit_usage SET checked_at = ?, credits = ?, error = NULL
                    WHERE token_hash = ? AND attempted_at = ?""", (attempted_at, credits, key, attempted_at))

    def credit_check(self, key):
        return self._connection.execute('SELECT attempted_at, checked_at, credits, error, check_session FROM fr24_credit_usage WHERE token_hash = ?',
                                        (key,)).fetchone()

    def reserve_request(self, provider: str, endpoint: str, hourly_limit: int,
                        daily_limit: int, now: float | None = None, *, result_limit: int = 1) -> int:
        """Reserve available result capacity; return the allowed response limit.

        Reservations include concurrent in-flight work. Completion replaces the
        reservation with the actual result count, releasing unused capacity.
        """
        hour = int((time.time() if now is None else now) // 3600)
        day_start = hour // 24 * 24
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute("DELETE FROM api_usage WHERE hour < ?", (hour - 24 * 90,))
            hourly = self._connection.execute(
                "SELECT COALESCE(SUM(results + reserved), 0) FROM api_usage WHERE hour = ?", (hour,),
            ).fetchone()[0]
            daily = self._connection.execute(
                "SELECT COALESCE(SUM(results + reserved), 0) FROM api_usage WHERE hour >= ? AND hour < ?",
                (day_start, day_start + 24),
            ).fetchone()[0]
            allowed = max(0, min(result_limit, hourly_limit - hourly if hourly_limit else result_limit,
                                daily_limit - daily if daily_limit else result_limit))
            self._connection.execute(
                """INSERT INTO api_usage (hour, provider, endpoint, requests, denied, reserved)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(hour, provider, endpoint) DO UPDATE SET
                   requests = requests + excluded.requests, denied = denied + excluded.denied,
                   reserved = reserved + excluded.reserved""",
                (hour, provider, endpoint, int(bool(allowed)), int(not allowed), allowed),
            )
        return allowed

    def cancel_request(self, provider, endpoint, hour, reserved):
        """A financial denial happened before HTTP; undo the result reservation."""
        with self._connection:
            self._connection.execute('''UPDATE api_usage SET requests=MAX(0, requests-1),
                reserved=MAX(0, reserved-?), denied=denied+1
                WHERE hour=? AND provider=? AND endpoint=?''', (reserved, hour, provider, endpoint))

    def record_response(self, provider: str, endpoint: str, success: bool, hour: int,
                        results: int = 0, reserved: int = 1) -> None:
        with self._connection:
            self._connection.execute(
                """UPDATE api_usage SET successes = successes + ?, errors = errors + ?,
                   results = results + ?, reserved = MAX(0, reserved - ?)
                   WHERE hour = ? AND provider = ? AND endpoint = ?""",
                (int(success), int(not success), results, reserved, hour, provider, endpoint),
            )

    def usage(self) -> list[dict]:
        day_start = int(time.time() // 86400) * 24
        return [dict(zip(('provider', 'endpoint', 'requests', 'results', 'reserved', 'successes', 'errors', 'denied'), row))
                for row in self._connection.execute(
                    """SELECT provider, endpoint, SUM(requests), SUM(results), SUM(reserved),
                       SUM(successes), SUM(errors), SUM(denied)
                       FROM api_usage WHERE hour >= ? AND hour < ? GROUP BY provider, endpoint""",
                    (day_start, day_start + 24))]

    def close(self) -> None:
        self._connection.close()
