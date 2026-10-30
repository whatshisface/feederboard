from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request

from feederboard.core.cache import CacheDatabase
from feederboard.core.credit_usage import CreditUsage, parse_usage_credits
from feederboard.core.enrichment import MetadataLoader
from feederboard.core.providers import ApiTransport


class CreditUsageTests(unittest.TestCase):
    def setUp(self):
        self.db = CacheDatabase(':memory:', None, None)
        self.addCleanup(self.db.close)

    def test_live_response_string_credit_fields(self):
        payload = {'data': [
            {'endpoint': 'flight-summary/light?{filters}', 'request_count': 2800, 'credits': '4188'},
            {'endpoint': 'static/airports/{code}/light', 'request_count': 408, 'credits': '408'},
        ]}
        self.assertEqual(parse_usage_credits(payload), 4596)
        usage = CreditUsage(self.db, 'token', 2000)
        with patch('feederboard.core.credit_usage.urlopen', return_value=StringIO(json.dumps(payload))):
            usage.refresh()
        status = usage.snapshot()
        self.assertEqual(status['credits_24h'], 4596)
        self.assertTrue(status['blocked'])
        self.assertEqual(status['error'], 'FR24 rolling 24-hour credit quota reached')
        self.assertIsNotNone(status['checked_at'])

    def test_numeric_and_string_credit_fields_can_be_mixed(self):
        self.assertEqual(parse_usage_credits({'data': [{'credits': '12.5'}, {'credits': 2}, {'credits': .5}]}), 15)

    def test_startup_check_hourly_cadence_and_quota_recovery(self):
        usage = CreditUsage(self.db, 'private-token', 2000)
        now = time.time()
        responses = [StringIO('{"data":[{"credits":1500},{"credits":500}]}'),
                     StringIO('{"data":[{"credits":1000}]}')]
        with patch('feederboard.core.credit_usage.urlopen', side_effect=responses) as network:
            with patch('feederboard.core.credit_usage.time.time', return_value=now):
                self.assertFalse(usage.allowed())
                self.assertEqual(usage.snapshot()['credits_24h'], 2000)
                self.assertEqual(network.call_args.args[0].full_url,
                                 'https://fr24api.flightradar24.com/api/usage?period=24h')
                self.assertNotIn('private-token', json.dumps(usage.snapshot()))
            with patch('feederboard.core.credit_usage.time.time', return_value=now + 3599):
                usage.refresh()
                self.assertEqual(network.call_count, 1)
            with patch('feederboard.core.credit_usage.time.time', return_value=now + 3600):
                self.assertTrue(usage.allowed())
                self.assertEqual(network.call_count, 2)

    def test_restart_and_concurrent_connections_share_check_schedule(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            db = CacheDatabase(path, None, None)
            with patch('feederboard.core.credit_usage.urlopen', return_value=StringIO('{"data":[]}')) as network:
                CreditUsage(db, 'token', 2000).refresh()
                db.close()
                db = CacheDatabase(path, None, None)
                try:
                    self.assertTrue(CreditUsage(db, 'token', 2000).allowed())
                    self.assertEqual(network.call_count, 1)
                finally:
                    db.close()

    def test_new_process_checks_again_at_startup_respecting_provider_rate_limit(self):
        now = time.time()
        old = CreditUsage(self.db, 'token', 2000, session='old-process')
        new = CreditUsage(self.db, 'token', 2000, session='new-process')
        with patch('feederboard.core.credit_usage.urlopen', side_effect=[StringIO('{"data":[]}'), StringIO('{"data":[]}')]) as network:
            with patch('feederboard.core.credit_usage.time.time', return_value=now):
                self.assertTrue(old.allowed())
            with patch('feederboard.core.credit_usage.time.time', return_value=now + 30):
                self.assertFalse(new.allowed())
                self.assertEqual(network.call_count, 1)
                self.assertEqual(new.snapshot()['next_check_at'], now + 60)
            with patch('feederboard.core.credit_usage.time.time', return_value=now + 60):
                self.assertTrue(new.allowed())
                self.assertEqual(network.call_count, 2)

    def test_invalid_or_failed_check_blocks_data_but_not_future_usage_check(self):
        usage = CreditUsage(self.db, 'token', 2000)
        transport = ApiTransport(self.db, daily_limit=2000, credit_usage=usage)
        now = time.time()
        with patch('feederboard.core.credit_usage.urlopen', side_effect=[OSError('do not expose'), StringIO('{"data":[]}')]) as report, \
             patch('feederboard.core.providers.urlopen', return_value=StringIO('{"data":[]}')) as data:
            with patch('feederboard.core.credit_usage.time.time', return_value=now):
                self.assertIsNone(transport.get(Request('https://example.test?limit=1'), 'flightradar24', 'flights'))
                self.assertTrue(usage.snapshot()['blocked'])
                self.assertNotIn('do not expose', usage.snapshot()['error'])
                data.assert_not_called()
                usage.refresh()
                self.assertEqual(report.call_count, 1)
            with patch('feederboard.core.credit_usage.time.time', return_value=now + 3600):
                self.assertEqual(transport.get(Request('https://example.test?limit=1'), 'flightradar24', 'flights'), {'data': []})
                self.assertEqual(report.call_count, 2)
                self.assertEqual(data.call_count, 1)

    def test_malformed_credit_totals_are_never_treated_as_zero(self):
        for payload in ({}, {'data': {}}, {'data': [{'credits': -1}]}, {'data': [{'credits': True}]},
                        {'data': [{'credits': 'not a number'}]}, {'data': [{'credits': 'NaN'}]},
                        {'data': [{'credits': '-1'}]}, {'data': [{'credits': ''}]}, {'data': [{'credits': float('nan')}]}):
            with self.subTest(payload=payload):
                # A distinct key avoids hourly throttling from previous test cases.
                usage = CreditUsage(self.db, json.dumps(payload), 2000)
                with patch('feederboard.core.credit_usage.urlopen', return_value=StringIO(json.dumps(payload))):
                    self.assertFalse(usage.allowed())
                    self.assertIsNone(usage.snapshot()['credits_24h'])

    def test_paused_requests_do_not_poll_and_new_credentials_do_not_reuse_old_usage(self):
        usage = CreditUsage(self.db, 'token', 2000, request_allowed=lambda: False)
        with patch('feederboard.core.credit_usage.urlopen') as network:
            usage.refresh()
            network.assert_not_called()
        now = time.time()
        self.assertTrue(self.db.claim_credit_check(usage.key, now, 3600))
        self.db.finish_credit_check(usage.key, now, credits=10)
        self.assertTrue(CreditUsage(self.db, 'new-token', 2000).snapshot()['blocked'])

    def test_idle_metadata_worker_checks_usage_at_startup_without_flights(self):
        checked = threading.Event()
        resolver = Mock()
        resolver.refresh_usage.side_effect = checked.set
        resolver.credit_status.return_value = {'enabled': True, 'blocked': False}
        resolver.last_error = None
        loader = MetadataLoader(lambda: resolver, maintenance=True)
        try:
            self.assertTrue(checked.wait(2))
            resolver.resolve.assert_not_called()
        finally:
            loader.close()
        resolver.close.assert_called_once()

    def test_credit_check_bypasses_exhausted_local_result_budget(self):
        self.db.reserve_request('flightradar24', 'flights', 1, 1)
        usage = CreditUsage(self.db, 'token', 1)
        with patch('feederboard.core.credit_usage.urlopen', return_value=StringIO('{"data":[{"credits":1}]}')) as network:
            usage.refresh()
        network.assert_called_once()
        self.assertTrue(usage.snapshot()['blocked'])
        self.assertEqual(self.db.usage()[0]['requests'], 1)
