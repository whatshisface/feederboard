from contextlib import closing
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

from feederboard.core.cache import CacheDatabase
from feederboard.core.config import AppConfig, build_parser, load_config
from feederboard.core.enrichment import MetadataLoader
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.providers import ApiTransport, metadata_from_flightradar_response
from feederboard.core.receiver import FeedHealth, SBSLineBuffer, receive_forever
from feederboard.core.sbs import parse_message
from feederboard.led.scenes import FlightRotation, FlightListSnapshot
from feederboard.core.tracker import AircraftTracker
from urllib.request import Request


def message(**changes):
    fields = [''] * 22
    values = {0: 'MSG', 4: 'ABC123', 10: 'AAL123', 11: '12000', 14: '38.9', 15: '-77.1', 21: '0'}
    values.update({int(k): str(v) for k, v in changes.items()})
    for index, value in values.items():
        fields[index] = value
    return ','.join(fields)


class ValidationTests(unittest.TestCase):
    def test_invalid_configuration_fails_before_runtime(self):
        cases = [dict(flightradar_enabled='false'), dict(closest_count=2.5), dict(closest_count=True),
                 dict(port=70000), dict(single_dwell_seconds=float('nan')), dict(map_zoom_levels=[float('inf')]),
                 dict(max_distance_nm=0), dict(brightness=101), dict(night_start='25:30'),
                 dict(min_altitude_ft=10000, max_altitude_ft=1000), dict(replay_speed=0)]
        for values in cases:
            with self.subTest(values=values), self.assertRaises((ValueError, __import__('argparse').ArgumentTypeError)):
                AppConfig(**values)

    def test_unknown_keys_and_missing_explicit_file_are_errors(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yaml'
            self.assertEqual(load_config(str(path)), {})
            with self.assertRaises(SystemExit):
                load_config(str(path), required=True)
            path.write_text('{"flightradar_enable": false}')
            with self.assertRaisesRegex(SystemExit, 'Unknown configuration'):
                load_config(str(path))

    def test_cli_overrides_file_and_empty_keys_preserve_environment(self):
        with patch.dict('os.environ', {'FR24_API_TOKEN': 'example'}):
            parsed = build_parser({'brightness': 50, 'flightradar_api_key': ''}).parse_args(['--brightness', '25'])
        config = AppConfig(**vars(parsed))
        self.assertEqual(config.brightness, 25)
        self.assertEqual(config.flightradar_api_key, 'example')

    def test_sbs_ground_flag_and_numeric_validation(self):
        for flag, expected in [('-1', True), ('1', True), ('0', False), ('', None)]:
            self.assertIs(parse_message(message(**{'21': flag})).on_ground, expected)
        for field, value in [('14', 'nan'), ('15', 'inf'), ('14', '91'), ('15', '181')]:
            aircraft = parse_message(message(**{field: value}))
            self.assertIsNone(aircraft.latitude)
            self.assertIsNone(aircraft.longitude)
        self.assertIsNone(parse_message(message(**{'4': '../bad'})))
        self.assertIsNone(parse_message(message(**{'12': '-2'})).groundspeed_kts)
        self.assertIsNone(parse_message(message(**{'13': '360'})).track_deg)


class FreshnessTests(unittest.TestCase):
    def test_sparse_updates_do_not_refresh_position_or_resurrect_it_in_scenes(self):
        now = utcnow()
        tracker = AircraftTracker(stale_seconds=120, position_stale_seconds=60)
        with patch('feederboard.core.tracker.utcnow', return_value=now):
            tracker.update(Aircraft('ABC123', now, latitude=38.9, longitude=-77.1))
            rotation = FlightRotation()
            first, distance = rotation.choose(tracker, 38.9, -77.1, 1, 1000, 0)
            snapshot = FlightListSnapshot(((first, distance, FlightMetadata('')),), 0, 5)
        for seconds in (30, 60, 90, 120, 150):
            at = now + timedelta(seconds=seconds)
            with patch('feederboard.core.tracker.utcnow', return_value=at):
                tracker.update(Aircraft('ABC123', at, altitude_ft=10000))
                if seconds > 60:
                    self.assertEqual(tracker.closest(38.9, -77.1, 1), [])
                    self.assertIsNone(rotation.choose(tracker, 38.9, -77.1, 1, 1000, seconds))
                    self.assertEqual(snapshot.live_page(seconds, tracker, 38.9, -77.1, {}), [])
        self.assertIsNotNone(tracker.aircraft('ABC123'))

    def test_expired_record_is_removed_before_sparse_merge(self):
        now = utcnow()
        tracker = AircraftTracker()
        with patch('feederboard.core.tracker.utcnow', return_value=now):
            tracker.update(Aircraft('ABC123', now, callsign='OLD123', latitude=1, longitude=1))
        later = now + timedelta(seconds=600)
        with patch('feederboard.core.tracker.utcnow', return_value=later):
            tracker.update(Aircraft('ABC123', later, altitude_ft=1000))
            self.assertIsNone(tracker.aircraft('ABC123').callsign)
            self.assertEqual(tracker.closest(0, 0, 1), [])


class TransportTests(unittest.TestCase):
    def test_fragmented_records_survive_timeout(self):
        import socket
        stop = threading.Event()
        connection = MagicMock()
        connection.__enter__.return_value = connection
        line = message().encode() + b'\r\n'
        pieces = iter([line[:12], socket.timeout(), line[12:], b''])
        def recv(_):
            result = next(pieces)
            if isinstance(result, Exception):
                raise result
            if not result:
                stop.set()
            return result
        connection.recv.side_effect = recv
        health, tracker = FeedHealth(), AircraftTracker()
        with patch('feederboard.core.receiver.socket.create_connection', return_value=connection) as connect:
            receive_forever(tracker, 'test', 30003, stop, health=health)
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(health.messages, 1)
        self.assertEqual(tracker.aircraft('ABC123').latitude, 38.9)
        connection.makefile.assert_not_called()

    def test_eof_reconnects_with_backoff(self):
        stop = threading.Event()
        stop.wait = Mock(return_value=False)
        first, second = MagicMock(), MagicMock()
        first.__enter__.return_value, second.__enter__.return_value = first, second
        first.recv.return_value = b''
        def end(_):
            stop.set()
            return (message() + '\n').encode()
        second.recv.side_effect = end
        tracker = AircraftTracker()
        with patch('feederboard.core.receiver.socket.create_connection', side_effect=[first, second]):
            receive_forever(tracker, 'test', 30003, stop)
        stop.wait.assert_called_once_with(3)
        self.assertIsNotNone(tracker.aircraft('ABC123'))

    def test_oversized_record_is_discarded_through_next_newline(self):
        buffer = SBSLineBuffer(limit=4)
        self.assertEqual(buffer.feed(b'12345'), [])
        self.assertEqual(buffer.feed(b'678\nok\n'), ['ok'])
        self.assertEqual(buffer.dropped, 1)
        self.assertEqual(buffer.buffer, b'')


class FakeResolver:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.last_lookup_success = False
        self.last_error = None
        self.cache_hits = self.fallbacks = self.calls = 0
        self.closed = False

    def resolve(self, *_):
        self.calls += 1
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        self.last_lookup_success = outcome is not None
        return outcome or FlightMetadata('AAL')

    def with_aircraft_cache(self, _, metadata, __):
        return metadata

    def close(self):
        self.closed = True


def complete(loader):
    deadline = time.monotonic() + 2
    while loader.has_pending() and time.monotonic() < deadline:
        time.sleep(0.001)
    if loader.has_pending():
        raise AssertionError('worker did not complete')


class WorkerTests(unittest.TestCase):
    def test_exception_and_empty_result_retry_same_identity_then_refresh_success(self):
        now = [1.0]
        resolver = FakeResolver([ValueError('bad payload'), None, FlightMetadata('AAL'), FlightMetadata('DAL')])
        loader = MetadataLoader(lambda: resolver, retry_seconds=1, refresh_seconds=10, clock=lambda: now[0])
        try:
            with self.assertLogs('feederboard.core.enrichment', 'WARNING'):
                loader.submit('AAL123', 'AAL', 'ABC123')
                complete(loader)
            self.assertTrue(loader.snapshot()['alive'])
            loader.submit('AAL123', 'AAL', 'ABC123')
            self.assertEqual(resolver.calls, 1)
            for next_time in (2, 4, 14):
                now[0] = next_time
                loader.submit('AAL123', 'AAL', 'ABC123')
                complete(loader)
            self.assertEqual(resolver.calls, 4)
            self.assertEqual(loader.drain()[-1][1].marketing_icao, 'DAL')
        finally:
            loader.close()
        self.assertFalse(loader._thread.is_alive())
        self.assertTrue(resolver.closed)

    def test_factory_failure_does_not_kill_worker(self):
        now = [1]
        resolver = FakeResolver([FlightMetadata('AAL')])
        factory = Mock(side_effect=[sqlite3.OperationalError('locked'), resolver])
        loader = MetadataLoader(factory, retry_seconds=1, clock=lambda: now[0])
        try:
            with self.assertLogs('feederboard.core.enrichment', 'WARNING'):
                loader.submit('AAL123', 'AAL', 'ABC123')
                complete(loader)
            now[0] = 2
            loader.submit('AAL123', 'AAL', 'ABC123')
            complete(loader)
            self.assertEqual(loader.snapshot()['completed'], 1)
        finally:
            loader.close()

    def test_same_callsign_on_another_aircraft_is_a_separate_request(self):
        resolver = FakeResolver([FlightMetadata('AAL'), FlightMetadata('AAL')])
        loader = MetadataLoader(lambda: resolver)
        try:
            loader.submit('AAL123', 'AAL', 'ABC123')
            complete(loader)
            loader.submit('AAL123', 'AAL', 'DEF456')
            complete(loader)
            self.assertEqual(resolver.calls, 2)
        finally:
            loader.close()


class CacheIdentityTests(unittest.TestCase):
    def test_callsign_reuse_cannot_poison_another_aircraft(self):
        resolver = MarketingCarrierResolver(cache_database_path=':memory:', legacy_metadata_path=None, legacy_airport_path=None)
        try:
            old = FlightMetadata('AAL', 'DCA', 'ORD', 'A319', 'N111AA', 'leg1', 'ABC123', 'flightradar24')
            resolver._database.put_flight('AAL123', old, time.time() + 60)
            cached = resolver.cached_or_fallback('AAL123', 'AAL', 'DEF456')
            self.assertEqual(cached.aircraft_type, 'A319')
            self.assertIsNone(cached.registration)
            self.assertIsNone(cached.hex_id)
            self.assertEqual(resolver.with_aircraft_cache('DEF456', cached).aircraft_type, 'A319')
            self.assertIsNone(resolver._database.get_aircraft('DEF456'))
            new = resolver.with_aircraft_cache('DEF456', old, 'N222AA')
            self.assertIsNone(new.aircraft_type)
            self.assertEqual(resolver._database.get_aircraft('DEF456'), (None, 'N222AA'))
            self.assertEqual(resolver.with_aircraft_cache('ABC123', old).aircraft_type, 'A319')
        finally:
            resolver.close()

    def test_migration_quarantines_unverified_aircraft_attributes(self):
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'old.db')
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE aircraft_metadata (icao TEXT PRIMARY KEY, aircraft_type TEXT, registration TEXT, updated_at REAL)')
                db.execute("INSERT INTO aircraft_metadata VALUES ('ABC123', 'WRONG', 'N111AA', 1)")
                db.commit()
            db = CacheDatabase(path, None, None)
            try:
                self.assertIsNone(db.get_aircraft('ABC123'))
                db.put_aircraft('ABC123', None, 'N222AA')
                self.assertEqual(db.get_aircraft('ABC123'), (None, 'N222AA'))
            finally:
                db.close()

    def test_normalizing_airports_does_not_extend_expiry(self):
        db = CacheDatabase(':memory:', None, None)
        try:
            with patch('feederboard.core.cache.time.time', return_value=100):
                db.put_flight('AAL123', FlightMetadata('AAL', 'KDCA', 'KORD'), 110)
                db.update_airports('AAL123', FlightMetadata('AAL', 'DCA', 'ORD'))
            with patch('feederboard.core.cache.time.time', return_value=111):
                self.assertIsNone(db.get_flight('AAL123'))
        finally:
            db.close()

    def test_provider_aliases_and_flight_identity_are_retained(self):
        result = metadata_from_flightradar_response({'data': [{'operated_as': 'AAL', 'origin_icao': 'KDCA',
            'destination_icao_actual': 'KORD', 'fr24_id': 'leg1', 'hex': 'abc123'}]}, 'AAL')
        self.assertEqual((result.origin, result.destination, result.flight_id, result.hex_id), ('KDCA', 'KORD', 'leg1', 'ABC123'))

    def test_lookup_selects_matching_hex_and_caches_flight_type(self):
        resolver = MarketingCarrierResolver('example', cache_database_path=':memory:', legacy_metadata_path=None, legacy_airport_path=None)
        try:
            response = {'data': [{'hex': 'ABC123', 'type': 'A319', 'fr24_id': 'wrong'},
                                 {'hex': 'DEF456', 'type': 'B738', 'fr24_id': 'right'}]}
            with patch('feederboard.core.providers.urlopen', return_value=StringIO(json.dumps(response))):
                result = resolver.resolve('AAL123', 'AAL', 'DEF456')
            self.assertEqual(result.flight_id, 'right')
            self.assertEqual(resolver.cached_or_fallback('AAL123', 'AAL', 'DEF456').aircraft_type, 'B738')
        finally:
            resolver.close()


