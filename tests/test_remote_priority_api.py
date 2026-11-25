"""Keep the board HTTP contract usable by independently installed remotes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from feederboard.core.config import AppConfig, load_config
from feederboard.core.control import ControlState
from feederboard.led.web import ControlServer


class RemotePriorityApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = Path(self.directory.name) / 'board.yaml'
        self.control = ControlState(AppConfig(config=str(self.config_path), brightness=42,
                                             priority_flights=('MANUAL1',)))
        try:
            self.server = ControlServer(self.control, SimpleNamespace(web_host='127.0.0.1',
                                                                      web_port=0, web_token='test-token'))
        except PermissionError:
            self.skipTest('Sandbox blocks loopback sockets')
        self.addCleanup(self.server.close)
        self.url = f'http://127.0.0.1:{self.server.httpd.server_port}'

    def request(self, path, payload=None, token='test-token'):
        headers = {'Authorization': 'Bearer ' + token}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers['Content-Type'] = 'application/json'
        with urlopen(Request(self.url + path, body, headers), timeout=5) as response:
            return json.load(response)

    def test_priority_only_patch_persists_without_changing_other_settings(self):
        snapshot = self.request('/api/state')
        self.assertEqual(snapshot['config']['priority_flights'], ['MANUAL1'])
        self.assertIs(type(snapshot['revision']), int)
        result = self.request('/api/config', {'config': {'priority_flights': ['MANUAL1', 'AA123']},
                                              'revision': snapshot['revision']})
        self.assertEqual(result, {'ok': True, 'revision': 1})
        self.assertEqual(load_config(str(self.config_path))['priority_flights'], ('MANUAL1', 'AA123'))
        self.assertEqual(self.control.settings()[0].brightness, 42)
        self.assertEqual(self.request('/api/state')['revision'], 1)

    def test_friends_save_is_independent_and_rejects_invalid_expiration(self):
        state = self.request('/api/state')
        self.assertEqual(state['config']['friends_flights'], {})
        self.assertEqual(self.request('/api/config', {
            'config': {'friends_flights': {'aa123': 1800000000}}, 'revision': state['revision'],
        }), {'ok': True, 'revision': 1})
        saved = load_config(str(self.config_path))
        self.assertEqual(saved['priority_flights'], ('MANUAL1',))
        self.assertEqual(saved['friends_flights'], {'AA123': 1800000000})
        with self.assertRaises(HTTPError) as raised:
            self.request('/api/config', {'config': {'friends_flights': {'AA123': True}}, 'revision': 1})
        with raised.exception as error:
            self.assertEqual(error.code, 400)
        self.assertEqual(self.request('/api/state')['config']['friends_flights'], {'AA123': 1800000000})

    def test_stale_revision_is_rejected_with_compatible_message(self):
        self.request('/api/config', {'config': {'priority_flights': ['AA123']}, 'revision': 0})
        with self.assertRaises(HTTPError) as raised:
            self.request('/api/config', {'config': {'priority_flights': ['UA456']}, 'revision': 0})
        with raised.exception as error:
            self.assertEqual(error.code, 400)
            self.assertIn('Configuration changed', json.load(error)['error'])
        self.assertEqual(self.control.settings()[0].priority_flights, ('AA123',))

    def test_invalid_token_rejected_for_reads_and_writes(self):
        for path, payload in [('/api/state', None),
                              ('/api/config', {'config': {'priority_flights': ['AA123']}, 'revision': 0})]:
            with self.subTest(path=path), self.assertRaises(HTTPError) as raised:
                self.request(path, payload, token='incorrect-token')
            with raised.exception as error:
                self.assertEqual(error.code, 401)
        self.assertEqual(self.control.settings()[0].priority_flights, ('MANUAL1',))
        self.assertFalse(self.config_path.exists())
