"""SQLite persistence and atomic, restart-safe API result budgets."""
from __future__ import annotations
from dataclasses import replace
import json
import re
import sqlite3
import time
from typing import NamedTuple
from .airports import airport_code, known_airport_code, route_quality
from .identity import ON_DEMAND_OPERATORS, REGIONAL_ICAOS, is_military_flight, is_registration_callsign
from .models import FlightMetadata
from .presentation import airline_ident, normalize_flight

CACHE_VERSION = 5
DEFAULT_FLIGHT_CACHE_SECONDS = 30 * 24 * 60 * 60
DEFAULT_CACHE_DATABASE = "feederboard-cache.sqlite3"
SHORT_FLIGHT_CACHE_SECONDS = 5 * 60 * 60
ON_DEMAND_FLIGHT_CACHE_SECONDS = 24 * 60 * 60
FR24_OPERATOR_LIFETIME_SECONDS = 29 * 24 * 60 * 60
FLIGHT_SOURCE_QUALITY = {'airframes': 1, 'flightradar24': 2, 'flightaware': 3}


class RouteGeneration(NamedTuple):
    expires_at: float
    updated_at: float


class OperatorRecord(NamedTuple):
    name: str | None
    short_name: str | None
    retry_at: float


def flight_carrier_missing(callsign: str, metadata: FlightMetadata | None) -> bool:
    """Check whether an airline callsign has a usable passenger-facing carrier."""
    if (metadata is None or not re.fullmatch(r'[A-Z]{3}[0-9][A-Z0-9]{0,5}', callsign)
            or is_registration_callsign(callsign, metadata.registration)
            or is_military_flight(callsign, metadata.marketing_icao)):
        return False
    operating = callsign[:3]
    carrier = metadata.marketing_icao
    ident = airline_ident(metadata.marketed_ident)
    marketed = normalize_flight(ident)[:3] if ident else ''
    valid = {code for code in (carrier, marketed) if re.fullmatch(r'[A-Z]{3}', code)}
    if operating in REGIONAL_ICAOS:
        valid.discard(operating)
    return not valid


def _merge_flight(callsign: str, cached: FlightMetadata, incoming: FlightMetadata) -> FlightMetadata:
    old_rank = FLIGHT_SOURCE_QUALITY.get(cached.source, 0)
    new_rank = FLIGHT_SOURCE_QUALITY.get(incoming.source, 0)
    higher = new_rank > old_rank

    old_route = cached.origin, cached.destination
    new_route = incoming.origin, incoming.destination
    old_quality, new_quality = route_quality(*old_route), route_quality(*new_route)
    conflict = any(old and new and old != new for old, new in zip(old_route, new_route))
    route = old_route
    if (higher and new_quality >= 2) or (new_rank == old_rank and new_quality > old_quality):
        route = new_route if conflict or old_quality == 1 else tuple(new or old for old, new in zip(old_route, new_route))
    elif not conflict:
        filled = tuple(old or new for old, new in zip(old_route, new_route))
        if route_quality(*filled) > old_quality:
            route = filled

    # A regional operator code is useful provisionally. A confirmed carrier
    # and its associated flight number and codeshares stay together.
    identity_improves = bool(incoming.marketing_icao and not flight_carrier_missing(callsign, incoming) and (
        higher or not cached.marketing_icao or flight_carrier_missing(callsign, cached)
        or (new_rank == old_rank and incoming.marketed_ident and not cached.marketed_ident)
    ))
    identity = incoming if identity_improves else cached
    if identity_improves and incoming.marketing_icao == cached.marketing_icao and not incoming.marketed_ident:
        identity = replace(incoming, marketed_ident=cached.marketed_ident,
                           identity_basis=cached.identity_basis if cached.marketed_ident else incoming.identity_basis,
                           codeshares=incoming.codeshares or cached.codeshares)

    promote = higher and (identity_improves or bool(incoming.aircraft_type)
                          or any(value and value == chosen for value, chosen in zip(new_route, route)))
    flight_id = cached.flight_id
    if promote or (new_rank == old_rank and route != old_route and incoming.flight_id):
        flight_id = incoming.flight_id
    return replace(cached, origin=route[0], destination=route[1],
                   marketing_icao=identity.marketing_icao, marketed_ident=identity.marketed_ident,
                   identity_basis=identity.identity_basis, codeshares=identity.codeshares,
                   aircraft_type=(incoming.aircraft_type if higher else None) or cached.aircraft_type or incoming.aircraft_type,
                   source=incoming.source if promote else cached.source, flight_id=flight_id)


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


