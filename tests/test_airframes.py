"""Airframes enrichment and the boundaries of paid fallback."""
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

from feederboard.core.airframes import Airframes
from feederboard.core.config import AppConfig
from feederboard.core.marketing import MarketingCarrierResolver, SelectedFlightResolver
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.runtime import FlightTrackingSession


def flight(icao, callsign, origin='KDCA', destination='KPHL', **changes):
    return dict({'hex': icao, 'flightRaw': callsign, 'departure': origin, 'arrival': destination,
                 'tail': 'N123AB', 'aircraftType': 'B738', 'transport': 'aircraft',
                 'status': 'active', 'lastSeenAt': time.time()}, **changes)


class AirframesTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.cache = str(Path(self.stack.enter_context(TemporaryDirectory())) / 'cache.sqlite3')
        self.http = self.stack.enter_context(patch('feederboard.core.airframes.urlopen'))
        self.airframes = Airframes('test-key', lambda: True)

    def respond(self, *records):
        self.http.return_value = BytesIO(json.dumps(records).encode())

    def resolver(self, cls=MarketingCarrierResolver, **kwargs):
        resolver = cls(cache_database_path=self.cache, airframes=self.airframes, **kwargs)
        self.stack.callback(resolver.close)
        return resolver

    def test_bulk_worker_includes_unpositioned_and_no_callsign_without_paid_requests(self):
        self.respond(flight('ABC001', 'AAL123'), flight('ABC002', 'UAL123', destination=None),
                     flight('ABC003', 'DAL123', tail='N987CD'), flight('ABC004', 'JBU123', phase='landed'),
                     flight('ABC005', 'AAL500', lastSeenAt=time.time() - 1000))
        config = AppConfig(cache_database_file=self.cache, airframes_api_key='test-key',
                           screen_enabled=False, list_api_lookups=False, map_api_lookups=False)

        def receive(tracker, *_args, **_kwargs):
            for index, ident in enumerate(('AAL123', 'UAL123', None, 'JBU123', 'AAL500'), start=1):
                tracker.update(Aircraft(f'ABC00{index}', utcnow(), callsign=ident))

        with patch('feederboard.core.runtime.receive_forever', new=receive), \
                patch('feederboard.core.providers.ApiTransport.get') as paid, FlightTrackingSession(config) as session:
            deadline = time.monotonic() + 8
            while not session.poll() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertEqual(session.resolver.cached_or_fallback('AAL123', '').destination, 'PHL')
            self.assertEqual(session.resolver.cached_or_fallback('UAL123', '').origin, 'DCA')
            self.assertIsNone(session.resolver.cached_or_fallback('JBU123', '').source)
            self.assertIsNone(session.resolver.cached_or_fallback('AAL500', '').source)
            self.assertEqual(session.metadata(session.tracker.aircraft('ABC003')).registration, 'N987CD')
            self.assertIsNone(session.resolver.cached_or_fallback('DAL123', '').source)
            paid.assert_not_called()
        request = self.http.call_args.args[0]
        self.assertEqual(request.get_header('X-api-key'), 'test-key')
        self.assertFalse(request.headers.get('X-api-key'))
        self.assertEqual(request.get_header('User-agent'), 'Feederboard/1.0')
        self.http.assert_called_once()

    def test_same_airport_triggers_paid_chain_only_from_eligible_lookup(self):
        self.respond(flight('ABC001', 'AAL123', 'DCA', 'KDCA'))
        resolver = self.resolver(flightradar_api_key='fr24', flightaware_api_key='fa')
        with patch.object(resolver._providers, 'flightradar',
                          return_value=FlightMetadata('AAL', 'DCA')) as fr24, \
                patch.object(resolver._providers, 'flightaware',
                             return_value=FlightMetadata('AAL', 'DCA', 'PHL', source='flightaware')) as fa:
            resolver.enrich_airframes([Aircraft('ABC001', utcnow(), callsign='AAL123')])
            fr24.assert_not_called()
            fa.assert_not_called()
            self.assertEqual(resolver.cached_or_fallback('AAL123', '').destination, 'DCA')
            result = resolver.resolve('AAL123', 'AAL', 'ABC001')
            self.assertEqual((result.origin, result.destination, result.source), ('DCA', 'PHL', 'flightaware'))
            fr24.assert_called_once_with('AAL123', 'AAL', 'ABC001', registration='N123AB')
            fa.assert_called_once()
            self.assertFalse(resolver.enrich_airframes([Aircraft('ABC001', utcnow(), callsign='AAL123')]))
        self.http.assert_called_once()

    def test_complete_airframes_match_avoids_paid_providers(self):
        self.respond(flight('ABC001', 'OTHER', destination='KORD'), flight('ABC001', 'AAL123'),
                     flight('ABC002', 'AAL123', destination='KJFK'))
        resolver = self.resolver(flightradar_api_key='fr24', flightaware_api_key='fa')
        with patch('feederboard.core.providers.ApiTransport.get') as paid:
            result = resolver.resolve('AAL123', 'AAL', 'ABC001')
            self.assertEqual((result.origin, result.destination, result.source), ('DCA', 'PHL', 'airframes'))
            paid.assert_not_called()

    def test_complete_airframes_route_with_only_operating_carrier_refreshes_via_fr24(self):
        self.respond(flight('ABC001', 'RPA1234', flightIata='RPA1234'))
        resolver = self.resolver(flightradar_api_key='fr24', flightaware_api_key='fa')
        aircraft = Aircraft('ABC001', utcnow(), callsign='RPA1234')
        resolver.enrich_airframes([aircraft])
        cached = resolver._database.get_flight('RPA1234')
        self.assertEqual((cached.origin, cached.destination, cached.marketing_icao), ('DCA', 'PHL', 'RPA'))
        self.assertFalse(resolver.metadata_current('RPA1234'))
        replacement = FlightMetadata('AAL', 'DCA', 'LGA', 'E75L', hex_id='ABC001', source='flightradar24',
                                     marketed_ident='AAL4567')
        with patch.object(resolver._providers, 'flightradar', return_value=replacement) as fr24, \
                patch.object(resolver._providers, 'flightaware') as fa:
            result = resolver.resolve('RPA1234', 'RPA', 'ABC001')
            self.assertEqual((result.destination, result.marketing_icao, result.marketed_ident),
                             ('LGA', 'AAL', 'AAL4567'))
            self.assertTrue(resolver.metadata_current('RPA1234'))
            resolver.enrich_airframes([aircraft])
            self.assertEqual(resolver._database.get_flight('RPA1234'), result)
            self.assertEqual(resolver._database.get_aircraft('ABC001')[0], 'E75L')
            fr24.assert_called_once()
            fa.assert_not_called()

    def test_partial_paid_record_is_saved_before_flightaware_replaces_it(self):
        self.respond(flight('ABC001', 'RPA1234'))
        resolver = self.resolver(flightradar_api_key='fr24', flightaware_api_key='fa')

        def fr24_match(*_args, **_kwargs):
            cached = resolver._database.get_flight('RPA1234')
            self.assertEqual((cached.source, cached.destination), ('airframes', 'PHL'))
            return FlightMetadata('RPA', 'DCA', 'JFK', 'E75L', hex_id='ABC001', source='flightradar24')

        def flightaware_match(*_args):
            cached = resolver._database.get_flight('RPA1234')
            self.assertEqual((cached.source, cached.destination, cached.marketing_icao), ('flightradar24', 'JFK', 'RPA'))
            return FlightMetadata('DAL', 'DCA', 'LGA', 'E75S', hex_id='ABC001', source='flightaware',
                                  marketed_ident='DAL5678')

        with patch.object(resolver._providers, 'flightradar', side_effect=fr24_match), \
                patch.object(resolver._providers, 'flightaware', side_effect=flightaware_match):
            result = resolver.resolve('RPA1234', 'RPA', 'ABC001')
        self.assertEqual((result.source, result.marketed_ident, result.destination, result.aircraft_type),
                         ('flightaware', 'DAL5678', 'LGA', 'E75S'))
        self.assertEqual(resolver._database.get_flight('RPA1234'), result)

    def test_higher_source_partial_result_preserves_cached_route(self):
        self.respond(flight('ABC001', 'RPA1234'))
        resolver = self.resolver(SelectedFlightResolver, flightradar_api_key='fr24', flightaware_api_key='fa')
        result = FlightMetadata('AAL', 'DCA', source='flightradar24', marketed_ident='AAL4567')
        with patch.object(resolver._providers, 'flightradar', return_value=result), \
                patch.object(resolver._providers, 'flightaware') as fa:
            result = resolver.resolve('RPA1234', 'RPA', 'ABC001')
        self.assertEqual((result.source, result.marketed_ident, result.origin, result.destination),
                         ('flightradar24', 'AAL4567', 'DCA', 'PHL'))
        fa.assert_not_called()

    def test_selection_with_airframes_keeps_provider_budgets(self):
        self.respond(flight('ABC001', 'AAL123', destination=None))
        resolver = self.resolver(SelectedFlightResolver, flightradar_api_key='fr24', api_daily_limit=1)
        now = time.time()
        self.assertTrue(resolver._database.reserve_request('flightradar24', 'flights', 0, 1, now))
        with patch('feederboard.core.providers.urlopen') as paid:
            result = resolver.resolve('AAL123', 'AAL', 'ABC001')
            self.assertEqual((result.origin, result.destination, result.source), ('DCA', None, 'airframes'))
            paid.assert_not_called()

    def test_failed_snapshot_does_not_block_an_allowed_paid_lookup(self):
        self.http.side_effect = OSError
        resolver = self.resolver(flightradar_api_key='fr24')
        with patch.object(resolver._providers, 'flightradar',
                          return_value=FlightMetadata('AAL', 'DCA', 'PHL', source='flightradar24')) as fr24:
            self.assertEqual(resolver.resolve('AAL123', 'AAL', 'ABC001').source, 'flightradar24')
            fr24.assert_called_once()

    def test_snapshot_survives_timeouts_until_it_expires(self):
        self.respond(flight('ABC001', 'AAL123'))
        with patch('feederboard.core.airframes.time.monotonic', return_value=100) as clock:
            snapshot = self.airframes.snapshot()
            self.assertIn('ABC001', snapshot)
            self.http.side_effect = URLError(TimeoutError())
            clock.return_value = 130
            self.assertIs(self.airframes.snapshot(), snapshot)
            self.assertIsNone(self.airframes.last_error)
            clock.return_value = 395
            self.assertIs(self.airframes.snapshot(), snapshot)
            clock.return_value = 400
            self.assertEqual(self.airframes.snapshot(), {})
            self.assertEqual(self.airframes.last_error, 'Airframes: TimeoutError')
            self.assertEqual(self.http.call_count, 3)
            self.http.side_effect = None
            self.respond()
            clock.return_value = 425
            self.assertEqual(self.airframes.snapshot(), {})
            self.assertIsNone(self.airframes.last_error)

    def test_stale_snapshot_does_not_match_an_expired_observation(self):
        now = time.time()
        self.respond(flight('ABC001', 'AAL123', lastSeenAt=now - 890))
        with patch('feederboard.core.airframes.time.time', return_value=now) as clock:
            snapshot = self.airframes.snapshot()
            self.assertIsNotNone(Airframes.match(snapshot, 'AAL123', 'AAL', 'ABC001'))
            clock.return_value += 15
            self.assertIsNone(Airframes.match(snapshot, 'AAL123', 'AAL', 'ABC001'))

    def test_airframes_requires_known_airports_and_accepts_cached_local_codes(self):
        self.respond(flight('ABC001', 'AAL123', 'PHOT', 'KDCA'),
                     flight('ABC002', 'UAL123', 'KFIT', 'TST1'),
                     flight('ABC003', 'DAL123', 'TSS', '6N5'))
        resolver = self.resolver()
        resolver._database.put_airport('TST1', 'TST1', 'Local airfield')
        for ident, icao, expected in (('AAL123', 'ABC001', (None, 'DCA')),
                                      ('UAL123', 'ABC002', ('KFIT', 'TST1')),
                                      ('DAL123', 'ABC003', ('TSS', 'TSS'))):
            with self.subTest(ident=ident):
                route = resolver.resolve(ident, ident[:3], icao)
                self.assertEqual((route.origin, route.destination), expected)
