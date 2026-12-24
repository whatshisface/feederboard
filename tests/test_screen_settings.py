"""Screen settings reuse core validation, optimistic revisions and atomic YAML saves."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import MagicMock, patch

from feederboard.core import AppConfig, load_config
from feederboard.core.control import ControlState
from feederboard.screen.app import BoardServer, run
from feederboard.screen.settings import SETTING_KEYS


class ScreenSettingsTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / 'board.yaml'
        self.path.write_text('# Keep my settings comments\nlatitude: 38.5  # Observer\nflightradar_api_key: private-value\n')
        self.control = ControlState(AppConfig(config=str(self.path), latitude=38.5, flightradar_api_key='private-value'))
        self.server = BoardServer(0, control=self.control)
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.start()
        self.addCleanup(self.close_server)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def close_server(self):
        self.server.shutdown()
        self.worker.join()
        self.server.server_close()

    def post(self, values, revision=0, instance=None, **headers):
        body = dict(config=values, revision=revision, instance=instance or self.server.settings_instance)
        auth = {'Content-Type': 'application/json', 'Origin': self.base,
                'X-Feederboard-Token': self.server.selection_token}
        auth.update(headers)
        return urlopen(Request(self.base + '/api/settings', data=json.dumps(body).encode(), headers=auth))

    def test_settings_are_allowlisted_and_assets_are_available(self):
        with urlopen(self.base + '/api/settings') as response:
            settings = json.load(response)
            self.assertEqual(response.headers['X-Feederboard-Token'], self.server.selection_token)
        self.assertEqual(set(settings['config']), SETTING_KEYS)
        self.assertEqual(settings['revision'], 0)
        self.assertEqual(settings['instance'], self.server.settings_instance)
        self.assertNotIn('private-value', json.dumps(settings))
        self.assertEqual({field['key'] for group in settings['groups'] for field in group['fields']}, SETTING_KEYS)
        for path in ('/settings.js', '/settings.css'):
            with urlopen(self.base + path) as response:
                self.assertEqual(response.status, 200)

    def test_save_preserves_comments_secrets_and_unedited_settings(self):
        with self.post(dict(latitude=39.25, map_zoom_levels=[1, 2.5], priority_flights=['ua123'], screen_page_seconds=8)) as response:
            saved = json.load(response)
        self.assertEqual(saved['revision'], 1)
        self.assertEqual(saved['config']['priority_flights'], ['UA123'])
        self.assertNotIn('private-value', json.dumps(saved))
        loaded = load_config(str(self.path), required=True)
        self.assertEqual(loaded['latitude'], 39.25)
        self.assertEqual(loaded['flightradar_api_key'], 'private-value')
        self.assertNotIn('host', loaded)
        self.assertEqual(AppConfig(**loaded).host, self.control.settings()[0].host)
        self.assertIn('# Observer', self.path.read_text())
        self.assertIn('# Keep my settings comments', self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.control.settings()[0].screen_page_seconds, 8)

    def test_stale_revision_and_server_instance_are_rejected(self):
        with self.post(dict(latitude=39)):
            pass
        for kwargs in (dict(revision=0), dict(revision=1, instance='previous-process')):
            with self.subTest(kwargs=kwargs), self.assertRaises(HTTPError) as error:
                self.post(dict(latitude=40), **kwargs)
            self.assertEqual(error.exception.code, 409)
        self.assertEqual(self.control.settings()[0].latitude, 39)

    def test_validation_and_unknown_fields_do_not_change_the_file(self):
        original = self.path.read_bytes()
        for values in ({'latitude': 91}, {'screen_page_seconds': 0}, {'min_altitude_ft': 300, 'max_altitude_ft': 100},
                       {'screen_enabled': 'true'}, {'trail_points': 2.5}, {'map_zoom_levels': [0]},
                       {'flightradar_api_key': 'changed'}, {'config': '/tmp/other.yaml'}, {}):
            with self.subTest(values=values), self.assertRaises(HTTPError) as error:
                self.post(values)
            self.assertEqual(error.exception.code, 400)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.control.settings()[1], 0)

    def test_host_origin_and_token_are_required_for_mutation(self):
        for headers in ({'Host': 'evil.example'}, {'Origin': 'https://evil.example'}, {'X-Feederboard-Token': 'wrong'}):
            with self.subTest(headers=headers), self.assertRaises(HTTPError) as error:
                self.post({'latitude': 39}, **headers)
            self.assertEqual(error.exception.code, 403)
        with self.assertRaises(HTTPError) as error:
            urlopen(Request(self.base + '/api/settings', headers={'Host': 'evil.example'}))
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(self.control.settings()[1], 0)

    def test_wifi_requests_require_local_origin_and_accept_only_scan_ids(self):
        auth = {'Content-Type': 'application/json', 'Origin': self.base,
                'X-Feederboard-Token': self.server.selection_token}
        attempts = [
            ('scan', {}, {'Origin': 'http://example.org'}, 403),
            ('scan', {}, {'Host': 'example.org'}, 403),
            ('scan', {}, {'X-Feederboard-Token': ''}, 403),
            ('connect', {'id': '/org/freedesktop/NetworkManager/AccessPoint/1'}, {}, 400),
            ('connect', {'id': 'a' * 22, 'password': 'bad\x00password'}, {}, 400),
            ('connect', {'id': 'a' * 22, 'password': 'example-password'}, {}, 409),
        ]
        with patch('feederboard.screen.wifi.run_network_manager') as manager:
            for action, body, headers, code in attempts:
                request = Request(self.base + '/api/wifi/' + action, data=json.dumps(body).encode(),
                                  headers=auth | headers)
                with self.subTest(action=action, headers=headers, code=code), self.assertRaises(HTTPError) as error:
                    urlopen(request)
                self.assertEqual(error.exception.code, code)
                self.assertNotIn(b'example-password', error.exception.read())
            manager.assert_not_called()

    def test_failed_save_leaves_active_and_saved_settings_unchanged(self):
        original = self.path.read_bytes()
        with patch('feederboard.core.control.os.replace', side_effect=OSError('disk unavailable')):
            with self.assertRaises(HTTPError) as error:
                self.post({'latitude': 39})
        self.assertEqual(error.exception.code, 500)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.control.settings()[0].latitude, 38.5)
        self.assertEqual(self.control.settings()[1], 0)

    def test_owner_loop_restarts_with_saved_configuration_and_shared_control(self):
        config = self.control.settings()[0]
        sessions = []

        def tracking(updated, *, control, revision, shutdown):
            session = MagicMock()
            session.__enter__.return_value = session
            sessions.append((updated, control, revision))
            session.needs_restart.side_effect = lambda: control.settings()[1] != revision
            if revision == 0:
                session.poll.side_effect = lambda: control.update_config(dict(screen_page_seconds=9, once=True), revision)
            return session

        with patch('feederboard.screen.app.FlightTrackingSession', side_effect=tracking), \
                patch('feederboard.screen.app.BoardServer') as server, \
                patch('feederboard.screen.app.TileCache'), \
                patch('feederboard.screen.app.board_snapshot', return_value=dict(screen=True, gathering=True, flights=[])), \
                redirect_stdout(io.StringIO()):
            server.return_value.__enter__.return_value.drain_selections.return_value = []
            server.return_value.__enter__.return_value.drain_interaction.return_value = None
            self.assertEqual(run(config), 0)
        self.assertEqual(len(sessions), 2)
        self.assertIs(sessions[0][1], sessions[1][1])
        self.assertEqual(sessions[1][2], 1)
        self.assertEqual(sessions[1][0].screen_page_seconds, 9)


if __name__ == '__main__':
    unittest.main()