class CacheDatabase:
    """SQLite storage for flight, airport, and aircraft metadata."""

    def __init__(self, path: str = DEFAULT_CACHE_DATABASE) -> None:
        self._connection = sqlite3.connect(path)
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
                    marketed_ident TEXT,
                    identity_basis TEXT,
                    codeshares TEXT,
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
                CREATE TABLE IF NOT EXISTS operator_metadata (
                    icao TEXT PRIMARY KEY,
                    name TEXT,
                    short_name TEXT,
                    source TEXT,
                    updated_at REAL,
                    retry_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS peer_identity (
                    id INTEGER PRIMARY KEY CHECK(id=1), node TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS peer_provenance (
                    kind TEXT NOT NULL, key TEXT NOT NULL, origin_node TEXT NOT NULL,
                    received_at REAL NOT NULL, PRIMARY KEY(kind,key));
                CREATE INDEX IF NOT EXISTS idx_flight_metadata_expires_at
                    ON flight_metadata (expires_at);
                CREATE TABLE IF NOT EXISTS api_usage (
                    hour INTEGER NOT NULL, provider TEXT NOT NULL, endpoint TEXT NOT NULL,
                    requests INTEGER NOT NULL DEFAULT 0, successes INTEGER NOT NULL DEFAULT 0,
                    errors INTEGER NOT NULL DEFAULT 0, denied INTEGER NOT NULL DEFAULT 0,
                    results INTEGER NOT NULL DEFAULT 0, reserved INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(hour, provider, endpoint));
                CREATE TABLE IF NOT EXISTS fr24_credit_usage (
                    token_hash TEXT PRIMARY KEY, attempted_at REAL, checked_at REAL,
                    credits REAL, error TEXT, check_session TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS flightaware_spend_usage (
                    token_hash TEXT PRIMARY KEY, attempted_at REAL, checked_at REAL,
                    day_start INTEGER, month_start INTEGER, day_cost INTEGER, month_cost INTEGER,
                    error TEXT);
                CREATE TABLE IF NOT EXISTS flightaware_spend_reservations (
                    id INTEGER PRIMARY KEY, attempted_at REAL NOT NULL, cost INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_flightaware_spend_time
                    ON flightaware_spend_reservations(attempted_at);
            """)
            self._connection.execute("DELETE FROM api_usage WHERE hour < ?", (int(time.time() // 3600) - 24 * 90,))
            self._connection.execute(
                "DELETE FROM flight_metadata WHERE version != ? OR expires_at <= ?",
                (CACHE_VERSION, time.time()),
            )
            self._connection.commit()
            self.prune_operator_names(time.time())
        except Exception:
            self._connection.close()
            raise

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
        registration = metadata.registration
        metadata = replace(metadata, origin=normalize_airport(metadata.origin),
                           destination=normalize_airport(metadata.destination))
        if only_if_better:
            cached = self.get_flight(callsign)
            if cached is not None and _merge_flight(callsign, cached, metadata) == cached:
                return False
        with self._connection:
            if only_if_missing or only_if_better:
                self._connection.execute('BEGIN IMMEDIATE')
                cached = self.get_flight(callsign)
                if cached is not None:
                    if only_if_missing:
                        return False
                    metadata = _merge_flight(callsign, cached, metadata)
                    if metadata == cached:
                        return False
            expires_at = flight_cache_expiry(callsign, metadata.marketing_icao, metadata.origin, metadata.destination,
                                             now=now, expires_at=expires_at, registration=registration)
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

    def update_airports(self, callsign: str, metadata: FlightMetadata, *, previous: FlightMetadata | None = None) -> None:
        # Normalizing airport labels must not extend a flight's original lifetime.
        previous = previous if previous is not None else self.get_flight(callsign)
        if previous is None:
            return
        with self._connection:
            self._connection.execute(
                '''UPDATE flight_metadata SET origin=?, destination=?
                   WHERE callsign=? AND origin IS ? AND destination IS ? AND version=? AND expires_at>?''',
                (metadata.origin, metadata.destination, callsign, previous.origin, previous.destination,
                 CACHE_VERSION, time.time()),
            )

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
                   (icao, aircraft_type, registration, updated_at, verified)
               VALUES (?, ?, ?, ?, 1)
               ON CONFLICT(icao) DO UPDATE SET
                   aircraft_type = COALESCE(excluded.aircraft_type, CASE WHEN aircraft_metadata.verified = 1 THEN aircraft_metadata.aircraft_type END),
                   registration = COALESCE(excluded.registration, CASE WHEN aircraft_metadata.verified = 1 THEN aircraft_metadata.registration END),
                   updated_at = excluded.updated_at, verified = 1""",
            (icao, aircraft_type, registration, time.time()),
        )
        self._connection.commit()

    def get_operator(self, icao: str) -> OperatorRecord | None:
        row = self._connection.execute(
            'SELECT name, short_name, retry_at, source, updated_at FROM operator_metadata WHERE icao=?', (icao,),
        ).fetchone()
        if row is None:
            return None
        name, short_name, retry_at, source, updated_at = row
        if source == 'flightradar24' and updated_at <= time.time() - FR24_OPERATOR_LIFETIME_SECONDS:
            return OperatorRecord(None, None, retry_at)
        return OperatorRecord(name, short_name, retry_at)

    def prune_operator_names(self, now: float) -> None:
        """Remove expired FR24 data without disturbing a lookup's lease or retry time."""
        with self._connection:
            self._connection.execute('''UPDATE operator_metadata
                SET name=NULL, short_name=NULL, source=NULL, updated_at=NULL
                WHERE source='flightradar24' AND updated_at <= ?''', (now - FR24_OPERATOR_LIFETIME_SECONDS,))

    def claim_operator_lookup(self, icao: str, now: float, lease_until: float) -> bool:
        """Prevent another process using this cache from requesting the same code."""
        with self._connection:
            cursor = self._connection.execute('''INSERT INTO operator_metadata (icao, retry_at) VALUES (?, ?)
                ON CONFLICT(icao) DO UPDATE SET retry_at=excluded.retry_at
                WHERE operator_metadata.retry_at <= ?''', (icao, lease_until, now))
            return bool(cursor.rowcount)

    def finish_operator_lookup(self, icao: str, lease_until: float, retry_at: float, *,
                               name: str | None = None, short_name: str | None = None,
                               source: str | None = None, checked_at: float | None = None) -> None:
        with self._connection:
            if checked_at is None:
                # A temporary failure leaves a previously learned name usable.
                self._connection.execute('UPDATE operator_metadata SET retry_at=? WHERE icao=? AND retry_at=?',
                                         (retry_at, icao, lease_until))
            else:
                self._connection.execute('''UPDATE operator_metadata
                    SET name=?, short_name=?, source=?, updated_at=?, retry_at=?
                    WHERE icao=? AND retry_at=?''',
                    (name, short_name, source, checked_at, retry_at, icao, lease_until))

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
                        daily_limit: int, now: float | None = None, *,
                        result_limit: int = 1, daily_request_limit: int = 0) -> int:
        """Reserve available result capacity; return the allowed response limit.

        Reservations include concurrent in-flight work. Completion replaces the
        reservation with the actual result count, releasing unused capacity.
        An endpoint request limit is shared across providers on that endpoint.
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
            if allowed and daily_request_limit:
                requests = self._connection.execute(
                    '''SELECT COALESCE(SUM(requests), 0) FROM api_usage
                       WHERE endpoint=? AND hour>=? AND hour<?''',
                    (endpoint, day_start, day_start + 24),
                ).fetchone()[0]
                if requests >= daily_request_limit:
                    allowed = 0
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
