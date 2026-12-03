"""Explicit selection requests cross HTTP safely without using core on HTTP threads."""
from contextlib import redirect_stdout
import io
import json
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import call, patch

from feederboard.core import AppConfig
from feederboard.screen.app import BoardServer, run


class ScreenSelectionTests(unittest.TestCase):
    def setUp(self):
        self.server = BoardServer(0)
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.start()
        self.addCleanup(self.close_server)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.server.publish(dict(updated_at=time.time(), screen=True, gathering=True,
                                 flights=[dict(hex_id='ABC123')]))

    def close_server(self):
        self.server.shutdown()
        self.worker.join()
        self.server.server_close()

    def post(self, payload=None, path='/api/selection', **headers):
        values = {'Content-Type': 'application/json', 'Origin': self.base,
                  'X-Feederboard-Token': self.server.selection_token}
        values.update(headers)
        request = Request(self.base + path, data=json.dumps(
            payload if payload is not None else dict(hex_id='ABC123')).encode(), headers=values)
        return urlopen(request)

    def test_interaction_pause_requires_authentication_and_coalesces_input(self):
        for clock in (100, 105):
            with patch('feederboard.screen.app.time.monotonic', return_value=clock):
                with self.post({}, path='/api/interaction') as response:
                    self.assertEqual(response.status, 204)
        self.assertEqual(self.server.drain_interaction(), 105)
        self.assertIsNone(self.server.drain_interaction())
        self.assertEqual(self.server.drain_selections(), [])
        for headers in ({'Host': 'evil.example'}, {'Origin': 'https://evil.example'}, {'X-Feederboard-Token': 'wrong'}):
            with self.subTest(headers=headers), self.assertRaises(HTTPError) as error:
                self.post({}, path='/api/interaction', **headers)
            self.assertEqual(error.exception.code, 403)
        with self.assertRaises(HTTPError) as error:
            self.post({'seconds': 3600}, path='/api/interaction')
        self.assertEqual(error.exception.code, 400)
        self.assertIsNone(self.server.drain_interaction())

    def test_mode_requests_are_authenticated_bounded_and_keep_order(self):
        for index in range(16):
            with self.post({'mode': 'map' if index%2 else 'list', 'direction': 1}, path='/api/mode') as response:
                self.assertEqual(response.status, 202)
                self.assertEqual(json.load(response)['request_id'], index+1)
        with self.assertRaises(HTTPError) as error:
            self.post({'mode': 'map', 'direction': 1}, path='/api/mode')
        self.assertEqual(error.exception.code, 503)
        self.assertEqual(self.server.drain_modes(), [(index+1, 'map' if index%2 else 'list', 1) for index in range(16)])
        self.assertEqual(self.server.drain_modes(), [])
        self.assertEqual(self.server.drain_selections(), [])
        self.assertIsNotNone(self.server.drain_interaction())
        for headers in ({'Host': 'evil.example'}, {'Origin': 'https://evil.example'}, {'X-Feederboard-Token': 'wrong'}):
            with self.subTest(headers=headers), self.assertRaises(HTTPError) as error:
                self.post({'mode': 'map', 'direction': 1}, path='/api/mode', **headers)
            self.assertEqual(error.exception.code, 403)
        for payload in ({'mode': 'off', 'direction': 1}, {'mode': 'map', 'direction': True},
                        {'mode': 'map', 'direction': 0}, {'mode': 'map', 'direction': -1, 'seconds': 999}):
            with self.subTest(payload=payload), self.assertRaises(HTTPError) as error:
                self.post(payload, path='/api/mode')
            self.assertEqual(error.exception.code, 400)
        self.assertEqual(self.server.drain_modes(), [])

    def test_tap_is_queued_and_deduplicated_without_running_core_on_http_thread(self):
        for _ in range(2):
            with self.post(dict(hex_id='abc123')) as response:
                self.assertEqual(response.status, 202)
                self.assertTrue(json.load(response)['queued'])
        self.assertEqual(self.server.drain_selections(), ['ABC123'])
        self.assertEqual(self.server.drain_selections(), [])
        with urlopen(self.base + '/') as response:
            page = response.read().decode()
        self.assertIn(self.server.selection_token, page)
        self.assertNotIn('__FLIGHT_SELECTION_TOKEN__', page)
        with urlopen(self.base + '/api/board') as response:
            self.assertEqual(response.headers['X-Feederboard-Token'], self.server.selection_token)

    def test_requests_require_local_host_origin_token_and_observed_flight(self):
        for headers in ({'Origin': 'https://evil.example'}, {'Host': 'evil.example'},
                        {'X-Feederboard-Token': 'wrong'}):
            with self.subTest(headers=headers), self.assertRaises(HTTPError) as error:
                self.post(**headers)
            self.assertEqual(error.exception.code, 403)
        for payload in ({'hex_id': '../ABC123'}, {'hex_id': 123}, {'hex_id': 'ABC123', 'quota': False}):
            with self.subTest(payload=payload), self.assertRaises(HTTPError) as error:
                self.post(payload)
            self.assertEqual(error.exception.code, 400)
        with self.assertRaises(HTTPError) as error:
            self.post(dict(hex_id='DEF456'))
        self.assertEqual(error.exception.code, 409)
        with self.assertRaises(HTTPError) as error:
            urlopen(Request(self.base + '/', headers={'Host': 'evil.example'}))
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(self.server.drain_selections(), [])

    def test_queue_is_bounded_and_old_or_paused_snapshots_cannot_trigger_requests(self):
        self.server.publish(dict(updated_at=time.time(), screen=True, gathering=True,
                                 flights=[dict(hex_id=f'{i:06X}') for i in range(33)]))
        for i in range(32):
            self.assertEqual(self.server.queue_selection(f'{i:06X}'), 202)
        self.assertEqual(self.server.queue_selection('000020'), 503)
        self.assertEqual(len(self.server.drain_selections()), 32)
        for values in (dict(updated_at=time.time()-10, screen=True, gathering=True),
                       dict(updated_at=time.time(), screen=False, gathering=True),
                       dict(updated_at=time.time(), screen=True, gathering=False)):
            self.server.publish(dict(values, flights=[dict(hex_id='ABC123')]))
            self.assertEqual(self.server.queue_selection('ABC123'), 409)

    def test_owner_loop_dispatches_requests_to_core(self):
        config = AppConfig(once=True, flightradar_enabled=False, flightaware_enabled=False)
        with patch('feederboard.screen.app.FlightTrackingSession') as tracking, \
                patch('feederboard.screen.app.BoardServer') as server, \
                patch('feederboard.screen.app.TileCache'), \
                patch('feederboard.screen.app.ScreenRotation') as rotation, \
                patch('feederboard.screen.app.board_snapshot', return_value=dict(screen=True, gathering=True, flights=[])), \
                redirect_stdout(io.StringIO()):
            session = tracking.return_value.__enter__.return_value
            session.needs_restart.return_value = False
            server.return_value.__enter__.return_value.drain_selections.return_value = ['ABC123', 'DEF456']
            server.return_value.__enter__.return_value.drain_interaction.return_value = 100
            server.return_value.__enter__.return_value.drain_modes.return_value = [(11, 'map', 1)]
            rotation.return_value.update.return_value = dict(mode='list', visit=0)
            rotation.return_value.neighbors.return_value = {}
            self.assertEqual(run(config), 0)
            self.assertEqual(session.refresh_selected.call_args_list, [call('ABC123'), call('DEF456')])
            rotation.return_value.pause.assert_called_once_with(100)
            self.assertEqual(rotation.return_value.choose.call_args.args[1:3], ('map', 1))
            self.assertEqual(server.return_value.__enter__.return_value.publish.call_args.args[0]['scene']['manual_request_id'], 11)


if __name__ == '__main__':
    unittest.main()