class BudgetTests(unittest.TestCase):
    def test_global_budget_counts_fallback_and_airports_and_survives_restart(self):
        now = time.time()
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'cache.db')
            db = CacheDatabase(path, None, None)
            self.assertTrue(db.reserve_request('fr24', 'flights', 2, 5, now))
            self.assertTrue(db.reserve_request('fr24', 'airports', 2, 5, now))
            db.close()
            db = CacheDatabase(path, None, None)
            try:
                self.assertFalse(db.reserve_request('fa', 'flights', 2, 5, now))
                self.assertTrue(db.reserve_request('fa', 'flights', 2, 5, now + 3600))
            finally:
                db.close()

    def test_daily_limit_resets_at_next_utc_day(self):
        db = CacheDatabase(':memory:', None, None)
        try:
            self.assertTrue(db.reserve_request('fr24', 'flights', 0, 1, 100))
            self.assertFalse(db.reserve_request('fr24', 'flights', 0, 1, 3700))
            self.assertTrue(db.reserve_request('fr24', 'flights', 0, 1, 86500))
        finally:
            db.close()

    def test_malformed_response_releases_result_budget(self):
        db = CacheDatabase(':memory:', None, None)
        transport = ApiTransport(db, hourly_limit=1)
        try:
            with patch('feederboard.core.providers.urlopen', return_value=StringIO('[]')) as network, self.assertLogs('feederboard.core.providers', 'WARNING'):
                self.assertIsNone(transport.get(Request('https://example.test'), 'fr24', 'flights'))
                self.assertIsNone(transport.get(Request('https://example.test'), 'fr24', 'flights'))
            self.assertEqual(network.call_count, 2)
            self.assertEqual(db.usage()[0]['errors'], 2)
            self.assertEqual(db.usage()[0]['denied'], 0)
            self.assertEqual(db.usage()[0]['results'], 0)
            self.assertEqual(db.usage()[0]['reserved'], 0)
        finally:
            db.close()

    def test_parallel_connections_cannot_overspend_budget(self):
        from concurrent.futures import ThreadPoolExecutor
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'shared.db')
            CacheDatabase(path, None, None).close()
            barrier = threading.Barrier(2)
            def reserve(_):
                database = CacheDatabase(path, None, None)
                try:
                    barrier.wait(timeout=2)
                    return database.reserve_request('fr24', 'flights', 1, 1)
                finally:
                    database.close()
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(reserve, range(2)))
            self.assertEqual(sorted(results), [False, True])
