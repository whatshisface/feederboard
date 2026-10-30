"""Incomplete routes refresh without invalidating rich, long-lived cache data."""
from contextlib import ExitStack
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from feederboard.core.cache import CacheDatabase
from feederboard.core.marketing import INCOMPLETE_ROUTE_RETRY_SECONDS, MarketingCarrierResolver
from feederboard.core.models import FlightMetadata


class RouteRefreshTests(unittest.TestCase):
    def resolver(self, path=':memory:', **options):
        resolver = MarketingCarrierResolver(
            'fr24-token', cache_database_path=path,
            legacy_metadata_path=None, legacy_airport_path=None, **options)
        self.addCleanup(resolver.close)
        return resolver

    def saved(self, resolver):
        connection = resolver._database._connection
        columns = [row[1] for row in connection.execute('PRAGMA table_info(flight_metadata)')]
        row = connection.execute('SELECT * FROM flight_metadata WHERE callsign = ?', ('UAL8183',)).fetchone()
        return dict(zip(columns, row))

    def test_refresh_fills_missing_endpoints_and_preserves_every_other_field(self):
        for origin, destination in [('IAH', None), (None, 'IAD'), (None, None), (' ', '')]:
            with self.subTest(origin=origin, destination=destination):
                resolver = self.resolver()
                cached = FlightMetadata('UAL', origin, destination, 'A319', flight_id='old-leg',
                                        source='flightradar24', marketed_ident='UAL8183',
                                        identity_basis='commercial_number', codeshares=('ACA123',))
                resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
                before = self.saved(resolver)
                fresh = FlightMetadata('ACA', 'KIAH', 'KIAD', 'A320', flight_id='new-leg',
                                       source='flightradar24', marketed_ident='ACA123', hex_id='ABC123')
                with patch.object(resolver._providers, 'flightradar', return_value=fresh) as lookup:
                    repaired = resolver.resolve('UAL8183', 'UAL', 'ABC123')
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL', 'ABC123'), repaired)
                    lookup.assert_called_once_with('UAL8183', 'UAL', 'ABC123', registration=None)
                self.assertEqual(repaired, replace(cached, origin='IAH', destination='IAD'))
                after = self.saved(resolver)
                for field in before.keys() - {'origin', 'destination', 'route_retry_after'}:
                    self.assertEqual(after[field], before[field], field)

    def test_failed_or_still_partial_results_are_throttled_but_eventually_retry(self):
        for result in [None, FlightMetadata('UAL', 'IAH'), FlightMetadata('UAL', 'IAH', 'IAD', hex_id='WRONG')]:
            with self.subTest(result=result):
                resolver = self.resolver()
                cached = FlightMetadata('UAL', 'IAH', aircraft_type='A319', marketed_ident='UAL8183')
                resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
                now = time.time()
                before = self.saved(resolver)
                with patch('feederboard.core.marketing.time.time', return_value=now), \
                     patch.object(resolver._providers, 'flightradar', return_value=result) as lookup:
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL', 'ABC123'), cached)
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL', 'DIFFERENT'), cached)
                    self.assertEqual(lookup.call_count, 1)
                after = self.saved(resolver)
                self.assertEqual(after['route_retry_after'], now + INCOMPLETE_ROUTE_RETRY_SECONDS)
                for field in before.keys() - {'route_retry_after'}:
                    self.assertEqual(before[field], after[field], field)
                with patch('feederboard.core.marketing.time.time', return_value=now + INCOMPLETE_ROUTE_RETRY_SECONDS), \
                     patch.object(resolver._providers, 'flightradar', return_value=FlightMetadata('UAL', 'IAH', 'IAD')) as lookup:
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL').destination, 'IAD')
                    lookup.assert_called_once()

    def test_cache_reads_and_disabled_providers_do_not_claim_refresh(self):
        for disabled in [False, True]:
            with self.subTest(disabled=disabled):
                resolver = self.resolver(flightradar_enabled=not disabled)
                cached = FlightMetadata('UAL', 'IAH')
                resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
                with patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(resolver.cached_or_fallback('UAL8183', 'UAL'), cached)
                    if disabled:
                        self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
                    network.assert_not_called()
                self.assertEqual(self.saved(resolver)['route_retry_after'], 0)

    def test_complete_route_does_not_refresh_missing_type_or_commercial_ident(self):
        resolver = self.resolver()
        cached = FlightMetadata('UAL', 'IAH', 'IAD')
        resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
        with patch.object(resolver._providers, 'flightradar') as lookup:
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
            lookup.assert_not_called()

    def test_new_partial_result_does_not_trigger_immediate_second_paid_lookup(self):
        resolver = self.resolver()
        partial = FlightMetadata('UAL', 'IAH', aircraft_type='A319')
        now = time.time()
        with patch('feederboard.core.marketing.time.time', return_value=now), \
             patch.object(resolver._providers, 'flightradar', return_value=partial) as lookup:
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), partial)
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), partial)
            lookup.assert_called_once()
        self.assertEqual(self.saved(resolver)['route_retry_after'], now + INCOMPLETE_ROUTE_RETRY_SECONDS)

    def test_cooldown_survives_worker_failure_and_resolver_restart(self):
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'cache.sqlite3')
            first = MarketingCarrierResolver('fr24-token', cache_database_path=path,
                                            legacy_metadata_path=None, legacy_airport_path=None)
            with ExitStack() as cleanup:
                cleanup.callback(first.close)
                first._database.put_flight('UAL8183', FlightMetadata('UAL', 'IAH'), time.time() + 86400)
                with patch.object(first._providers, 'flightradar', side_effect=RuntimeError('worker failed')):
                    with self.assertRaises(RuntimeError):
                        first.resolve('UAL8183', 'UAL')
            with ExitStack() as cleanup:
                reloaded = MarketingCarrierResolver('fr24-token', cache_database_path=path,
                                                   legacy_metadata_path=None, legacy_airport_path=None)
                cleanup.callback(reloaded.close)
                with patch.object(reloaded._providers, 'flightradar') as lookup:
                    self.assertEqual(reloaded.resolve('UAL8183', 'UAL'), FlightMetadata('UAL', 'IAH'))
                    lookup.assert_not_called()

    def test_refresh_reuses_existing_flightaware_fallback_on_no_fr24_match(self):
        resolver = self.resolver(flightaware_api_key='fa-token')
        resolver._database.put_flight('UAL8183', FlightMetadata('UAL', 'IAH'), time.time() + 86400)
        with patch.object(resolver._providers, 'flightradar', return_value=None), \
             patch.object(resolver._providers, 'flightaware', return_value=FlightMetadata('UAL', 'IAH', 'IAD')) as fallback:
            self.assertEqual(resolver.resolve('UAL8183', 'UAL').destination, 'IAD')
            fallback.assert_called_once_with('UAL8183', 'UAL')
        self.assertEqual(resolver.fallbacks, 1)

    def test_partial_fr24_refresh_does_not_amplify_calls_to_flightaware(self):
        resolver = self.resolver(flightaware_api_key='fa-token')
        resolver._database.put_flight('UAL8183', FlightMetadata('UAL', 'IAH'), time.time() + 86400)
        with patch.object(resolver._providers, 'flightradar', return_value=FlightMetadata('UAL', 'IAH')), \
             patch.object(resolver._providers, 'flightaware') as fallback:
            self.assertIsNone(resolver.resolve('UAL8183', 'UAL').destination)
            fallback.assert_not_called()

    def test_conflicting_route_is_not_combined_with_cached_endpoint(self):
        resolver = self.resolver()
        cached = FlightMetadata('UAL', 'IAH')
        resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
        with patch.object(resolver._providers, 'flightradar', return_value=FlightMetadata('UAL', 'DCA', 'IAD')):
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)

    def test_real_provider_path_repairs_ual8183_with_one_summary_request(self):
        resolver = self.resolver()
        resolver._database.put_flight('UAL8183', FlightMetadata('UAL', 'IAH'), time.time() + 86400)
        payload = {'data': [{'flight': 'UA8183', 'orig_icao': 'KIAH', 'dest_icao': 'KIAD',
                             'hex': 'ABC123', 'flight_ended': False}]}
        with patch('feederboard.core.providers.urlopen', return_value=StringIO(json.dumps(payload))) as network:
            self.assertEqual(resolver.resolve('UAL8183', 'UAL', 'ABC123').destination, 'IAD')
            network.assert_called_once()
        self.assertEqual(resolver.usage()[0]['requests'], 1)

    def test_pause_and_budget_denial_keep_partial_cache_without_network_calls(self):
        for paused in [False, True]:
            with self.subTest(paused=paused):
                resolver = self.resolver(api_daily_limit=1, request_allowed=lambda: not paused)
                cached = FlightMetadata('UAL', 'IAH', aircraft_type='A319')
                resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
                if not paused:
                    hour = int(time.time() // 3600)
                    resolver._database.reserve_request('flightradar24', 'flights', 0, 1)
                    resolver._database.record_response('flightradar24', 'flights', True, hour, 1, 1)
                with patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
                    network.assert_not_called()
                self.assertEqual(resolver._database.get_flight('UAL8183'), cached)

    def test_atomic_claim_and_generation_guard_across_connections(self):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            path = str(Path(directory) / 'cache.sqlite3')
            first = CacheDatabase(path, None, None)
            cleanup.callback(first.close)
            second = CacheDatabase(path, None, None)
            cleanup.callback(second.close)
            expiry = time.time() + 86400
            first.put_flight('UAL8183', FlightMetadata('UAL', 'IAH'), expiry)
            self.assertEqual(first.claim_route_refresh('UAL8183', 3600), expiry)
            self.assertIsNone(second.claim_route_refresh('UAL8183', 3600))
            # A stale in-flight refresh must not modify a replacement cache row.
            newer = FlightMetadata('UAL', 'DCA')
            second.put_flight('UAL8183', newer, expiry + 1)
            first.fill_missing_route('UAL8183', FlightMetadata('UAL', 'IAH', 'IAD'), expiry)
            self.assertEqual(second.get_flight('UAL8183'), newer)
