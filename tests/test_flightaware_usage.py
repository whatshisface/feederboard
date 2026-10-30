from contextlib import ExitStack
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from feederboard.core.cache import CacheDatabase
from feederboard.core.config import AppConfig, build_parser
from feederboard.core.flightaware_usage import FlightAwareUsage, usd_units
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import FlightMetadata
from feederboard.core.providers import ApiTransport


class FlightAwareUsageTests(unittest.TestCase):
    def setUp(self):
        self.db = CacheDatabase(':memory:', None, None)
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 10, 17, 12, tzinfo=timezone.utc).timestamp()
        clock = patch('feederboard.core.flightaware_usage.time.time', return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def usage(self, **options):
        return FlightAwareUsage(self.db, 'private-token', **options)

    def reports(self, day=0, month=0):
        return patch('feederboard.core.flightaware_usage.urlopen', side_effect=lambda request, **_: StringIO(
            json.dumps({'total_cost': day if parse_qs(urlsplit(request.full_url).query)['start'][0].startswith('2026-10-17') else month})))

    def test_exact_fractional_dollar_parsing_and_invalid_costs(self):
        self.assertEqual(usd_units(.005), 5000)
        self.assertEqual(usd_units('9.50'), 9500000)
        self.assertEqual(usd_units('0.0000001'), 1)
        for value in [True, None, -1, 'NaN', float('inf'), 'bad', [], 1e20]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                usd_units(value)

    def test_checks_both_account_windows_all_keys_and_preserves_secret(self):
        usage = self.usage()
        with self.reports(.25, .72) as network:
            usage.refresh()
            self.assertEqual(network.call_count, 2)
            first, second = [call.args[0] for call in network.call_args_list]
            for request in (first, second):
                self.assertEqual(urlsplit(request.full_url).path, '/aeroapi/account/usage')
                query = parse_qs(urlsplit(request.full_url).query)
                self.assertEqual(query['all_keys'], ['true'])
                self.assertEqual(query['end'], ['2026-10-17T12:00:00+00:00'])
                self.assertEqual(request.get_header('X-apikey'), 'private-token')
            self.assertEqual(parse_qs(urlsplit(first.full_url).query)['start'], ['2026-10-17T00:00:00+00:00'])
            self.assertEqual(parse_qs(urlsplit(second.full_url).query)['start'], ['2026-10-01T00:00:00+00:00'])
        status = usage.snapshot()
        self.assertEqual((status['daily_cost_usd'], status['monthly_cost_usd']), (.25, .72))
        self.assertFalse(status['blocked'])
        self.assertNotIn('private-token', json.dumps(status))

    def test_absolute_month_limit_and_daily_limit_reserve_next_cost_exactly(self):
        usage = self.usage()
        with self.reports(.99, 9.49) as network:
            self.assertTrue(usage.reserve())
            self.assertTrue(usage.reserve())
            self.assertFalse(usage.reserve())
            self.assertEqual(network.call_count, 2)
        status = usage.snapshot()
        self.assertEqual((status['daily_estimated_usd'], status['monthly_estimated_usd']), (1, 9.5))
        self.assertIn('monthly', status['error'])

    def test_daily_limit_blocks_even_with_monthly_headroom_and_zero_blocks_calls(self):
        for day, limit in [(1, 1), (0, 0)]:
            with self.subTest(day=day, limit=limit), self.reports(day, 2):
                usage = self.usage(daily_limit=limit)
                # Separate credentials avoid reusing the previous subtest report.
                usage.key += str(limit)
                self.assertFalse(usage.reserve())
                self.assertIn('daily', usage.snapshot()['error'])

    def test_failed_missing_or_invalid_checks_fail_closed_without_leaking_response(self):
        for payload in [{}, {'total_cost': True}, {'total_cost': -1}, {'total_cost': 'NaN'}, []]:
            with self.subTest(payload=payload):
                usage = self.usage()
                usage.key += repr(payload)
                with patch('feederboard.core.flightaware_usage.urlopen', return_value=StringIO(json.dumps(payload))):
                    self.assertFalse(usage.reserve())
                    self.assertTrue(usage.snapshot()['blocked'])
        usage = self.usage()
        with patch('feederboard.core.flightaware_usage.urlopen', side_effect=HTTPError('secret', 401, 'private-token', {}, None)):
            self.assertFalse(usage.reserve())
        self.assertIn('HTTP 401', usage.snapshot()['error'])
        self.assertNotIn('private-token', usage.snapshot()['error'])

    def test_partial_verification_failure_retains_previous_totals_but_blocks_requests(self):
        usage = self.usage()
        with self.reports(.1, .5):
            usage.refresh()
        with patch('feederboard.core.flightaware_usage.time.time', return_value=self.now + 600), \
             patch('feederboard.core.flightaware_usage.urlopen', side_effect=[StringIO('{"total_cost":0.2}'), OSError('secret')]):
            self.assertFalse(usage.reserve())
            self.assertEqual(usage._row()[4:6], (100000, 500000))
            self.assertNotIn('secret', usage.snapshot()['error'])

    def test_periodic_checks_continue_when_budget_exhausted_and_recent_calls_remain_reserved(self):
        usage = self.usage(daily_limit=.01)
        with self.reports(0, 0) as network:
            self.assertTrue(usage.reserve())
            with patch('feederboard.core.flightaware_usage.time.time', return_value=self.now + 300):
                self.assertTrue(usage.reserve())
                self.assertFalse(usage.reserve())
                self.assertEqual(network.call_count, 2)
            with patch('feederboard.core.flightaware_usage.time.time', return_value=self.now + 600):
                usage.refresh()
                self.assertEqual(network.call_count, 4)
                self.assertFalse(usage.reserve())

    def test_restart_concurrent_connections_and_key_changes_cannot_oversubscribe(self):
        with TemporaryDirectory() as folder, ExitStack() as cleanup:
            first = CacheDatabase(str(Path(folder) / 'cache.db'), None, None)
            second = CacheDatabase(str(Path(folder) / 'cache.db'), None, None)
            cleanup.callback(first.close)
            cleanup.callback(second.close)
            a = FlightAwareUsage(first, 'token', daily_limit=.005)
            b = FlightAwareUsage(second, 'token', daily_limit=.005)
            with self.reports() as network:
                self.assertTrue(a.reserve())
                self.assertFalse(b.reserve())
                self.assertEqual(network.call_count, 2)
                # A new key must verify its own account and still include local recent charges.
                c = FlightAwareUsage(second, 'new-token', daily_limit=.005)
                self.assertFalse(c.reserve())
                self.assertEqual(network.call_count, 4)

    def test_day_and_month_rollover_require_new_reports(self):
        usage = self.usage()
        for later in [datetime(2026, 10, 18, tzinfo=timezone.utc).timestamp(),
                      datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()]:
            with self.subTest(later=later):
                with self.reports():
                    usage.refresh()
                with patch('feederboard.core.flightaware_usage.time.time', return_value=later):
                    self.assertTrue(usage.snapshot()['blocked'])
                    with self.reports() as network:
                        self.assertTrue(usage.reserve())
                        self.assertEqual(network.call_count, 2)
                    self.assertFalse(usage.snapshot()['blocked'])

    def test_reported_monthly_limit_does_not_reset_with_daily_headroom(self):
        usage = self.usage()
        with self.reports(0, 9.5):
            self.assertFalse(usage.reserve())
        tomorrow = self.now + 86400
        with patch('feederboard.core.flightaware_usage.time.time', return_value=tomorrow), \
             patch('feederboard.core.flightaware_usage.urlopen', side_effect=lambda *_a, **_k: StringIO('{"total_cost":9.5}')):
            # A new daily period must not clear the independently checked monthly stop.
            self.assertFalse(usage.reserve())
            self.assertIn('monthly', usage.snapshot()['error'])

    def test_stale_failed_checks_can_recover_on_next_check_without_flights(self):
        usage = self.usage()
        with self.reports():
            usage.refresh()
        with patch('feederboard.core.flightaware_usage.time.time', return_value=self.now + 600), \
             patch('feederboard.core.flightaware_usage.urlopen', side_effect=OSError('unavailable')):
            usage.refresh()
            self.assertTrue(usage.snapshot()['blocked'])
        with patch('feederboard.core.flightaware_usage.time.time', return_value=self.now + 1200), self.reports():
            usage.refresh()
            self.assertFalse(usage.snapshot()['blocked'])

    def test_disabled_or_paused_provider_never_polls_or_makes_paid_requests(self):
        with patch('feederboard.core.flightaware_usage.urlopen') as usage_network, \
             patch('feederboard.core.providers.urlopen') as flights:
            resolver = MarketingCarrierResolver(flightaware_api_key='token', flightaware_enabled=False,
                                                cache_database_path=':memory:', legacy_metadata_path=None, legacy_airport_path=None)
            self.addCleanup(resolver.close)
            resolver.refresh_usage()
            resolver.resolve('UAL123', 'UAL')
            self.assertFalse(resolver.spend_status()['enabled'])
            usage = self.usage(request_allowed=lambda: False)
            self.assertFalse(usage.reserve())
            usage_network.assert_not_called()
            flights.assert_not_called()

    def test_transport_blocks_only_flightaware_and_keeps_ambiguous_failures_reserved(self):
        usage = self.usage(daily_limit=.005)
        transport = ApiTransport(self.db, flightaware_usage=usage)
        request = Request('https://example.test/flights/UAL123?max_pages=1')
        with self.reports(), patch('feederboard.core.providers.urlopen', side_effect=OSError('timeout')) as network:
            self.assertIsNone(transport.get(request, 'flightaware', 'flights'))
            self.assertIsNone(transport.get(request, 'flightaware', 'flights'))
            self.assertEqual(network.call_count, 1)
        with patch('feederboard.core.providers.urlopen', return_value=StringIO('{"data":[]}')) as network:
            self.assertEqual(transport.get(request, 'flightradar24', 'flights'), {'data': []})
            network.assert_called_once()

    def test_result_budget_denial_does_not_consume_usd_allowance(self):
        usage = self.usage()
        self.db.reserve_request('flightradar24', 'flights', 1, 1)
        transport = ApiTransport(self.db, hourly_limit=1, flightaware_usage=usage)
        with self.reports(), patch('feederboard.core.providers.urlopen') as network:
            self.assertIsNone(transport.get(Request('https://example.test'), 'flightaware', 'flights'))
            network.assert_not_called()
        self.assertEqual(usage.snapshot()['daily_estimated_usd'], 0)

    def test_resolver_checks_usage_when_idle_and_never_bypasses_guard_on_fallback(self):
        resolver = MarketingCarrierResolver(
            flightaware_api_key='token', cache_database_path=':memory:',
            legacy_metadata_path=None, legacy_airport_path=None)
        self.addCleanup(resolver.close)
        with self.reports(0, 9.5) as usage_network, patch('feederboard.core.providers.urlopen') as flights:
            resolver.refresh_usage()
            self.assertEqual(usage_network.call_count, 2)
            self.assertTrue(resolver.spend_status()['blocked'])
            resolver._database.put_flight('UAL1', FlightMetadata('UAL', 'DCA', 'IAD'), self.now + 86400)
            self.assertEqual(resolver.resolve('UAL1', 'UAL').destination, 'IAD')
            self.assertEqual(resolver.resolve('UAL2', 'UAL'), FlightMetadata('UAL'))
            flights.assert_not_called()

    def test_daily_and_monthly_budget_pauses_do_not_become_display_errors(self):
        for day, month in [(1, 2), (0, 9.5)]:
            with self.subTest(day=day, month=month):
                resolver = MarketingCarrierResolver(
                    flightaware_api_key='token', cache_database_path=':memory:',
                    legacy_metadata_path=None, legacy_airport_path=None)
                self.addCleanup(resolver.close)
                with self.reports(day, month), patch('feederboard.core.providers.urlopen') as flights:
                    resolver.refresh_usage()
                    self.assertTrue(resolver.spend_status()['blocked'])
                    self.assertIn('limit reached', resolver.spend_status()['error'])
                    self.assertIsNone(resolver.last_error)
                    resolver.resolve('UAL123', 'UAL')
                    # The paid transport also records the pause; it must not
                    # accidentally reintroduce the screen error after a lookup.
                    self.assertIn('limit reached', resolver._transport.last_error)
                    self.assertIsNone(resolver.last_error)
                    flights.assert_not_called()

    def test_real_provider_errors_remain_visible_even_with_a_spending_pause(self):
        resolver = MarketingCarrierResolver(
            flightaware_api_key='token', cache_database_path=':memory:',
            legacy_metadata_path=None, legacy_airport_path=None)
        self.addCleanup(resolver.close)
        with self.reports(0, 9.5):
            resolver.refresh_usage()
        resolver._transport.last_error = 'flightradar24: HTTP 503'
        self.assertEqual(resolver.last_error, 'flightradar24: HTTP 503')
        with patch.object(resolver, 'credit_status', return_value={'error': 'FR24 usage check failed: HTTP 401'}):
            self.assertEqual(resolver.last_error, 'FR24 usage check failed: HTTP 401')
        resolver._transport.last_error = None
        with patch('feederboard.core.flightaware_usage.time.time', return_value=self.now + 600), \
             patch('feederboard.core.flightaware_usage.urlopen', side_effect=HTTPError('secret', 401, '', {}, None)):
            resolver.refresh_usage()
            self.assertIn('FlightAware usage check failed: HTTP 401', resolver.last_error)

    def test_one_paid_page_is_reserved_and_normalized_by_resolver(self):
        resolver = MarketingCarrierResolver(
            flightaware_api_key='token', cache_database_path=':memory:',
            legacy_metadata_path=None, legacy_airport_path=None)
        self.addCleanup(resolver.close)
        with self.reports(), patch('feederboard.core.providers.urlopen', return_value=StringIO(json.dumps({
                'flights': [{'ident_icao': 'UAL123', 'origin_iata': 'DCA', 'destination_iata': 'IAD'}]}))) as flights:
            self.assertEqual(resolver.resolve('UAL123', 'UAL').destination, 'IAD')
            request = flights.call_args.args[0]
            self.assertEqual(parse_qs(urlsplit(request.full_url).query)['max_pages'], ['1'])
            self.assertEqual(resolver.spend_status()['daily_estimated_usd'], .005)
            self.assertEqual(resolver.resolve('UAL123', 'UAL').destination, 'IAD')
            flights.assert_called_once()

    def test_racing_financial_denial_releases_result_reservation(self):
        usage = Mock()
        usage.snapshot.return_value = {'blocked': False, 'error': None}
        usage.reserve.return_value = False
        transport = ApiTransport(self.db, flightaware_usage=usage)
        with patch('feederboard.core.providers.urlopen') as network:
            self.assertIsNone(transport.get(Request('https://example.test'), 'flightaware', 'flights'))
            network.assert_not_called()
        row = self.db.usage()[0]
        self.assertEqual((row['requests'], row['reserved'], row['denied']), (0, 0, 1))

    def test_config_defaults_cli_and_validation(self):
        config = AppConfig()
        self.assertEqual((config.flightaware_daily_limit_usd, config.flightaware_monthly_limit_usd), (1, 9.5))
        parsed = AppConfig(**vars(build_parser().parse_args(['--flightaware-daily-limit-usd', '.5',
                           '--flightaware-monthly-limit-usd', '8', '--flightaware-usage-check-seconds', '300'])))
        self.assertEqual(parsed.flightaware_daily_limit_usd, .5)
        for options in [dict(flightaware_daily_limit_usd=-1), dict(flightaware_monthly_limit_usd=True),
                        dict(flightaware_monthly_limit_usd=float('inf')), dict(flightaware_usage_check_seconds=1),
                        dict(flightaware_request_cost_usd=0)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                AppConfig(**options)
