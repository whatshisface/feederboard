"""Bounded, authenticated cache scans and a provider-free one-time CLI."""
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from dataclasses import asdict, replace
from io import StringIO
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch, Mock
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from feederboard.core.cache import CacheDatabase
from feederboard.core.config import AppConfig
from feederboard.core.models import FlightMetadata
from feederboard.core.peer_cache import PeerCache
from feederboard.core.peer_protocol import Authentication, PATH, SCAN_PATH, MAX_BODY, encode
from feederboard.core import peer_records as records
from feederboard.core.sync import main, run_sync, sync_peer

TOKEN = 'private-peer-secret-with-at-least-32-characters'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def config(path, **values):
    return AppConfig(peer_token=TOKEN, peer_host='127.0.0.1', peer_discovery=False,
                     cache_database_file=str(path), **values)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.source_path = Path(self.folder.name) / 'source.db'
        self.target_path = Path(self.folder.name) / 'target.db'
        self.source = self.database(self.source_path)
        self.target = self.database(self.target_path)
        self.supplier = PeerCache(config(self.source_path, peer_port=free_port(), peer_enabled=True))
        self.stack.callback(self.supplier.close)
        self.supplier.start(self.source)
        self.address = f'127.0.0.1:{self.supplier._server.server_port}'
        self.client_config = config(self.target_path, peer_port=self.supplier.config.peer_port,
                                    peer_addresses=[self.address])
        self.client = PeerCache(self.client_config)
        self.stack.callback(self.client.close)
        self.client.start_client(self.target)
        self.expiry = time.time() + 1000

    def database(self, path):
        db = CacheDatabase(str(path), None, None)
        self.stack.callback(db.close)
        return db

    def seed(self, count=35):
        for index in range(count):
            self.source.put_flight(f'AAL{index:04}', FlightMetadata('AAL', 'DCA', 'BOS', marketed_ident=f'AAL{index:04}'), self.expiry)
            self.source.put_aircraft(f'{index:06X}', 'A320', f'N{index + 1000}')
            self.source.put_airport(f'K{index:03}', f'{index:03}', f'Airport {index}')

    def test_bulk_pull_all_kinds_multi_page_and_repeat_is_noop(self):
        self.seed()
        self.source.put_flight('AAL9999', FlightMetadata('AAL'), time.time() - 1)
        self.source._connection.execute("UPDATE aircraft_metadata SET verified=0 WHERE icao='000000'")
        self.source._connection.commit()
        with patch('feederboard.core.providers.urlopen') as api, patch('feederboard.core.credit_usage.urlopen') as usage:
            report = sync_peer(self.client, self.target, self.address)
            self.assertEqual(report['status'], 'complete')
            self.assertEqual(report['imported'], dict(flights=35, aircraft=34, airports=35))
            self.assertEqual(report['pages'], 9)
            self.assertIsNone(self.target.get_flight('AAL9999'))
            self.assertEqual(self.target._connection.execute('SELECT expires_at FROM flight_metadata LIMIT 1').fetchone()[0], self.expiry)
            second = sync_peer(self.client, self.target, self.address)
            self.assertEqual(second['imported'], dict(flights=0, aircraft=0, airports=0))
            api.assert_not_called()
            usage.assert_not_called()

    def test_same_port_client_does_not_listen_and_command_works_while_auto_sharing_off(self):
        self.seed(1)
        self.assertIsNone(self.client._server)
        with patch('feederboard.core.providers.urlopen') as api:
            report = run_sync(self.client_config, discovery_seconds=0)
        self.assertTrue(report['ok'])
        self.assertEqual(report['imported'], dict(flights=1, aircraft=1, airports=1))
        self.assertFalse(self.client_config.peer_enabled)
        api.assert_not_called()

    def test_empty_cache_completes_cleanly(self):
        report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'complete')
        self.assertEqual(report['pages'], 3)
        self.assertFalse(any(report['received'].values()))

    def test_local_conflicts_and_aircraft_timestamps_preserved(self):
        self.seed(1)
        self.target.put_flight('AAL0000', FlightMetadata('UAL', 'IAD', None), self.expiry)
        self.target.put_aircraft('000000', 'B738', 'N999')
        self.target.put_airport('K000', 'YYY', 'Local airport')
        report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'complete')
        self.assertFalse(any(report['imported'].values()))
        self.assertEqual(self.target.get_aircraft('000000'), ('B738', 'N999'))
        self.assertIsNone(self.target.get_flight('AAL0000').destination)
        self.assertEqual(self.target.get_airport('K000'), 'YYY')

    def test_oversized_unicode_names_split_pages_under_wire_limit(self):
        for index in range(16):
            self.source.put_airport(f'K{index:03}', f'{index:03}', '\U0001f600' * 200)
        first = self.client.fetch_page(self.address, dict(kind='airports', after='', limit=16))
        self.assertLess(len(first['page']['keys']), 16)
        self.assertLessEqual(len(encode(first)), MAX_BODY)
        report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'complete')
        self.assertEqual(report['imported']['airports'], 16)

    def test_wrong_secret_no_import(self):
        self.seed(1)
        self.client.auth = Authentication('wrong-secret-with-more-than-32-characters')
        report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'error')
        self.assertIsNone(self.target.get_flight('AAL0000'))
        self.assertNotIn(TOKEN, json.dumps(report))

    def test_http_rejection_is_reported_with_its_status(self):
        self.client.auth = Authentication('wrong-secret-with-more-than-32-characters')
        report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['error_code'], 'http')
        self.assertIn('HTTP 403', report['error'])
        self.assertIsNone(self.target.get_flight('AAL0000'))

    def test_response_authentication_failure_is_identified(self):
        real_sign = self.supplier.auth.sign
        def wrong_signature(*args, **kwargs):
            headers = real_sign(*args, **kwargs)
            headers['X-Feederboard-Signature'] = '0' * 64
            return headers
        with patch.object(self.supplier.auth, 'sign', side_effect=wrong_signature):
            report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['error_code'], 'authentication')
        self.assertEqual(report['pages'], 0)
        self.assertNotIn(TOKEN, report['error'])

    def test_request_signature_is_bound_to_scan_path_and_replay_rejected(self):
        body = encode(dict(version=1, node=self.client.node, scan=dict(kind='flights', after='', limit=16)))
        for path in (PATH, SCAN_PATH):
            headers = self.client.auth.sign('request', body, path=path)
            request = Request('http://' + self.address + SCAN_PATH, data=body, headers=headers)
            if path == PATH:
                with self.assertRaises(HTTPError):
                    urlopen(request, timeout=2)
            else:
                with urlopen(request, timeout=2) as response:
                    data = response.read()
                    self.client.auth.verify('response', response.headers, data,
                                            nonce=headers['X-Feederboard-Nonce'], path=SCAN_PATH)
                    with self.assertRaises(ValueError):
                        self.client.auth.verify('response', response.headers, data,
                                                nonce=headers['X-Feederboard-Nonce'], path=PATH)
                with self.assertRaises(HTTPError):
                    urlopen(request, timeout=2)

    def test_bad_page_is_atomic_and_nonadvancing_cursor_rejected(self):
        self.seed(2)
        real_fetch = self.client.fetch_page
        def malformed(address, scan, **kwargs):
            result = real_fetch(address, scan, **kwargs)
            result['page']['records']['flights'][1]['metadata']['origin'] = "DCA'; DROP"
            return result
        with patch.object(self.client, 'fetch_page', side_effect=malformed):
            report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'error')
        self.assertIsNone(self.target.get_flight('AAL0000'))
        page = real_fetch(self.address, dict(kind='flights', after='', limit=16))['page']
        page['next_cursor'] = 'AAL0000'
        with self.assertRaises(ValueError):
            records.validate_page(page, dict(kind='flights', after='', limit=16))

    def test_completed_pages_survive_failure_and_page_limit_prevents_infinite_sync(self):
        self.seed(20)
        real_fetch = self.client.fetch_page
        calls = 0
        def disconnect(address, scan, **kwargs):
            nonlocal calls
            calls += 1
            return real_fetch(address, scan, **kwargs) if calls == 1 else None
        with patch.object(self.client, 'fetch_page', side_effect=disconnect):
            report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'error')
        self.assertEqual(report['imported']['flights'], 16)
        with patch('feederboard.core.sync.MAX_PAGES', 1):
            report = sync_peer(self.client, self.target, self.address)
        self.assertIn('page limit', report['error'])

    def test_duplicate_nodes_skipped_and_identity_changes_rejected(self):
        self.seed(20)
        report = sync_peer(self.client, self.target, self.address, seen_nodes={self.supplier.node})
        self.assertEqual(report['status'], 'duplicate')
        self.assertIsNone(self.target.get_flight('AAL0000'))
        real_fetch = self.client.fetch_page
        def changed(address, scan, **kwargs):
            result = real_fetch(address, scan, **kwargs)
            if scan['after']:
                result['node'] = 'f' * 32
            return result
        with patch.object(self.client, 'fetch_page', side_effect=changed):
            report = sync_peer(self.client, self.target, self.address)
        self.assertEqual(report['status'], 'error')
        self.assertIn('identity changed', report['error'])

    def test_cli_reports_counts_and_returns_failure_for_unreachable_peer(self):
        self.seed(1)
        file = Path(self.folder.name) / 'config.yaml'
        file.write_text(json.dumps(asdict(self.client_config)))
        output = StringIO()
        with redirect_stdout(output), patch('feederboard.core.providers.urlopen') as api:
            code = main(['--config', str(file), '--peer', self.address])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output.getvalue())['ok'])
        self.assertNotIn(TOKEN, output.getvalue())
        api.assert_not_called()
        output = StringIO()
        with redirect_stdout(output):
            code = main(['--config', str(file), '--peer', f'127.0.0.1:{free_port()}'])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output.getvalue())['ok'])

    def test_no_peers_and_invalid_cli_options_are_clear_errors(self):
        report = run_sync(replace(self.client_config, peer_addresses=()), discovery_seconds=0)
        self.assertFalse(report['ok'])
        self.assertIn('No peers found', report['error'])
        for args in (['--timeout', 'nan'], ['--timeout', '-1'], ['--discovery-seconds', '100'], ['--peer', '8.8.8.8:80']):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main(args)

    def test_unsafe_scan_parameters_rejected(self):
        for scan in (dict(kind='flights; DROP TABLE', after='', limit=16),
                     dict(kind='flights', after="A'; DROP", limit=16),
                     dict(kind='aircraft', after='', limit=100000),
                     dict(kind='airports', after='', limit=True)):
            with self.assertRaises(ValueError):
                records.validate_scan(scan)


