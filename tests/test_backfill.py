"""Explicit identity repair must not renew caches or add recurring API work."""
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from feederboard.core.backfill import candidates, main, run_backfill
from feederboard.core.cache import CacheDatabase
from feederboard.core.config import AppConfig
from feederboard.led.display import build_frame, draw_matrix, flight_list_values
from feederboard.core.identity import marketing_icao
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.presentation import passenger_ident, flight_summary
from feederboard.core.providers import ApiTransport, AirportCodeResolver, FlightProviders, metadata_from_response, metadata_from_flightradar_response
from feederboard.core.selection import FilteredTracker
from feederboard.core.tracker import AircraftTracker


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = str(Path(self.folder.name) / 'cache.db')
        self.db = CacheDatabase(self.path, None, None)
        self.addCleanup(self.db.close)
        self.expires = time.time() + 86400
        self.original = FlightMetadata('ACA', 'IAD', 'YTZ', 'DH8D', flight_id='old-leg',
                                       source='flightaware', codeshares=('UAL8503',))
        self.db.put_flight('JZA539', self.original, self.expires)
        self.transport = ApiTransport(self.db)
        self.providers = FlightProviders('fake-token', 'must-not-use',
                                         AirportCodeResolver('fake-token', self.db), self.transport)

    def response(self, flights):
        response = Mock()
        response.__enter__ = Mock(return_value=io.StringIO(json.dumps({'data': flights})))
        response.__exit__ = Mock(return_value=False)
        return response

    def test_jazz_selects_air_canada_codeshare_without_using_operating_digits(self):
        self.assertEqual(marketing_icao('JZA'), 'ACA')
        metadata = metadata_from_response({'flights': [{
            'ident_icao': 'JZA539', 'codeshares': ['UAL8503', 'ACA8539'],
        }]}, 'ACA', 'JZA')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident), ('ACA', 'ACA8539'))
        aircraft = Aircraft('ABC123', utcnow(), callsign='JZA539')
        self.assertEqual(passenger_ident(aircraft, metadata), 'AC8539')
        self.assertEqual(flight_list_values(aircraft, 4, metadata)[0], 'AC8539')
        actual = draw_matrix(build_frame(aircraft, 4, marketing_carrier='ACA', marketed_ident=metadata.marketed_ident))
        expected = draw_matrix(build_frame(Aircraft('ABC123', utcnow(), callsign='ACA8539'), 4, marketing_carrier='ACA'))
        self.assertEqual(actual.pixels, expected.pixels)
        self.assertEqual(passenger_ident(aircraft, FlightMetadata('ACA')), 'AC539')

    def test_jazz_charter_number_remains_jazz_when_provider_identifies_it(self):
        metadata = metadata_from_flightradar_response({'data': [{'flight': 'QK539', 'painted_as': 'JZA'}]}, 'ACA')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident), ('JZA', 'JZA539'))
        self.assertEqual(passenger_ident(Aircraft('ABC123', utcnow(), callsign='JZA539'), metadata), 'QK539')

    def test_backfill_changes_only_identity_and_runs_at_most_once_for_this_entry(self):
        rows = candidates(self.path)
        # Changes to route/type and provider ID in the latest summary must not
        # replace the long-lived record or teach an unrelated aircraft identity.
        with patch('feederboard.core.providers.urlopen', return_value=self.response([{
            'callsign': 'JZA539', 'flight': 'AC8539', 'painted_as': 'ACA',
            'orig_icao': 'ZZZZ', 'dest_icao': 'YYYY', 'type': 'CRJ9',
            'hex': 'DEF456', 'reg': 'C-TEST', 'fr24_id': 'new-leg', 'flight_ended': True,
        }])) as network:
            report = run_backfill(self.db, rows, self.providers, self.transport)
            self.assertEqual((report['requests'], report['updated']), (1, 1))
            network.assert_called_once()
            request = network.call_args.args[0]
            self.assertIn('callsigns=JZA539', request.full_url)
            self.assertIn('limit=1', request.full_url)
            self.assertNotIn('registrations', request.full_url)
        metadata = self.db.get_flight('JZA539')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident), ('ACA', 'ACA8539'))
        for field in ('origin', 'destination', 'aircraft_type', 'flight_id', 'source', 'registration', 'hex_id'):
            self.assertEqual(getattr(metadata, field), getattr(self.original, field))
        self.assertEqual(metadata.codeshares, ('UAL8503',))
        self.assertEqual(self.db._connection.execute('SELECT expires_at FROM flight_metadata').fetchone()[0], self.expires)
        self.assertIsNone(self.db.get_aircraft('DEF456'))
        aircraft = Aircraft('ABC123', utcnow(), callsign='JZA539', latitude=1, longitude=1)
        self.assertEqual(flight_summary(aircraft, metadata)['flight'], 'AC8539')
        tracker = AircraftTracker()
        tracker.update(aircraft)
        self.assertEqual(FilteredTracker(tracker, AppConfig(pin='AC8539'), lambda _: metadata).pinned().hex_id, 'ABC123')
        with patch('feederboard.core.providers.urlopen') as network:
            self.assertEqual(candidates(self.path), [])
            self.assertEqual(run_backfill(self.db, rows, self.providers, self.transport)['requests'], 0)
            network.assert_not_called()

    def test_missing_number_is_not_retried_and_other_airlines_and_expired_entries_are_excluded(self):
        self.db.put_flight('RPA123', FlightMetadata('DAL'), self.expires)
        self.db.put_flight('JZA616', FlightMetadata('ACA', marketed_ident='ACA8616'), self.expires)
        self.db.put_flight('JZA999', FlightMetadata('ACA'), time.time() - 1)
        self.assertEqual(candidates(self.path), [('JZA539', self.expires)])
        with patch('feederboard.core.providers.urlopen', return_value=self.response([{'callsign': 'JZA539', 'painted_as': 'ACA'}])):
            report = run_backfill(self.db, candidates(self.path), self.providers, self.transport)
        self.assertEqual((report['updated'], report['no_number'], report['requests']), (0, 1, 1))
        self.assertEqual(self.db.get_flight('JZA539'), self.original)
        self.assertEqual(candidates(self.path), [])
        # Attempts survive restart, but do not block a newly refreshed generation.
        with closing(CacheDatabase(self.path, None, None)) as other:
            self.assertFalse(other.claim_identity_backfill('JZA539', self.expires))
            other.put_flight('JZA539', self.original, self.expires + 1)
            self.assertEqual(candidates(self.path), [('JZA539', self.expires + 1)])

    def test_concurrent_refresh_or_another_backfill_does_not_get_overwritten(self):
        self.db.prepare_identity_backfill()
        with closing(CacheDatabase(self.path, None, None)) as other:
            self.assertTrue(self.db.claim_identity_backfill('JZA539', self.expires))
            self.assertFalse(other.claim_identity_backfill('JZA539', self.expires))
            fresh = FlightMetadata('ACA', 'NEW', 'LGA', marketed_ident='ACA8999')
            other.put_flight('JZA539', fresh, self.expires + 100)
            update = FlightMetadata('ACA', marketed_ident='ACA8539')
            self.assertFalse(self.db.finish_identity_backfill('JZA539', self.expires, 'updated', update))
            self.assertEqual(self.db.get_flight('JZA539'), fresh)

    def test_transport_failure_stops_batch_and_does_not_retry_that_entry(self):
        self.db.put_flight('JZA540', self.original, self.expires)
        with patch('feederboard.core.providers.urlopen', side_effect=OSError('secret-token')), \
             self.assertLogs('feederboard.core.providers', 'WARNING') as logs:
            report = run_backfill(self.db, candidates(self.path), self.providers, self.transport)
        self.assertEqual((report['requests'], report['errors']), (1, 1))
        self.assertNotIn('secret-token', json.dumps(report) + str(logs.output))
        self.assertEqual(candidates(self.path), [('JZA540', self.expires)])

    def test_denied_budget_does_not_spend_or_permanently_mark_the_entry(self):
        self.transport.hourly_limit = 1
        reserved = self.db.reserve_request('flightradar24', 'flights', 1, 0, time.time())
        self.assertEqual(reserved, 1)
        with patch('feederboard.core.providers.urlopen') as network:
            report = run_backfill(self.db, candidates(self.path), self.providers, self.transport)
            network.assert_not_called()
        self.assertEqual(report['requests'], 0)
        self.assertEqual(report['stopped_reason'], 'result budget reached')
        self.assertEqual(candidates(self.path), [('JZA539', self.expires)])

    def test_rate_limited_entry_requires_an_explicit_retry_and_cooldown(self):
        now = time.time()
        with patch('feederboard.core.providers.urlopen', side_effect=HTTPError('unused', 429, 'Rate limited', {}, None)), \
             self.assertLogs('feederboard.core.providers', 'WARNING'):
            report = run_backfill(self.db, candidates(self.path), self.providers, self.transport)
        self.assertEqual(report['stopped_reason'], 'flightradar24: HTTP 429')
        self.assertEqual(candidates(self.path), [])
        self.assertEqual(candidates(self.path, retry_rate_limited=True), [])
        self.assertFalse(self.db.claim_identity_backfill('JZA539', self.expires, retry_rate_limited=True))
        with patch('time.time', return_value=now + 61), \
             patch('feederboard.core.providers.urlopen', return_value=self.response([{'flight': 'AC8539'}])):
            self.assertEqual(candidates(self.path), [])
            report = run_backfill(self.db, candidates(self.path, retry_rate_limited=True),
                                  self.providers, self.transport, retry_rate_limited=True)
        self.assertEqual((report['requests'], report['updated']), (1, 1))

    def test_backfill_paces_requests_without_real_sleep(self):
        self.db.put_flight('JZA540', self.original, self.expires)
        clock, sleeps = [0.0], []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        with patch('feederboard.core.backfill.time.monotonic', side_effect=lambda: clock[0]), \
             patch('feederboard.core.backfill.time.sleep', side_effect=sleep), \
             patch('feederboard.core.providers.urlopen', side_effect=[self.response([{'flight': 'AC8539'}]),
                                                               self.response([{'flight': 'AC8540'}])]):
            report = run_backfill(self.db, candidates(self.path), self.providers, self.transport, interval_seconds=10)
        self.assertEqual(sleeps, [10])
        self.assertEqual(report['requests'], 2)
        self.assertEqual(report['updated'], 2)

    def test_preview_is_read_only_and_needs_no_key_and_rerun_with_no_candidates_is_free(self):
        config = Path(self.folder.name) / 'settings.json'
        config.write_text(json.dumps({'cache_database_file': self.path}))
        before = self.db._connection.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall()
        with patch('feederboard.core.providers.urlopen') as network, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(main(['--config', str(config)]), 0)
            self.assertEqual(json.loads(output.getvalue())['callsigns'], ['JZA539'])
            network.assert_not_called()
        self.assertEqual(self.db._connection.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall(), before)
        self.db.put_flight('JZA539', FlightMetadata('ACA', marketed_ident='ACA8539'), self.expires)
        with patch('feederboard.core.providers.urlopen') as network, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(main(['--config', str(config), '--apply']), 0)
            network.assert_not_called()
