from io import StringIO
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from feederboard.core.cache import CacheDatabase
from feederboard.core.config import AppConfig
from feederboard.core.diagnostics import diagnose
from feederboard.core.providers import ApiTransport


class ResultBudgetTests(unittest.TestCase):
    def setUp(self):
        self.database = CacheDatabase(':memory:')
        self.addCleanup(self.database.close)

    def test_count_every_record_and_cap_query_to_remaining_budget(self):
        transport = ApiTransport(self.database, hourly_limit=3)
        request = Request('https://example.test/flights?callsigns=AAL123&registrations=N123AA&limit=10',
                          headers={'Authorization': 'Bearer example'})
        replies = [StringIO(json.dumps({'data': [{'hex': 'WRONG'}, {'hex': 'ABC123'}]})),
                   StringIO(json.dumps({'data': [{'hex': 'ABC123'}]}))]
        with patch('feederboard.core.providers.urlopen', side_effect=replies) as network:
            transport.get(request, 'flightradar24', 'flights')
            self.assertEqual(self.database.usage()[0]['results'], 2)
            self.assertEqual(self.database.usage()[0]['reserved'], 0)
            transport.get(request, 'flightradar24', 'flights')
            self.assertIsNone(transport.get(request, 'flightradar24', 'flights'))
        self.assertEqual(network.call_count, 2)
        queries = [parse_qs(urlsplit(call.args[0].full_url).query) for call in network.call_args_list]
        self.assertEqual([query['limit'] for query in queries], [['3'], ['1']])
        self.assertTrue(all(query['registrations'] == ['N123AA'] for query in queries))
        self.assertEqual(network.call_args.args[0].get_header('Authorization'), 'Bearer example')
        usage = self.database.usage()[0]
        self.assertEqual((usage['requests'], usage['results'], usage['reserved'], usage['denied']), (2, 3, 0, 1))

    def test_empty_response_and_http_failure_consume_no_results(self):
        transport = ApiTransport(self.database, daily_limit=1)
        with patch('feederboard.core.providers.urlopen', side_effect=[StringIO('{"data": []}'), OSError('offline'),
                 StringIO('{"data": [{}]}')]) as network, self.assertLogs('feederboard.core.providers', 'WARNING'):
            for _ in range(3):
                transport.get(Request('https://example.test?limit=1'), 'flightradar24', 'flights')
        usage = self.database.usage()[0]
        self.assertEqual((usage['requests'], usage['results'], usage['errors'], usage['reserved']), (3, 1, 1, 0))
        self.assertEqual(network.call_count, 3)

    def test_flightaware_arrays_and_airport_record_counts(self):
        transport = ApiTransport(self.database, daily_limit=5)
        with patch('feederboard.core.providers.urlopen', side_effect=[StringIO('{"flights": [{}, {}, {}]}'),
                 StringIO('{"icao": "KDCA", "iata": "DCA"}')]):
            transport.get(Request('https://example.test/flights'), 'flightaware', 'flights')
            transport.get(Request('https://example.test/airport'), 'flightradar24', 'airports')
        rows = self.database.usage()
        self.assertEqual(sum(row['results'] for row in rows), 4)
        self.assertEqual(sum(row['requests'] for row in rows), 2)
        self.assertEqual(sum(row['reserved'] for row in rows), 0)

    def test_result_counts_survive_restart_and_reservations_release_unused_capacity(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            database = CacheDatabase(path)
            now = time.time()
            allowed = database.reserve_request('fr24', 'flights', 10, 10, now, result_limit=10)
            self.assertEqual(allowed, 10)
            self.assertEqual(database.reserve_request('fr24', 'flights', 10, 10, now), 0)
            database.record_response('fr24', 'flights', True, int(now // 3600), results=4, reserved=allowed)
            database.close()
            database = CacheDatabase(path)
            try:
                self.assertEqual(database.reserve_request('fr24', 'flights', 10, 10, now, result_limit=10), 6)
                self.assertEqual(database.usage()[0]['results'], 4)
                report = diagnose(AppConfig(cache_database_file=path, status_file=''))
                self.assertEqual(report['api_usage_today_utc'][0]['results'], 4)
                self.assertIn('results_per_utc_day', report['budgets'])
            finally:
                database.close()
