"""Flight-number reuse must reduce requests without reassigning aircraft identity."""
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from feederboard.core.cache import CacheDatabase, DEFAULT_FLIGHT_CACHE_SECONDS
from feederboard.core.config import AppConfig, build_parser
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import FlightMetadata
from feederboard.core.peer_records import import_records, query


class FlightCacheTests(unittest.TestCase):
    def test_airframes_writes_only_known_airports(self):
        with closing(CacheDatabase(':memory:')) as cache:
            expiry = time.time() + 600
            cache.put_airport('TST1', 'TST1', 'Local airfield')
            cache.put_flight('AAL123', FlightMetadata('AAL', 'PHOT', 'TST1', source='airframes'), expiry)
            cache.put_flight('UAL123', FlightMetadata('UAL', 'KDCA', 'PHOT', source='flightaware'), expiry)
            flight = cache.get_flight('AAL123')
            self.assertEqual((flight.origin, flight.destination), (None, 'TST1'))
            self.assertEqual(cache.get_flight('UAL123').destination, 'PHOT')

    def test_peer_airframes_route_uses_same_batch_airport_mapping(self):
        node = 'a' * 32
        metadata = asdict(FlightMetadata('AAL', 'PHOT', 'TST1', source='airframes'))
        metadata['codeshares'] = []
        value = dict(flights=[dict(key='AAL123', metadata=metadata, expires_at=time.time() + 600,
                                   origin_node=node)], aircraft=[],
                     airports=[dict(key='TST1', icao='TST1', iata='TST1', name='Local airfield', origin_node=node)])
        with closing(CacheDatabase(':memory:')) as cache:
            self.assertEqual(import_records(cache, value, query('AAL123', airports=['TST1']),
                                            max_flight_seconds=600), 2)
            route = cache.get_flight('AAL123')
            self.assertEqual((route.origin, route.destination), (None, 'TST1'))

    def test_cache_rejects_coordinates_but_keeps_the_other_endpoint(self):
        with closing(CacheDatabase(':memory:')) as cache:
            flight = FlightMetadata('AAL', 'L 40.00000 -120.00000', 'KDCA')
            cache.put_flight('AAL123', flight, time.time() + 600)
            saved = cache.get_flight('AAL123')
            self.assertEqual((saved.origin, saved.destination), (None, 'KDCA'))

    def test_reopening_preserves_expiry_and_timestamps_until_new_writes(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            now = time.time()
            expiry = now + 86400
            flight = FlightMetadata('AAL', 'DCA', 'JFK', 'B738', registration='N123AA',
                                    hex_id='ABC123', marketed_ident='AAL123', codeshares=('BAW123',))
            with patch('feederboard.core.cache.time.time', return_value=now), closing(CacheDatabase(path)) as cache:
                cache.put_flight('AAL123', flight, expiry)
                cache.put_airport('KDCA', 'DCA', 'Washington National')
            with patch('feederboard.core.cache.time.time', return_value=now + 60), closing(CacheDatabase(path)) as cache:
                saved = cache.get_flight('AAL123')
                self.assertEqual(saved, replace(flight, registration=None, hex_id=None))
                db = cache._connection
                self.assertEqual(db.execute('SELECT expires_at, updated_at FROM flight_metadata').fetchone(),
                                 (expiry, now))
                self.assertEqual(db.execute('SELECT updated_at FROM airport_metadata').fetchone(), (now,))
                cache.put_airport('KDCA', 'DCA')
                cache.put_flight('AAL123', flight, expiry)
                self.assertEqual(db.execute('SELECT expires_at, updated_at FROM flight_metadata').fetchone(),
                                 (expiry, now + 60))
                self.assertEqual(db.execute('SELECT name, updated_at FROM airport_metadata').fetchone(),
                                 ('Washington National', now + 60))

    def test_default_and_custom_lifetimes_avoid_requests_across_aircraft(self):
        self.assertEqual(DEFAULT_FLIGHT_CACHE_SECONDS, 2592000)
        self.assertEqual(AppConfig().flight_cache_seconds, 2592000)
        self.assertEqual(build_parser().parse_args([]).flight_cache_seconds, 2592000)
        for ttl in (DEFAULT_FLIGHT_CACHE_SECONDS, 10):
            with self.subTest(ttl=ttl):
                resolver = MarketingCarrierResolver('test', cache_database_path=':memory:',
                    flight_cache_seconds=ttl)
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
        resolver = MarketingCarrierResolver(cache_database_path=':memory:')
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
