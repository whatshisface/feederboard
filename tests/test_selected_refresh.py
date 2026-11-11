"""Explicit selection can refresh missing FR24 routes without bypassing other policy."""
from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from feederboard.core import Aircraft, AppConfig, FlightTrackingSession, utcnow
from feederboard.core.enrichment import MetadataLoader
from feederboard.core.marketing import SelectedFlightResolver
from feederboard.core.models import FlightMetadata


class SelectedRefreshTests(unittest.TestCase):
    def resolver(self, **options):
        settings = dict(flightradar_api_key='fr24-test', flightaware_api_key='fa-test',
                        cache_database_path=':memory:', legacy_metadata_path=None,
                        legacy_airport_path=None, api_hourly_limit=1, api_daily_limit=1,
                        check_credit_usage=True)
        settings.update(options)
        resolver = SelectedFlightResolver(**settings)
        self.addCleanup(resolver.close)
        return resolver

    def reply(self, **overrides):
        row = dict(hex='ABC123', flight='AA123', callsign='AAL123', type='B738',
                   reg='N123AA', orig_icao='KDCA', dest_icao='KJFK', fr24_id='new-leg')
        row.update(overrides)
        return StringIO(json.dumps(dict(data=[row])))

    def test_complete_unexpired_metadata_uses_cache_without_usage_checks(self):
        resolver = self.resolver()
        cached = FlightMetadata('AAL', 'DCA', 'JFK', marketed_ident='AAL123')
        resolver._database.put_flight('AAL123', cached, time.time() + 3600)
        with patch('feederboard.core.providers.urlopen') as network, \
                patch('feederboard.core.credit_usage.urlopen') as usage:
            self.assertTrue(resolver.metadata_current('AAL123'))
            self.assertEqual(resolver.resolve('AAL123', 'AAL', 'ABC123'), cached)
        network.assert_not_called()
        usage.assert_not_called()
        self.assertIsNone(resolver._credit_usage)
        self.assertIsNone(resolver._flightaware_usage)

    def test_exhausted_result_budget_does_not_block_explicit_lookup_but_is_accounted(self):
        resolver = self.resolver(flight_cache_seconds=600)
        db = resolver._database
        now = time.time()
        reserved = db.reserve_request('flightradar24', 'flights', 1, 1, now)
        db.record_response('flightradar24', 'flights', True, int(now // 3600), 1, reserved)
        self.assertEqual(db.reserve_request('flightradar24', 'flights', 1, 1, now), 0)
        with patch('feederboard.core.providers.urlopen', return_value=self.reply()) as network, \
                patch('feederboard.core.credit_usage.urlopen') as usage, \
                patch.object(resolver._providers, 'flightaware') as fallback:
            refreshed = resolver.resolve('AAL123', 'AAL', 'ABC123')
        self.assertEqual((refreshed.origin, refreshed.destination), ('DCA', 'JFK'))
        self.assertTrue(resolver.last_lookup_success)
        self.assertEqual(network.call_count, 1)
        self.assertIn('flight-summary/light?', network.call_args.args[0].full_url)
        usage.assert_not_called()
        fallback.assert_not_called()
        counts = db.usage()[0]
        self.assertEqual((counts['requests'], counts['results'], counts['reserved']), (2, 2, 0))
        expiry = db._connection.execute('SELECT expires_at FROM flight_metadata WHERE callsign=?', ('AAL123',)).fetchone()[0]
        self.assertAlmostEqual(expiry, now + 600, delta=2)
        self.assertEqual(db.get_aircraft('ABC123'), ('B738', 'N123AA'))

    def test_expired_metadata_is_refetched(self):
        resolver = self.resolver()
        resolver._database.put_flight('AAL123', FlightMetadata('AAL', 'JFK', 'LHR'), time.time() - 1)
        self.assertFalse(resolver.metadata_current('AAL123'))
        with patch('feederboard.core.providers.urlopen', return_value=self.reply()) as network:
            refreshed = resolver.resolve('AAL123', 'AAL', 'ABC123')
        self.assertEqual(refreshed.destination, 'JFK')
        network.assert_called_once()

    def test_partial_tap_bypasses_hourly_refresh_cooldown_and_preserves_identity_expiry(self):
        resolver = self.resolver()
        cached = FlightMetadata('DAL', 'DCA', None, 'E75L', flight_id='old-leg',
                                marketed_ident='DAL456', identity_basis='codeshare', codeshares=('AAL123',))
        expiry = time.time() + 3600
        resolver._database.put_flight('AAL123', cached, expiry, route_retry_after=time.time() + 3600)
        with patch('feederboard.core.providers.urlopen', return_value=self.reply()):
            refreshed = resolver.resolve('AAL123', 'AAL', 'ABC123')
        self.assertEqual(refreshed, replace(cached, destination='JFK'))
        after = resolver._database._connection.execute('SELECT expires_at FROM flight_metadata WHERE callsign=?', ('AAL123',)).fetchone()[0]
        self.assertEqual(after, expiry)

    def test_partial_conflict_and_failed_lookup_keep_cached_data_without_fallback(self):
        for reply in (dict(orig_icao='KIAD'), OSError('offline')):
            with self.subTest(reply=type(reply).__name__):
                resolver = self.resolver()
                cached = FlightMetadata('AAL', 'DCA')
                resolver._database.put_flight('AAL123', cached, time.time() + 3600)
                effect = reply if isinstance(reply, OSError) else None
                with patch('feederboard.core.providers.urlopen', side_effect=effect,
                           return_value=self.reply(**reply) if isinstance(reply, dict) else None), \
                        patch.object(resolver._providers, 'flightaware') as fallback:
                    refreshed = resolver.resolve('AAL123', 'AAL', 'ABC123')
                self.assertEqual(refreshed, cached)
                fallback.assert_not_called()
                self.assertFalse(resolver.last_lookup_success)

    def test_fr24_disabled_does_not_use_flightaware(self):
        resolver = self.resolver(flightradar_enabled=False)
        with patch('feederboard.core.providers.urlopen') as network:
            resolver.resolve('AAL123', 'AAL', 'ABC123')
        network.assert_not_called()

    def test_http_errors_and_aircraft_identity_checks_remain_effective(self):
        resolver = self.resolver()
        with patch('feederboard.core.providers.urlopen', side_effect=HTTPError('https://example.test', 429, 'limited', {}, None)):
            self.assertEqual(resolver.resolve('AAL123', 'AAL', 'ABC123'), FlightMetadata('AAL'))
        self.assertEqual(resolver.last_error, 'flightradar24: HTTP 429')
        self.assertEqual(resolver._database.usage()[0]['errors'], 1)
        with patch('feederboard.core.providers.urlopen', side_effect=lambda *a, **k:self.reply(hex='DEF456')) as network:
            resolver.resolve('AAL123', 'AAL', 'ABC123')
        self.assertEqual(network.call_count, 2)  # Existing one-record then bounded expansion matching.
        self.assertIsNone(resolver._database.get_flight('AAL123'))
        self.assertIsNone(resolver._database.get_aircraft('ABC123'))

    def session_context(self, directory, **overrides):
        values = dict(cache_database_file=str(Path(directory) / 'cache.sqlite3'), status_file='',
                      flightradar_api_key='fr24-test', flightaware_enabled=False,
                      api_hourly_limit=1, api_daily_limit=1)
        values.update(overrides)
        config = AppConfig(**values)
        stack = ExitStack()
        normal = Mock()
        normal.drain.return_value = []
        normal.snapshot.return_value = dict(alive=False, pending=0)
        def worker(factory, **options):
            return normal if options.get('maintenance') else MetadataLoader(factory, **options)
        stack.enter_context(patch('feederboard.core.runtime.MetadataLoader', side_effect=worker))
        stack.enter_context(patch('feederboard.core.runtime.receive_forever',
                                  side_effect=lambda tracker, host, port, stop, *_: stop.wait(3)))
        stack.enter_context(patch('feederboard.core.runtime.replay_forever',
                                  side_effect=lambda tracker, path, stop, *_, **kwargs: stop.wait(3)))
        session = stack.enter_context(FlightTrackingSession(config))
        return stack, session

    def test_session_lazy_worker_deduplicates_taps_updates_shared_cache_and_closes(self):
        with TemporaryDirectory() as directory:
            stack, session = self.session_context(directory)
            with stack:
                self.assertIsNone(session._selected_loader)
                session.tracker.update(Aircraft('ABC123', utcnow(), callsign='AAL123', latitude=39, longitude=-77))
                session.resolver._database.put_flight('AAL123', FlightMetadata('AAL', 'DCA', 'JFK'), time.time() + 60)
                self.assertFalse(session.refresh_selected('ABC123'))
                self.assertIsNone(session._selected_loader)
                session.resolver._database._connection.execute('DELETE FROM flight_metadata')
                session.resolver._database._connection.commit()
                with patch('feederboard.core.providers.urlopen', side_effect=lambda *a, **k:self.reply()) as network, \
                        patch('feederboard.core.credit_usage.urlopen') as usage:
                    self.assertTrue(session.refresh_selected('abc123'))
                    self.assertFalse(session.refresh_selected('ABC123'))
                    deadline = time.monotonic() + 3
                    changed = False
                    while time.monotonic() < deadline:
                        changed = session.poll() or changed
                        if session.resolver.metadata_current('AAL123') and not session._selected_loader.has_pending():
                            break
                        time.sleep(.01)
                    self.assertTrue(session.resolver.metadata_current('AAL123'))
                    self.assertTrue(changed or session.poll())
                    self.assertFalse(session.refresh_selected('ABC123'))
                    self.assertEqual(network.call_count, 1)
                    usage.assert_not_called()
            self.assertFalse(session._selected_loader.snapshot()['alive'])
            self.assertFalse(session.refresh_selected('ABC123'))

    def test_session_provider_replay_gathering_screen_staleness_and_shutdown_gates(self):
        cases = [dict(flightradar_enabled=False), dict(flightradar_api_key=''),
                 dict(replay='examples/demo.sbs'), dict(gathering_enabled=False), dict(screen_enabled=False)]
        for options in cases:
            with self.subTest(options=options), TemporaryDirectory() as directory:
                stack, session = self.session_context(directory, **options)
                with stack, patch('feederboard.core.providers.urlopen') as network:
                    session.tracker.update(Aircraft('ABC123', utcnow(), callsign='AAL123', latitude=39, longitude=-77))
                    self.assertFalse(session.refresh_selected('ABC123'))
                    self.assertIsNone(session._selected_loader)
                    network.assert_not_called()
        with TemporaryDirectory() as directory:
            stack, session = self.session_context(directory)
            with stack:
                session.tracker.update(Aircraft('ABC123', utcnow()-timedelta(seconds=61), callsign='AAL123', latitude=39, longitude=-77))
                self.assertFalse(session.refresh_selected('ABC123'))
                self.assertFalse(session.refresh_selected('not-hex'))
                session.tracker.update(Aircraft('ABC123', utcnow(), callsign='AAL123', latitude=39, longitude=-77))
                session.shutdown.set()
                self.assertFalse(session.refresh_selected('ABC123'))
                self.assertIsNone(session._selected_loader)


if __name__ == '__main__':
    unittest.main()
