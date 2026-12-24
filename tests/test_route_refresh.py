"""Flight lifetimes are set on insert and respected by both resolvers."""
from contextlib import ExitStack, closing
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from feederboard.core.cache import CacheDatabase, ON_DEMAND_FLIGHT_CACHE_SECONDS, SHORT_FLIGHT_CACHE_SECONDS
from feederboard.core.marketing import MarketingCarrierResolver, SelectedFlightResolver
from feederboard.core.models import FlightMetadata


class RouteRefreshTests(unittest.TestCase):
    def resolver(self, path=':memory:', *, selected=False, **options):
        resolver_type = SelectedFlightResolver if selected else MarketingCarrierResolver
        resolver = resolver_type(
            flightradar_api_key='fr24-token', cache_database_path=path,
            **options)
        self.addCleanup(resolver.close)
        return resolver

    def saved(self, resolver, callsign='UAL8183'):
        connection = resolver._database._connection
        columns = [row[1] for row in connection.execute('PRAGMA table_info(flight_metadata)')]
        row = connection.execute('SELECT * FROM flight_metadata WHERE callsign = ?', (callsign,)).fetchone()
        return dict(zip(columns, row))

    def save_aged_route(self, resolver, metadata):
        now = time.time()
        with patch('feederboard.core.cache.time.time', return_value=now - SHORT_FLIGHT_CACHE_SECONDS - 1):
            resolver._database.put_flight('UAL8183', metadata, now + 86400)

    def test_early_selection_fills_missing_endpoints_and_preserves_identity_and_expiry(self):
        for origin, destination in [('IAH', None), (None, 'IAD'), (None, None), (' ', '')]:
            with self.subTest(origin=origin, destination=destination):
                resolver = self.resolver(selected=True)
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
                self.assertGreaterEqual(after['updated_at'], before['updated_at'])
                for field in before.keys() - {'origin', 'destination', 'updated_at'}:
                    self.assertEqual(after[field], before[field], field)

    def test_failed_or_mismatched_results_leave_expired_row_and_use_lookup_backoff(self):
        for result in [None, FlightMetadata('UAL', 'IAH', 'IAD', hex_id='WRONG')]:
            with self.subTest(result=result):
                resolver = self.resolver()
                cached = FlightMetadata('UAL', 'IAH', aircraft_type='A319', marketed_ident='UAL8183')
                self.save_aged_route(resolver, cached)
                now = time.time()
                before = self.saved(resolver)
                with patch('feederboard.core.marketing.time.monotonic', return_value=now) as clock, \
                     patch.object(resolver._providers, 'flightradar', return_value=result) as lookup:
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL', 'ABC123'), FlightMetadata('UAL'))
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL', 'ABC123'), FlightMetadata('UAL'))
                    lookup.assert_called_once()
                    self.assertEqual(self.saved(resolver), before)
                    self.assertIsNone(resolver._database.get_flight('UAL8183'))
                    clock.return_value += 31
                    lookup.return_value = FlightMetadata('UAL', 'IAH', 'IAD')
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL').destination, 'IAD')
                    self.assertEqual(lookup.call_count, 2)

    def test_cache_reads_and_disabled_providers_do_not_claim_refresh(self):
        for disabled in [False, True]:
            with self.subTest(disabled=disabled):
                resolver = self.resolver(flightradar_enabled=not disabled)
                cached = FlightMetadata('UAL', 'IAH')
                resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
                before = self.saved(resolver)
                with patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(resolver.cached_or_fallback('UAL8183', 'UAL'), cached)
                    if disabled:
                        self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
                    network.assert_not_called()
                self.assertEqual(self.saved(resolver), before)

    def test_complete_route_does_not_refresh_missing_type_or_commercial_ident(self):
        resolver = self.resolver()
        cached = FlightMetadata('UAL', 'IAH', 'IAD')
        resolver._database.put_flight('UAL8183', cached, time.time() + 86400)
        with patch.object(resolver._providers, 'flightradar') as lookup:
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
            lookup.assert_not_called()

    def test_partial_route_retries_after_five_hours_and_a_new_partial_resets_its_age(self):
        resolver = self.resolver()
        partial = FlightMetadata('UAL', 'IAH', aircraft_type='A319')
        another_partial = FlightMetadata('UAL', 'DCA', aircraft_type='B738')
        now = time.time()
        with patch('feederboard.core.marketing.time.time', return_value=now) as clock, \
             patch.object(resolver._providers, 'flightradar', side_effect=[partial, another_partial]) as lookup:
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), partial)
            self.assertEqual(self.saved(resolver)['updated_at'], now)
            self.assertEqual(self.saved(resolver)['expires_at'], now + SHORT_FLIGHT_CACHE_SECONDS)
            clock.return_value = now + SHORT_FLIGHT_CACHE_SECONDS - 1
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), partial)
            lookup.assert_called_once()
            clock.return_value += 1
            self.assertEqual(resolver.cached_or_fallback('UAL8183', 'UAL'), FlightMetadata('UAL'))
            self.assertIsNone(resolver._database.get_flight('UAL8183'))
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), another_partial)
            self.assertEqual(resolver.resolve('UAL8183', 'UAL'), another_partial)
            self.assertEqual(lookup.call_count, 2)
            self.assertEqual(self.saved(resolver)['updated_at'], clock.return_value)
            self.assertEqual(self.saved(resolver)['expires_at'], clock.return_value + SHORT_FLIGHT_CACHE_SECONDS)

    def test_route_and_callsign_categories_set_the_expected_expiry_for_both_resolvers(self):
        short = SHORT_FLIGHT_CACHE_SECONDS
        daily = ON_DEMAND_FLIGHT_CACHE_SECONDS
        cases = (
            ('UAL8183', 'UAL', 'KIAH', None, short), ('RCH121', 'UAL', 'IAD', None, short),
            ('CFC123', 'CFC', 'IAD', None, short), ('N123AA', 'AAL', 'IAD', None, short),
            ('CGABC', 'CGA', 'IAD', None, short), ('XB-ABC', 'XBA', 'IAD', None, short),
            ('DABCD', 'DAB', 'IAD', None, short), ('VHBBA', 'VHB', 'IAD', 'VH-BBA', short),
            ('EJA42', 'ZZZ', 'IAD', None, daily), ('ZZZ124', 'LXJ', 'IAD', None, daily),
            ('VJA19', 'VJA', 'KIAH', None, short), ('UAL223', 'UAL', 'IAD', None, 172800),
            ('CGA123', 'CGA', 'IAD', None, 172800),
        )
        for selected in (False, True):
            for callsign, carrier, destination, registration, lifetime in cases:
                with self.subTest(callsign=callsign, selected=selected):
                    resolver = self.resolver(selected=selected, flight_cache_seconds=172800)
                    db = resolver._database
                    now = time.time()
                    cached = FlightMetadata(carrier, 'IAH', destination, registration=registration)
                    replacement = FlightMetadata(carrier, 'DCA', 'JFK')
                    with patch('feederboard.core.cache.time.time', return_value=now) as clock, \
                         patch.object(resolver._providers, 'flightradar', side_effect=[cached, replacement]) as lookup:
                        self.assertEqual(resolver.resolve(callsign, carrier).origin, 'IAH')
                        self.assertEqual(self.saved(resolver, callsign)['expires_at'], now + lifetime)
                        clock.return_value += lifetime - 1
                        self.assertTrue(resolver.metadata_current(callsign))
                        self.assertEqual(resolver.resolve(callsign, carrier).origin, 'IAH')
                        lookup.assert_called_once()
                        clock.return_value += 1
                        self.assertFalse(resolver.metadata_current(callsign))
                        self.assertIsNone(db.get_flight(callsign))
                        self.assertEqual(resolver.resolve(callsign, carrier), replacement)
                        self.assertTrue(resolver.metadata_current(callsign))
                        self.assertEqual(lookup.call_count, 2)

    def test_shorter_configured_lifetime_wins(self):
        resolver = self.resolver(flight_cache_seconds=600)
        now = time.time()
        for callsign, metadata in (('EJA42', FlightMetadata('EJA', 'DCA', 'IAD')),
                                    ('CFABC', FlightMetadata('CFA', 'DCA', 'IAD'))):
            with self.subTest(callsign=callsign), patch('feederboard.core.cache.time.time', return_value=now), \
                    patch.object(resolver._providers, 'flightradar', return_value=metadata):
                resolver.resolve(callsign, metadata.marketing_icao)
                self.assertEqual(self.saved(resolver, callsign)['expires_at'], now + 600)

    def test_saved_expiry_survives_a_change_in_configured_lifetime(self):
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'cache.db')
            now = time.time()
            expiry = now + 86400
            cached = FlightMetadata('UAL', 'IAH', 'IAD')
            with closing(CacheDatabase(path)) as database:
                database.put_flight('UAL8183', cached, expiry)
            with patch('time.time', return_value=now + 3600), \
                    closing(MarketingCarrierResolver('test', cache_database_path=path,
                                                     flight_cache_seconds=600)) as resolver, \
                    patch.object(resolver._providers, 'flightradar') as lookup:
                self.assertEqual(resolver.resolve('UAL8183', 'UAL'), cached)
                lookup.assert_not_called()
                self.assertEqual(self.saved(resolver)['expires_at'], expiry)

    def test_route_refresh_uses_flightaware_only_when_fr24_has_no_match(self):
        partial = FlightMetadata('UAL', 'IAH')
        complete = replace(partial, destination='IAD')
        for case, fr24, expected, fallbacks in (('no match', None, complete, 1),
                                                ('partial match', partial, partial, 0)):
            with self.subTest(case=case):
                resolver = self.resolver(flightaware_api_key='fa-token')
                self.save_aged_route(resolver, partial)
                with patch.object(resolver._providers, 'flightradar', return_value=fr24), \
                     patch.object(resolver._providers, 'flightaware', return_value=complete):
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL'), expected)
                self.assertEqual(resolver.fallbacks, fallbacks)

    def test_expired_route_refresh_uses_one_summary_request(self):
        resolver = self.resolver()
        self.save_aged_route(resolver, FlightMetadata('UAL', 'IAH'))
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
                self.save_aged_route(resolver, cached)
                if not paused:
                    hour = int(time.time() // 3600)
                    resolver._database.reserve_request('flightradar24', 'flights', 0, 1)
                    resolver._database.record_response('flightradar24', 'flights', True, hour, 1, 1)
                with patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL'), FlightMetadata('UAL'))
                    self.assertEqual(resolver.resolve('UAL8183', 'UAL'), FlightMetadata('UAL'))
                    network.assert_not_called()
                self.assertIsNone(resolver._database.get_flight('UAL8183'))
                self.assertEqual(self.saved(resolver)['origin'], cached.origin)

    def test_repair_and_new_lookup_respect_a_concurrent_replacement(self):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            path = str(Path(directory) / 'cache.sqlite3')
            first = CacheDatabase(path)
            cleanup.callback(first.close)
            second = CacheDatabase(path)
            cleanup.callback(second.close)
            expiry = time.time() + 3600
            initial = FlightMetadata('UAL', 'IAH')
            first.put_flight('UAL8183', initial, expiry)
            generation = first.route_repair_generation('UAL8183', initial)
            self.assertEqual(generation.expires_at, expiry)
            # A stale in-flight refresh must not modify a replacement cache row.
            newer = FlightMetadata('UAL', 'DCA')
            second.put_flight('UAL8183', newer, expiry)
            older = FlightMetadata('UAL', 'IAH', 'IAD')
            self.assertFalse(first.put_flight('UAL8183', older, expiry + 1, only_if_missing=True))
            first.fill_missing_route('UAL8183', older, generation)
            self.assertEqual(second.get_flight('UAL8183'), newer)
