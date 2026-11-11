"""Read live Flighty SQLite data without changing the source database."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
import time


def _flighty_select(flight_table, membership_table, *, random_flights=False, include_tracked=True):
    """Build the projection for the inspected GRDB schema, not legacy Core Data."""
    tracked_clause = "OR (uf.isMyFlight = 0 AND uf.importSource = 'MANUAL')" if include_tracked else ''
    return f'''
SELECT
    COALESCE(NULLIF(TRIM(a.iata), ''), NULLIF(TRIM(a.icao), '')) || f.number AS flight_number,
    COALESCE(f.departureScheduleGateOriginal, f.lastKnownDepartureDate) AS departure_utc,
    CASE WHEN uf.userId = u.remoteId AND uf.isMyFlight = 1 THEN 'self' ELSE 'friend' END AS traveler_kind,
    f.isCancelled AS cancelled
FROM {membership_table} uf
JOIN Account account ON account.id = uf.accountId
JOIN User u ON u.accountId = uf.accountId
JOIN {flight_table} f ON f.id = uf.flightId AND f.accountId = uf.accountId
LEFT JOIN Airline a ON a.id = f.airlineId AND a.accountId = uf.accountId
WHERE account.rawKind = 'main' AND account.rawStatus = 'enabled'
  AND uf.deleted IS NULL AND uf.isArchived = 0
  {'AND uf.isRandom = 0' if random_flights else ''}
  AND f.deleted IS NULL
  AND (
    (uf.userId = u.remoteId AND (
      uf.isMyFlight = 1
      {tracked_clause}
    ))
    OR (uf.isMyFlight = 1 AND EXISTS (
      SELECT 1 FROM ConnectedFriendRelationship r
      WHERE r.accountId = uf.accountId AND r.deleted IS NULL
        AND r.senderUserId = uf.userId AND r.receiverUserId = u.remoteId
        AND r.senderHidingFlights = 0
    ))
  )
'''


FLIGHTY_QUERY = _flighty_select('Flight', 'UserFlight', random_flights=True) + '\nUNION ALL\n' + _flighty_select('ManualFlight', 'UserManualFlight')
PASSENGER_FLIGHTY_QUERY = _flighty_select('Flight', 'UserFlight', random_flights=True, include_tracked=False) + '\nUNION ALL\n' + _flighty_select('ManualFlight', 'UserManualFlight', include_tracked=False)


@dataclass(frozen=True)
class Flight:
    number: str
    departure: datetime
    traveler_kind: str


def connect_readonly(path):
    path = Path(path).expanduser().resolve(strict=True)
    connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    connection.execute('PRAGMA query_only = ON')
    connection.row_factory = sqlite3.Row
    deadline = time.monotonic() + 10
    connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    return connection


def inspect_source(root):
    """Return table/view columns only; never print traveler or flight data."""
    root = Path(root).expanduser()
    candidates = [root] if root.is_file() else sorted(root.rglob('*'))
    result = []
    for path in candidates:
        if not path.is_file() or path.name.endswith(('-wal', '-shm')):
            continue
        with path.open('rb') as stream:
            if stream.read(16) != b'SQLite format 3\x00':
                continue
        with closing(connect_readonly(path)) as connection:
            tables = {}
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"):
                # Names are SQLite data; quote identifiers before interpolating.
                quoted = '"' + row['name'].replace('"', '""') + '"'
                tables[row['name']] = [column['name'] for column in connection.execute(f'PRAGMA table_info({quoted})')]
            result.append({'database': str(path), 'tables': tables})
    if not result:
        raise ValueError('No readable SQLite databases found; check Flighty data access and source_root')
    return result


def parse_departure(value, timestamp_format):
    if timestamp_format == 'iso8601':
        if not isinstance(value, str) or 'T' not in value and ' ' not in value:
            raise ValueError('departure_utc must include a time and UTC offset')
        departure = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if departure.tzinfo is None:
            raise ValueError('departure_utc must include a UTC offset')
        return departure.astimezone(timezone.utc)
    if type(value) not in (int, float):
        raise ValueError('Numeric departure_utc required for unix/apple timestamps')
    epoch = datetime(2001 if timestamp_format == 'apple' else 1970, 1, 1, tzinfo=timezone.utc)
    return epoch + timedelta(seconds=value)


def extract_flights(database, query, timestamp_format='iso8601', days=7, now=None):
    """Read the explicitly classified source query and apply the departure window.

    Its columns are flight_number, departure_utc, traveler_kind (self/friend),
    and cancelled (0/1). Inclusion of tracked non-personal flights is query policy.
    """
    if not query.strip():
        raise ValueError('source_query is not configured; inspect the live schema before mapping passenger flights')
    if timestamp_format not in {'iso8601', 'unix', 'apple'}:
        raise ValueError('Unsupported timestamp_format')
    now = now or datetime.now(timezone.utc)
    end = now + timedelta(days=days)
    flights = {}
    with closing(connect_readonly(database)) as connection:
        rows = connection.execute(query)
        required = {'flight_number', 'departure_utc', 'traveler_kind', 'cancelled'}
        if not required <= {column[0] for column in rows.description or ()}:
            raise ValueError('source_query must return flight_number, departure_utc, traveler_kind, cancelled')
        for index, row in enumerate(rows):
            if index >= 100000:
                raise ValueError('Source query exceeds 100,000 rows; narrow the passenger query')
            kind = row['traveler_kind']
            if kind not in {'self', 'friend'}:
                continue
            if row['cancelled'] not in (0, 1):
                raise ValueError('cancelled must be explicitly mapped to 0 or 1')
            if row['cancelled']:
                continue
            departure = parse_departure(row['departure_utc'], timestamp_format)
            if not now <= departure < end:
                continue
            if not isinstance(row['flight_number'], str):
                raise ValueError('flight_number must be text')
            number = row['flight_number'].upper().replace(' ', '')
            if len(number) > 8 or not re.fullmatch(r'[A-Z0-9]{2,3}[0-9]{1,5}[A-Z]?', number):
                raise ValueError('Source returned an invalid commercial flight number')
            flights[(number, departure, kind)] = Flight(number, departure, kind)
    if len({flight.number for flight in flights.values()}) > 256:
        raise ValueError('More than 256 distinct priorities; board limit would be exceeded')
    return sorted(flights.values(), key=lambda flight: (flight.departure, flight.number, flight.traveler_kind))