class ClientDiscoveryTests(unittest.TestCase):
    def test_client_discovery_does_not_advertise_or_bind(self):
        with TemporaryDirectory() as folder:
            db = CacheDatabase(str(Path(folder) / 'cache.db'), None, None)
            self.addCleanup(db.close)
            client = PeerCache(replace(config(Path(folder) / 'cache.db'), peer_discovery=True))
            self.addCleanup(client.close)
            with patch('zeroconf.Zeroconf') as zc, patch('zeroconf.ServiceBrowser') as browser:
                client.start_client(db)
                zc.return_value.register_service.assert_not_called()
                browser.assert_called_once()
                self.assertIsNone(client._server)
                client.close()
                browser.return_value.cancel.assert_called_once()

    def test_missing_config_and_secret_return_usage_error(self):
        with TemporaryDirectory() as folder:
            missing = Path(folder) / 'missing.yaml'
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                main(['--config', str(missing)])
            self.assertEqual(raised.exception.code, 2)
            missing.write_text('peer_enabled: false\n')
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                main(['--config', str(missing)])
            self.assertEqual(raised.exception.code, 2)


class SyncTimeoutTests(unittest.TestCase):
    def simulate(self, *, timeout=None):
        """A thousand small pages take >60 simulated seconds, without sleeping."""
        from types import SimpleNamespace
        from feederboard.core.peer_cache import PeerRequestError
        now = [0.0]
        client = Mock(config=SimpleNamespace(flight_cache_seconds=300))
        def fetch(address, scan, **kwargs):
            if kwargs['timeout'] < .08:
                now[0] += kwargs['timeout']
                raise PeerRequestError('timeout', 'Peer request timed out')
            now[0] += .08
            kind = scan['kind']
            keys = []
            cursor = None
            if kind == 'flights':
                index = int(scan['after'][3:] or 0) + 1
                keys = [f'AAL{index:04}']
                cursor = keys[-1] if index < 1000 else None
            return dict(node='a' * 32, page=dict(kind=kind, keys=keys,
                next_cursor=cursor, records={name: [] for name in records.KINDS}))
        client.fetch_page.side_effect = fetch
        with patch('feederboard.core.sync.time.monotonic', side_effect=lambda: now[0]), \
             patch('feederboard.core.sync.time.sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)):
            kwargs = {} if timeout is None else {'timeout': timeout}
            report = sync_peer(client, Mock(), '127.0.0.1:8787', **kwargs)
        return report, now[0]

    def test_default_budget_completes_a_transfer_longer_than_one_minute(self):
        report, elapsed = self.simulate()
        self.assertEqual(report['status'], 'complete')
        self.assertGreater(elapsed, 60)
        self.assertEqual(report['pages'], 1002)

    def test_overall_deadline_does_not_claim_authentication_failure(self):
        report, elapsed = self.simulate(timeout=60)
        self.assertEqual(report['status'], 'error')
        self.assertEqual(report['error_code'], 'peer_timeout')
        self.assertIn('60-second time limit', report['error'])
        self.assertIn('--timeout', report['error'])
        self.assertIn('retained', report['error'])
        self.assertNotIn('authentication', report['error'])
        self.assertGreater(report['pages'], 0)
        self.assertAlmostEqual(elapsed, 60)

    def test_transport_timeout_is_separate_from_the_total_sync_budget(self):
        from feederboard.core.peer_cache import PeerRequestError
        client = Mock()
        client.fetch_page.side_effect = PeerRequestError('timeout', 'Peer request timed out after 2 seconds')
        report = sync_peer(client, Mock(), '127.0.0.1:8787')
        self.assertEqual(report['error_code'], 'timeout')
        self.assertNotIn('authentication', report['error'])
