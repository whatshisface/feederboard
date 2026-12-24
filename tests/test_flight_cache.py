"""Flight-number reuse must reduce requests without reassigning aircraft identity."""
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from feederboard.core.cache import CACHE_VERSION, CacheDatabase, DEFAULT_FLIGHT_CACHE_SECONDS
from feederboard.core.config import AppConfig, build_parser
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import FlightMetadata
from feederboard.core.peer_records import import_records, query


class FlightCacheTests(unittest.TestCase):
    def test_repairs_unverified_airframes_endpoints_without_renewing_routes(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            with closing(CacheDatabase(path, None, None)) as cache:
                expiry = time.time() + 600
                cache.put_airport('TST1', 'TST1', 'Local airfield')
                cache.put_flight('AAL123', FlightMetadata('AAL', 'KDCA', 'TST1', source='airframes',
                                                        marketed_ident='AAL456'), expiry)
                cache.put_flight('UAL123', FlightMetadata('UAL', 'KDCA', 'PHOT', source='flightaware'), expiry)
                with cache._connection as db:
                    db.execute("UPDATE flight_metadata SET origin='PHOT' WHERE callsign='AAL123'")
                    timestamps = db.execute("SELECT expires_at, updated_at FROM flight_metadata "
                                            "WHERE callsign='AAL123'").fetchone()
            with closing(CacheDatabase(path, None, None)) as cache:
                repaired = cache._connection.execute('''
                    SELECT origin, destination, marketed_ident, expires_at, updated_at
                    FROM flight_metadata WHERE callsign='AAL123'
                ''').fetchone()
                self.assertEqual(repaired, (None, 'TST1', 'AAL456', *timestamps))
                self.assertEqual(cache.get_flight('UAL123').destination, 'PHOT')

    def test_peer_airframes_route_uses_same_batch_airport_mapping(self):
        node = 'a' * 32
        metadata = asdict(FlightMetadata('AAL', 'PHOT', 'TST1', source='airframes'))
        metadata['codeshares'] = []
        value = dict(flights=[dict(key='AAL123', metadata=metadata, expires_at=time.time() + 600,
                                   origin_node=node)], aircraft=[],
                     airports=[dict(key='TST1', icao='TST1', iata='TST1', name='Local airfield', origin_node=node)])
        with closing(CacheDatabase(':memory:', None, None)) as cache:
            self.assertEqual(import_records(cache, value, query('AAL123', airports=['TST1']),
                                            max_flight_seconds=600), 2)
            route = cache.get_flight('AAL123')
            self.assertEqual((route.origin, route.destination), (None, 'TST1'))

    def test_cached_coordinate_endpoints_are_cleared_without_renewing_the_route(self):
        location = 'L 40.00000 -120.00000'
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            with closing(CacheDatabase(path, None, None)) as cache:
                cache.put_flight('AAL123', FlightMetadata('AAL', location, 'KDCA'), time.time() + 600)
                self.assertIsNone(cache.get_flight('AAL123').origin)
                with cache._connection as db:
                    db.execute('UPDATE flight_metadata SET origin=?', (location,))
                    timestamps = db.execute('SELECT expires_at, updated_at FROM flight_metadata').fetchone()
            with closing(CacheDatabase(path, None, None)) as cache:
                self.assertEqual(cache._connection.execute('''
                    SELECT origin, destination, expires_at, updated_at FROM flight_metadata
                ''').fetchone(), (None, 'KDCA', *timestamps))

    def test_additive_timestamps_backfill_existing_rows_once_and_track_new_writes(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            now = time.time()
            expiry = now + 86400
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('''CREATE TABLE flight_metadata (callsign TEXT PRIMARY KEY, flight_id TEXT,
                    source TEXT, carrier TEXT NOT NULL, origin TEXT, destination TEXT, aircraft_type TEXT,
                    expires_at REAL NOT NULL, version INTEGER NOT NULL)''')
                db.execute('INSERT INTO flight_metadata VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                           ('AAL123', 'leg', 'flightradar24', 'AAL', 'DCA', None, 'B738', expiry, CACHE_VERSION))
                db.execute('CREATE TABLE airport_metadata (icao TEXT PRIMARY KEY, iata TEXT NOT NULL, name TEXT)')
                db.execute("INSERT INTO airport_metadata VALUES ('KDCA', 'DCA', 'Washington National')")
            for stamp in (now, now + 60):
                with patch('feederboard.core.cache.time.time', return_value=stamp), \
                        closing(CacheDatabase(path, None, None)) as database:
                    db = database._connection
                    self.assertEqual(db.execute('SELECT expires_at, updated_at FROM flight_metadata').fetchone(),
                                     (expiry, now))
                    self.assertEqual(db.execute('SELECT updated_at FROM airport_metadata').fetchone(), (now,))
                    if stamp != now:
                        database.put_airport('KDCA', 'DCA')
                        database.put_flight('AAL123', FlightMetadata('AAL', 'DCA', 'JFK'), expiry)
                        self.assertEqual(db.execute('SELECT expires_at, updated_at FROM flight_metadata').fetchone(),
                                         (expiry, stamp))
                        self.assertEqual(db.execute('SELECT name, updated_at FROM airport_metadata').fetchone(),
                                         ('Washington National', stamp))

    def test_default_and_custom_lifetimes_avoid_requests_across_aircraft(self):
        self.assertEqual(DEFAULT_FLIGHT_CACHE_SECONDS, 2592000)
        self.assertEqual(AppConfig().flight_cache_seconds, 2592000)
        self.assertEqual(build_parser().parse_args([]).flight_cache_seconds, 2592000)
        for ttl in (DEFAULT_FLIGHT_CACHE_SECONDS, 10):
            with self.subTest(ttl=ttl):
                resolver = MarketingCarrierResolver('test', cache_database_path=':memory:',
                    flight_cache_seconds=ttl, legacy_metadata_path=None, legacy_airport_path=None)
                try:
                    first = FlightMetadata('AAL', 'DCA', 'ORD', aircraft_type='A319', registration='N111AA', hex_id='ABC123')
                    second = FlightMetadata('AAL', 'DCA', 'ORD', aircraft_type='B738', registration='N222AA', hex_id='DEF456')
                    now = time.time()
                    with patch.object(resolver._providers, 'flightradar', side_effect=[first, second]) as lookup:
                        with patch('feederboard.core.cache.time.time', return_value=now):
                            resolver.resolve('AAL123', 'AAL', 'ABC123')
                        with patch('feederboard.core.cache.time.time', return_value=now + ttl - 1):
                            reused = resolver.resolve('AAL123', 'AAL', 'DEF456')
                            self.assertEqual(reused.aircraft_type, 'A319')
                            self.assertIsNone(reused.registration)
                            self.assertIsNone(reused.hex_id)
                            self.assertEqual(lookup.call_count, 1)
                            displayed = resolver.with_aircraft_cache('DEF456', reused)
                            self.assertEqual(displayed.aircraft_type, 'A319')
                            self.assertIsNone(resolver._database.get_aircraft('DEF456'))
                        with patch('feederboard.core.cache.time.time', return_value=now + ttl):
                            self.assertEqual(resolver.resolve('AAL123', 'AAL', 'DEF456').aircraft_type, 'B738')
                            self.assertEqual(lookup.call_count, 2)
                        self.assertEqual(resolver._database.get_aircraft('ABC123'), ('A319', 'N111AA'))
                        self.assertEqual(resolver._database.get_aircraft('DEF456'), ('B738', 'N222AA'))
                finally:
                    resolver.close()

    def test_aircraft_details_override_flight_fallback_without_learning_it(self):
        resolver = MarketingCarrierResolver(cache_database_path=':memory:', legacy_metadata_path=None, legacy_airport_path=None)
        try:
            flight = FlightMetadata('AAL', aircraft_type='A319')
            result = resolver.with_aircraft_cache('ABC123', flight, 'N123AA')
            self.assertEqual((result.aircraft_type, result.registration), ('A319', 'N123AA'))
            self.assertEqual(resolver._database.get_aircraft('ABC123'), (None, 'N123AA'))
            resolver._database.put_aircraft('ABC123', 'B738', None)
            result = resolver.with_aircraft_cache('ABC123', flight)
            self.assertEqual((result.aircraft_type, result.registration), ('B738', 'N123AA'))
        finally:
            resolver.close()

    def test_migration_collapses_flights_preserves_expiry_and_aircraft(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            expires = time.time() + 3600
            with closing(sqlite3.connect(path)) as connection:
                connection.executescript('''
                    CREATE TABLE flight_metadata (
                        callsign TEXT, lookup_icao TEXT, flight_id TEXT, hex_id TEXT,
                        source TEXT, carrier TEXT, origin TEXT, destination TEXT,
                        aircraft_type TEXT, registration TEXT, expires_at REAL, version INTEGER,
                        PRIMARY KEY (callsign, lookup_icao));
                    CREATE TABLE airport_codes (icao TEXT PRIMARY KEY, iata TEXT);
                    INSERT INTO airport_codes VALUES ('KDCA', 'DCA');
                ''')
                connection.executemany('INSERT INTO flight_metadata VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', [
                    ('AAL123', 'ABC123', 'leg1', 'ABC123', 'fr24', 'AAL', 'DCA', 'ORD', 'A319', 'N111AA', expires, 4),
                    ('AAL123', 'DEF456', 'leg2', 'DEF456', 'fr24', 'AAL', 'DCA', 'LAX', 'B738', 'N222AA', expires + 1, 4),
                    ('BAD123', 'ABC999', 'bad', 'DEF999', 'fr24', 'BAD', None, None, 'WRONG', 'N999AA', expires, 4),
                    ('OLD123', 'ABC000', 'old', None, 'fr24', 'OLD', None, None, None, None, 1, 4),
                ])
                connection.commit()
            for _ in range(2):  # Reopening must not remigrate, lose identities or reset expiry.
                database = CacheDatabase(path, None, None)
                try:
                    columns = {row[1] for row in database._connection.execute('PRAGMA table_info(flight_metadata)')}
                    self.assertFalse(columns & {'registration', 'lookup_icao', 'hex_id'})
                    self.assertIn('aircraft_type', columns)
                    self.assertIn('updated_at', columns)
                    flight = database.get_flight('AAL123')
                    self.assertEqual((flight.destination, flight.aircraft_type, flight.flight_id), ('LAX', 'B738', 'leg2'))
                    self.assertIsNone(flight.registration)
                    self.assertIsNone(flight.hex_id)
                    self.assertEqual(database._connection.execute("SELECT expires_at FROM flight_metadata WHERE callsign='AAL123'").fetchone()[0], expires + 1)
                    self.assertEqual(database.get_aircraft('ABC123'), ('A319', 'N111AA'))
                    self.assertEqual(database.get_aircraft('DEF456'), ('B738', 'N222AA'))
                    self.assertIsNone(database.get_aircraft('ABC999'))
                    self.assertIsNone(database.get_flight('OLD123'))
                    self.assertEqual(database.get_airport('KDCA'), 'DCA')
                finally:
                    database.close()
