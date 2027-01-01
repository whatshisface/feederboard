"""Test directory budgets, persistent names, and the single-flight display."""
from contextlib import closing
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from feederboard.core.airframes import Airframes
from feederboard.core.cache import CacheDatabase, FR24_OPERATOR_LIFETIME_SECONDS
from feederboard.core.config import AppConfig
from feederboard.core.flightaware_usage import FlightAwareUsage, period_starts
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.operators import (
    FAILURE_RETRY_SECONDS, MISS_LIFETIME_SECONDS, NAME_LIFETIME_SECONDS, OperatorDirectory,
    unnamed_operator_code,
)
from feederboard.core.providers import ApiTransport
from feederboard.core.runtime import FlightTrackingSession
from feederboard.led.display import build_frame
from feederboard.screen.app import flight_snapshot


class OperatorNameTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / 'cache.sqlite3')
        self.now = int(time.time() // 86400) * 86400 + 3600
        self.clock = patch('feederboard.core.operators.time.time', return_value=self.now)
        self.time = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.database = CacheDatabase(self.path)
        self.addCleanup(self.database.close)
        self.spend = FlightAwareUsage(self.database, 'test-key')
        refresh = patch.object(self.spend, 'refresh')
        refresh.start()
        self.addCleanup(refresh.stop)
        self.directory = OperatorDirectory(self.database, ApiTransport(self.database, flightaware_usage=self.spend),
                                           flightaware_token='test-key')
        self.verify_account()

    def verify_account(self):
        now = self.time.return_value
        with self.database._connection as db:
            db.execute('''INSERT OR REPLACE INTO flightaware_spend_usage
                (token_hash, checked_at, day_start, month_start, day_cost, month_cost)
                VALUES (?, ?, ?, ?, 0, 0)''', (self.spend.key, now, *period_starts(now)))

    def test_daily_cap_counts_requests_across_operators_and_reopens_next_day(self):
        codes = ['ZQA', 'ZQB', 'ZQC', 'ZQD', 'ZQE', 'ZQF']

        def response(request, **_):
            code = request.full_url.rsplit('/', 1)[-1]
            return StringIO(json.dumps({'icao': code, 'name': f'Example {code}', 'shortname': code}))

        with patch('feederboard.core.providers.urlopen', side_effect=response) as network:
            for code in codes[:5]:
                self.assertEqual(self.directory.refresh(code), f'Example {code}')
            self.assertIsNone(self.directory.refresh(codes[0]))
            self.assertIsNone(self.directory.refresh(codes[-1]))
            self.assertEqual(network.call_count, 5)
            self.time.return_value += 86400
            self.verify_account()
            self.assertEqual(self.directory.refresh(codes[-1]), f'Example {codes[-1]}')
        with closing(CacheDatabase(self.path)) as reopened:
            self.assertEqual(reopened.get_operator(codes[0]).name, 'Example ZQA')
        self.assertEqual(self.database.usage()[0]['endpoint'], 'operators')
        with self.database._connection as db:
            cost = db.execute('SELECT SUM(cost) FROM flightaware_spend_reservations').fetchone()[0]
        self.assertEqual(cost, 6 * 15_000)

    def test_operator_cost_uses_shared_financial_limit(self):
        self.spend.daily_limit = 10_000  # Enough for a flight lookup, below the operator price.
        with patch('feederboard.core.providers.urlopen') as network:
            self.assertIsNone(self.directory.refresh('ZQA'))
            network.assert_not_called()
        self.assertEqual(self.database.usage()[0]['requests'], 0)

    def test_prefers_airframes_then_fr24_then_flightaware(self):
        airframes = Airframes('test-airframes', lambda: True)
        directory = OperatorDirectory(self.database, self.directory.transport, airframes=airframes,
                                      fr24_token='test-fr24', flightaware_token='test-key')

        with patch('feederboard.core.airframes.urlopen',
                   return_value=StringIO('{"icao":"ZQA","name":"Airframes Name"}')) as airframes_call, \
                patch('feederboard.core.providers.urlopen') as paid_call:
            self.assertEqual(directory.refresh('ZQA'), 'Airframes Name')
            self.assertTrue(airframes_call.call_args.args[0].full_url.endswith('/airlines/icao/ZQA'))
            paid_call.assert_not_called()

        with patch('feederboard.core.airframes.urlopen', side_effect=[StringIO(''), StringIO('')]) as airframes_call, \
                patch('feederboard.core.providers.urlopen', side_effect=[
                    StringIO('{"icao":"ZQB","name":"FR24 Name"}'),
                    HTTPError('https://example.invalid', 404, 'Missing', {}, None),
                    StringIO('{"icao":"ZQC","name":"FlightAware Name"}'),
                ]) as paid_call:
            self.assertEqual(directory.refresh('ZQB'), 'FR24 Name')
            self.assertEqual(directory.refresh('ZQC'), 'FlightAware Name')
            self.assertEqual(airframes_call.call_count, 2)
            self.assertEqual([call.args[0].full_url for call in paid_call.call_args_list], [
                'https://fr24api.flightradar24.com/api/static/airlines/ZQB/light',
                'https://fr24api.flightradar24.com/api/static/airlines/ZQC/light',
                'https://aeroapi.flightaware.com/aeroapi/operators/ZQC',
            ])
        self.time.return_value += FR24_OPERATOR_LIFETIME_SECONDS
        self.assertIsNone(self.database.get_operator('ZQB').name)
        self.database.prune_operator_names(self.time.return_value)
        stored = self.database._connection.execute('SELECT icao,name,source FROM operator_metadata ORDER BY icao')
        self.assertEqual(stored.fetchall(), [('ZQA', 'Airframes Name', 'airframes'), ('ZQB', None, None),
                                             ('ZQC', 'FlightAware Name', 'flightaware')])

    def test_paid_requests_share_cap_and_fr24_respects_credit_gate(self):
        credit_usage = Mock()
        credit_usage.allowed.return_value = False
        credit_usage.snapshot.return_value = {'error': 'FR24 quota reached'}
        transport = ApiTransport(self.database, credit_usage=credit_usage, flightaware_usage=self.spend)
        directory = OperatorDirectory(self.database, transport, fr24_token='test-fr24', flightaware_token='test-key')

        def missing(request, **_):
            raise HTTPError(request.full_url, 404, 'Missing', {}, None)

        with patch('feederboard.core.providers.urlopen', side_effect=missing) as network:
            directory.refresh('ZQA')
            self.assertTrue(network.call_args.args[0].full_url.startswith('https://aeroapi.flightaware.com/'))
            self.assertEqual(self.database.get_operator('ZQA').retry_at, self.now + FAILURE_RETRY_SECONDS)
            credit_usage.allowed.return_value = True
            for code in ('ZQB', 'ZQC', 'ZQD'):
                directory.refresh(code)
            self.assertEqual(network.call_count, 5)
            self.assertEqual(self.database.get_operator('ZQB').retry_at, self.now + MISS_LIFETIME_SECONDS)
            self.assertEqual(self.database.get_operator('ZQD').retry_at, self.now + FAILURE_RETRY_SECONDS)
        self.assertEqual({entry['provider']: entry['requests'] for entry in self.database.usage()},
                         {'flightradar24': 2, 'flightaware': 3})

    def test_airframes_rate_limit_pauses_operator_calls(self):
        airframes = Airframes('test-airframes', lambda: True)
        with patch('feederboard.core.airframes.time.monotonic', return_value=50) as clock, \
                patch('feederboard.core.airframes.urlopen', side_effect=[
                    HTTPError('https://example.invalid', 429, 'Rate limit', {'Retry-After': '90'}, None),
                    StringIO('{"icao":"ZQB","name":"Airframes Name"}'),
                ]) as network:
            self.assertEqual(airframes.operator('ZQA'), (None, 429))
            self.assertEqual(airframes.operator('ZQB'), (None, None))
            network.assert_called_once()
            clock.return_value += 90
            data, status = airframes.operator('ZQB')
            self.assertEqual((data['name'], status), ('Airframes Name', 200))

    def test_lease_miss_and_transient_retry_are_persisted(self):
        with closing(CacheDatabase(self.path)) as other:
            self.assertTrue(other.claim_operator_lookup('ZQA', self.now, self.now + 60))
            with patch('feederboard.core.providers.urlopen') as network:
                self.assertIsNone(self.directory.refresh('ZQA'))
                network.assert_not_called()
            other.finish_operator_lookup('ZQA', self.now + 60, self.now + NAME_LIFETIME_SECONDS,
                                         name='Example Charter', checked_at=self.now)
        self.time.return_value += NAME_LIFETIME_SECONDS
        self.verify_account()
        with patch('feederboard.core.providers.urlopen',
                   return_value=StringIO('{"icao":"ZQB","name":"Wrong Operator"}')):
            self.assertIsNone(self.directory.refresh('ZQA'))
        self.assertEqual(self.database.get_operator('ZQA').name, 'Example Charter')
        self.assertEqual(self.database.get_operator('ZQA').retry_at, self.time.return_value + FAILURE_RETRY_SECONDS)
        with patch('feederboard.core.providers.urlopen',
                   side_effect=HTTPError('https://example.invalid', 404, 'Missing', {}, None)):
            self.assertIsNone(self.directory.refresh('ZQC'))
        missed = self.database.get_operator('ZQC')
        self.assertIsNone(missed.name)
        self.assertEqual(missed.retry_at, self.time.return_value + MISS_LIFETIME_SECONDS)

    def test_known_carriers_tail_numbers_and_military_skip_discovery(self):
        for callsign, carrier in [('AAL123', 'AAL'), ('N123AB', ''), ('RCH110', 'RCH'), (None, 'ZQA')]:
            with self.subTest(callsign=callsign):
                aircraft = Aircraft('ABC123', utcnow(), callsign=callsign)
                self.assertIsNone(unnamed_operator_code(aircraft, FlightMetadata(carrier)))

    def test_cached_name_reaches_both_displays_without_changing_flight_identity(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='ZQA5')
        metadata = FlightMetadata('ZQA', 'BOS', 'IAD', marketed_ident='ZQA5')
        with patch('feederboard.core.providers.urlopen',
                   return_value=StringIO('{"icao":"ZQA","name":"Example Charter"}')):
            self.directory.refresh('ZQA')
        config = AppConfig(cache_database_file=self.path, gathering_enabled=False)
        with FlightTrackingSession(config) as session:
            name = session.operator_name(aircraft, metadata)
            self.assertEqual(name, 'Example Charter')
            self.assertFalse(session.discover_operator_name(aircraft, metadata))
        frame = build_frame(aircraft, 15, marketing_carrier='ZQA', operator_name=name)
        self.assertEqual(frame.airline_name, 'EXAMPLE CHARTER')
        self.assertEqual(frame.aircraft.callsign, 'ZQA5')
        snapshot = flight_snapshot(aircraft, metadata, 15, 90, False, config, operator_name=name)
        self.assertEqual(snapshot['airline'], 'Example Charter')

    def test_manual_selection_learns_name_even_for_complete_cached_route(self):
        config = AppConfig(cache_database_file=self.path, operator_name_lookups=True,
                           airframes_api_key='test-airframes', flightaware_enabled=False, flightradar_enabled=False)
        stored = Event()
        finish = CacheDatabase.finish_operator_lookup

        def finish_and_signal(database, *args, **kwargs):
            finish(database, *args, **kwargs)
            stored.set()

        with patch('feederboard.core.runtime.receive_forever'), \
                patch.object(CacheDatabase, 'finish_operator_lookup', finish_and_signal), \
                patch.object(Airframes, 'snapshot', return_value={}), \
                patch.object(Airframes, 'operator', return_value=(
                    {'icao': 'ZQA', 'name': 'Example Charter'}, 200)) as lookup, \
                FlightTrackingSession(config) as session:
            aircraft = Aircraft('ABC123', utcnow(), callsign='ZQA5', latitude=0.1, longitude=0)
            session.tracker.update(aircraft)
            self.database.put_flight('ZQA5', FlightMetadata('ZQA', 'BOS', 'IAD'), self.now + 600)
            self.assertTrue(session.refresh_selected(aircraft.hex_id))
            self.assertTrue(stored.wait(3))
            self.assertFalse(session.refresh_selected(aircraft.hex_id))
            self.assertIsNone(session._selected_loader)
            metadata = session.metadata(aircraft)
            self.assertEqual((metadata.origin, metadata.destination), ('BOS', 'IAD'))
            self.assertEqual(session.operator_name(aircraft, metadata), 'Example Charter')
            lookup.assert_called_once_with('ZQA')
