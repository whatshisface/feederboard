"""Strict cache-only peer DTOs and conservative, transactional imports.

No database files, SQL, configuration, accounting, or executable objects cross
this boundary. All response records are validated before any write occurs.
"""
from __future__ import annotations

from dataclasses import asdict
import math
import json
import re
import sqlite3
import time
import uuid

from .cache import CACHE_VERSION, flight_cache_expiry
from .models import FlightMetadata
from .peer_protocol import MAX_BODY, encode

CALLSIGN = r'[A-Z0-9]{2,8}'
HEX = r'[0-9A-F]{6}'
AIRPORT = r'[A-Z0-9]{3,4}'
NODE = r'[0-9a-f]{32}'
KINDS = ('flights', 'aircraft', 'airports')
PAGE_SIZE = 16
PATTERNS = dict(flights=CALLSIGN, aircraft=HEX, airports=AIRPORT)


def text(value, pattern, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError('invalid peer identifier')
    return value


def timestamp(value):
    if type(value) not in (int, float) or not 0 <= value <= time.time() + 300 or not math.isfinite(value):
        raise ValueError('invalid peer timestamp')
    return value


def shape(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError('invalid peer record fields')


def query(callsign='', icao='', airports=()):
    value = dict(flights=[callsign] if callsign else [], aircraft=[icao] if icao else [], airports=list(airports))
    validate_query(value)
    return value


def validate_query(value, *, bulk=False):
    shape(value, KINDS)
    for kind, pattern, limit in (('flights', CALLSIGN, 1), ('aircraft', HEX, 1), ('airports', AIRPORT, 4)):
        rows = value[kind]
        if not isinstance(rows, list) or len(rows) > (PAGE_SIZE if bulk else limit) or len(set(map(str, rows))) != len(rows):
            raise ValueError('invalid peer query')
        for key in rows:
            text(key, pattern)
    if not any(value.values()):
        raise ValueError('empty peer query')
    return value


def initialize(database):
    """Each SQLite cache has a stable, non-secret node ID and import provenance."""
    with database._connection as db:
        db.execute('INSERT OR IGNORE INTO peer_identity(id,node) VALUES (1,?)', (uuid.uuid4().hex,))
        return db.execute('SELECT node FROM peer_identity WHERE id=1').fetchone()[0]


def export_records(db: sqlite3.Connection, wanted, node, *, bulk=False):
    """Called with a read-only connection. Never opens a provider or refreshes TTLs."""
    validate_query(wanted, bulk=bulk)
    now = time.time()
    result = {kind: [] for kind in KINDS}
    def origin(kind, key):
        row = db.execute('SELECT origin_node FROM peer_provenance WHERE kind=? AND key=?', (kind, key)).fetchone()
        return row[0] if row else node
    for key in wanted['flights']:
        row = db.execute('''SELECT carrier,origin,destination,aircraft_type,flight_id,source,
            marketed_ident,identity_basis,codeshares,expires_at FROM flight_metadata
            WHERE callsign=? AND version=? AND expires_at>?''', (key, CACHE_VERSION, now)).fetchone()
        if row:
            metadata = FlightMetadata(*row[:4], flight_id=row[4], source=row[5], marketed_ident=row[6],
                                      identity_basis=row[7], codeshares=tuple(json.loads(row[8] or '[]')))
            wire_metadata = asdict(metadata)
            wire_metadata['codeshares'] = list(metadata.codeshares)
            result['flights'].append(dict(key=key, metadata=wire_metadata, expires_at=row[9], origin_node=origin('flights', key)))
    for key in wanted['aircraft']:
        row = db.execute('''SELECT aircraft_type,registration,updated_at FROM aircraft_metadata
                            WHERE icao=? AND verified=1''', (key,)).fetchone()
        if row:
            result['aircraft'].append(dict(key=key, aircraft_type=row[0], registration=row[1],
                                            updated_at=row[2], origin_node=origin('aircraft', key)))
    for key in wanted['airports']:
        row = db.execute('SELECT icao,iata,name FROM airport_metadata WHERE icao=? OR iata=? ORDER BY icao=? DESC,icao LIMIT 1', (key, key, key)).fetchone()
        if row:
            result['airports'].append(dict(key=key, icao=row[0], iata=row[1], name=row[2], origin_node=origin('airports', row[0])))
    for kind in KINDS:
        valid = []
        for record in result[kind]:
            batch = {name: [record] if name == kind else [] for name in KINDS}
            try:
                validate_records(batch, wanted)
                valid.append(record)
            except ValueError:
                pass
        result[kind] = valid
    return result


def validate_records(value, wanted):
    shape(value, KINDS)
    for kind in KINDS:
        if not isinstance(value[kind], list) or len(value[kind]) > len(wanted[kind]):
            raise ValueError('invalid peer result count')
        seen = set()
        for record in value[kind]:
            if not isinstance(record, dict):
                raise ValueError('invalid peer record')
            key = record.get('key')
            if not isinstance(key, str) or key not in wanted[kind] or key in seen:
                raise ValueError('unsolicited or duplicate peer record')
            seen.add(key)
            text(record.get('origin_node'), NODE)
            if kind == 'flights':
                shape(record, ('key', 'metadata', 'expires_at', 'origin_node'))
                expiry = record['expires_at']
                if type(expiry) not in (int, float) or not time.time() < expiry <= 1_000_000_000_000 or not math.isfinite(expiry):
                    raise ValueError('expired peer flight')
                metadata = record['metadata']
                shape(metadata, FlightMetadata.__dataclass_fields__)
                text(metadata['marketing_icao'], r'[A-Z]{3}')
                for field in ('origin', 'destination'):
                    text(metadata[field], AIRPORT, optional=True)
                text(metadata['aircraft_type'], r'[A-Z0-9]{2,8}', optional=True)
                text(metadata['flight_id'], r'[A-Za-z0-9_.:-]{1,128}', optional=True)
                text(metadata['source'], r'[A-Za-z0-9_-]{1,32}', optional=True)
                text(metadata['identity_basis'], r'[a-z_]{1,40}', optional=True)
                text(metadata['marketed_ident'], CALLSIGN, optional=True)
                if metadata['registration'] is not None or metadata['hex_id'] is not None:
                    raise ValueError('flight record cannot assert permanent aircraft identity')
                if not isinstance(metadata['codeshares'], list) or len(metadata['codeshares']) > 32:
                    raise ValueError('invalid peer codeshares')
                for alias in metadata['codeshares']:
                    text(alias, CALLSIGN)
            elif kind == 'aircraft':
                shape(record, ('key', 'aircraft_type', 'registration', 'updated_at', 'origin_node'))
                text(record['aircraft_type'], r'[A-Z0-9]{2,8}', optional=True)
                text(record['registration'], r'[A-Z0-9-]{2,16}', optional=True)
                timestamp(record['updated_at'])
                if not (record['aircraft_type'] or record['registration']):
                    raise ValueError('empty aircraft record')
            else:
                shape(record, ('key', 'icao', 'iata', 'name', 'origin_node'))
                text(record['icao'], AIRPORT)
                if (key not in (record['icao'], record['iata'])
                        or (len(key) == 4 and key != record['icao'])):
                    raise ValueError('airport query identity mismatch')
                text(record['iata'], AIRPORT)
                name = record['name']
                if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 200
                                         or any(ord(char) < 32 or ord(char) == 127 for char in name)):
                    raise ValueError('invalid airport name')
    return value


def import_records(database, value, wanted, *, max_flight_seconds, bulk=False):
    """Fill gaps only. Preserve flight expiry and aircraft observation timestamp."""
    validate_query(wanted, bulk=bulk)
    validate_records(value, wanted)  # Validate the whole batch before starting writes.
    changed = 0
    now = time.time()
    with database._connection as db:
        db.execute('BEGIN IMMEDIATE')
        # Install airport mappings first so same-batch Airframes routes can use them.
        for kind in ('airports', 'flights', 'aircraft'):
            for record in value[kind]:
                key = record['key']
                updated = False
                if kind == 'flights':
                    meta = record['metadata']
                    origin, destination = meta['origin'], meta['destination']
                    if meta['source'] == 'airframes':
                        origin = database.airframes_airport(origin)
                        destination = database.airframes_airport(destination)
                    current = db.execute('''SELECT origin,destination,expires_at FROM flight_metadata
                                            WHERE callsign=? AND version=? AND expires_at>?''', (key, CACHE_VERSION, now)).fetchone()
                    if current is None:
                        # Never extend the supplier's expiry or exceed local cache policy.
                        expiry = flight_cache_expiry(key, meta['marketing_icao'], origin, destination,
                                                     now=now, expires_at=min(record['expires_at'], now + max_flight_seconds))
                        db.execute('''INSERT OR REPLACE INTO flight_metadata
                            (callsign,carrier,origin,destination,aircraft_type,flight_id,source,
                             marketed_ident,identity_basis,codeshares,expires_at,version,updated_at)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                            (key, meta['marketing_icao'], origin, destination, meta['aircraft_type'],
                             meta['flight_id'], meta['source'], meta['marketed_ident'], meta['identity_basis'],
                             json.dumps(meta['codeshares']), expiry, CACHE_VERSION, now))
                        updated = True
                    elif (not any(old and new and old != new for old, new in
                                  zip(current[:2], (origin, destination)))
                          and any(not old and new for old, new in zip(current[:2], (origin, destination)))):
                        # Preserve local commercial identity and all known endpoints.
                        db.execute('''UPDATE flight_metadata SET origin=COALESCE(NULLIF(origin,''),?),
                                      destination=COALESCE(NULLIF(destination,''),?), expires_at=MIN(expires_at,?),
                                      updated_at=?
                                      WHERE callsign=?''',
                                   (origin, destination, record['expires_at'], now, key))
                        updated = True
                elif kind == 'aircraft':
                    current = db.execute('SELECT aircraft_type,registration,verified FROM aircraft_metadata WHERE icao=?', (key,)).fetchone()
                    if current is None or not current[2]:
                        db.execute('''INSERT OR REPLACE INTO aircraft_metadata
                                   (icao,aircraft_type,registration,updated_at,verified) VALUES (?,?,?,?,1)''',
                                   (key, record['aircraft_type'], record['registration'], record['updated_at']))
                        updated = True
                    elif (not any(old and new and old != new for old, new in zip(current[:2], (record['aircraft_type'], record['registration'])))
                          and any(not old and new for old, new in zip(current[:2], (record['aircraft_type'], record['registration'])))):
                        db.execute('''UPDATE aircraft_metadata SET aircraft_type=COALESCE(aircraft_type,?),
                                   registration=COALESCE(registration,?), updated_at=MIN(updated_at,?) WHERE icao=?''',
                                   (record['aircraft_type'], record['registration'], record['updated_at'], key))
                        updated = True
                else:
                    key = record['icao']
                    current = db.execute('SELECT iata,name FROM airport_metadata WHERE icao=?', (key,)).fetchone()
                    if current is None:
                        db.execute('INSERT INTO airport_metadata(icao,iata,name,updated_at) VALUES (?,?,?,?)',
                                   (key, record['iata'], record['name'], now))
                        updated = True
                    elif current[0] == record['iata'] and not current[1] and record['name']:
                        db.execute('UPDATE airport_metadata SET name=?,updated_at=? WHERE icao=?', (record['name'], now, key))
                        updated = True
                if updated:
                    db.execute('''INSERT OR REPLACE INTO peer_provenance(kind,key,origin_node,received_at)
                                  VALUES (?,?,?,?)''', (kind, key, record['origin_node'], now))
                    changed += 1
    return changed


def validate_scan(value):
    shape(value, ('kind', 'after', 'limit'))
    kind, after, limit = value['kind'], value['after'], value['limit']
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError('invalid scan kind')
    if after != '':
        text(after, PATTERNS[kind])
    if type(limit) is not int or not 1 <= limit <= PAGE_SIZE:
        raise ValueError('invalid scan page size')
    return value


def export_page(db, scan, node):
    """Bounded keyset pagination; each read-only transaction is one page snapshot."""
    validate_scan(scan)
    kind, after, limit = scan['kind'], scan['after'], scan['limit']
    # Every SQL fragment below is a literal selected from this internal mapping.
    table, column, condition = {
        'flights': ('flight_metadata', 'callsign',
                    "length(callsign) BETWEEN 2 AND 8 AND callsign NOT GLOB '*[^A-Z0-9]*' AND version=? AND expires_at>?"),
        'aircraft': ('aircraft_metadata', 'icao',
                     "length(icao)=6 AND icao NOT GLOB '*[^0-9A-F]*' AND verified=1"),
        'airports': ('airport_metadata', 'icao',
                     "length(icao) BETWEEN 3 AND 4 AND icao NOT GLOB '*[^A-Z0-9]*'"),
    }[kind]
    parameters = [after]
    if kind == 'flights':
        parameters.extend((CACHE_VERSION, time.time()))
    parameters.append(limit + 1)
    rows = db.execute(f'SELECT {column} FROM {table} WHERE {column}>? AND {condition} ORDER BY {column} LIMIT ?',
                      parameters).fetchall()
    keys = [row[0] for row in rows[:limit]]
    more = len(rows) > limit
    while True:
        wanted = {name: keys if name == kind else [] for name in KINDS}
        data = export_records(db, wanted, node, bulk=True) if keys else {name: [] for name in KINDS}
        page = dict(kind=kind, keys=keys, records=data, next_cursor=keys[-1] if more else None)
        if len(encode(dict(version=1, node=node, page=page))) <= MAX_BODY:
            return page
        # Unicode names may expand in JSON. Keep every page below the wire cap.
        if len(keys) <= 1:
            raise ValueError('scan record exceeds response size limit')
        keys = keys[:max(1, len(keys) // 2)]
        more = True


def validate_page(page, scan):
    validate_scan(scan)
    shape(page, ('kind', 'keys', 'records', 'next_cursor'))
    kind = scan['kind']
    if page['kind'] != kind or not isinstance(page['keys'], list) or len(page['keys']) > scan['limit']:
        raise ValueError('invalid scan page')
    previous = scan['after']
    for key in page['keys']:
        text(key, PATTERNS[kind])
        if key <= previous:
            raise ValueError('scan keys did not advance')
        previous = key
    cursor = page['next_cursor']
    if cursor is not None and (not page['keys'] or cursor != page['keys'][-1]):
        raise ValueError('invalid scan continuation')
    wanted = {name: page['keys'] if name == kind else [] for name in KINDS}
    validate_records(page['records'], wanted)
    # Bulk airport pages enumerate canonical keys, not IATA aliases.
    if kind == 'airports' and any(row['key'] != row['icao'] for row in page['records']['airports']):
        raise ValueError('scan airport key is not canonical')
    return wanted
