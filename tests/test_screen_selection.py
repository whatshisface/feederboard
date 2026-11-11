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

    def post(self, payload=None, **headers):
        values = {'Content-Type': 'application/json', 'Origin': self.base,
                  'X-Feederboard-Token': self.server.selection_token}
        values.update(headers)
        request = Request(self.base + '/api/selection', data=json.dumps(
            payload if payload is not None else dict(hex_id='ABC123')).encode(), headers=values)
        return urlopen(request)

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
                patch('feederboard.screen.app.board_snapshot', return_value=dict(screen=True, gathering=True, flights=[])), \
                redirect_stdout(io.StringIO()):
            session = tracking.return_value.__enter__.return_value
            session.needs_restart.return_value = False
            server.return_value.__enter__.return_value.drain_selections.return_value = ['ABC123', 'DEF456']
            self.assertEqual(run(config), 0)
            self.assertEqual(session.refresh_selected.call_args_list, [call('ABC123'), call('DEF456')])


if __name__ == '__main__':
    unittest.main()
