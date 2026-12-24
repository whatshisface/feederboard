from datetime import datetime, timedelta
import http.client
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from feederboard.led.app import _run_session, run
from feederboard.core.config import AppConfig, build_parser, load_config, config_yaml
from feederboard.core.control import ControlState, scheduled_on
from feederboard.core.models import Aircraft, utcnow
from feederboard.core.selection import FilteredTracker
from feederboard.core.tracker import AircraftTracker
from feederboard.led.web import ControlServer
from test_features import CaptureDisplay


class ControlTests(unittest.TestCase):
    def test_each_single_phase_starts_with_priorities_but_keeps_pins_and_normal_rotation(self):
        cases = [
            (('UA100', 'DL200'), '', ['PRI001', 'PRI002', 'PRI001']),
            ((), '', ['NORMAL', 'PRI001', 'PRI002']),
            (('UA100', 'DL200'), 'AAL300', ['NORMAL', 'NORMAL']),
            (('UA999',), '', ['NORMAL', 'PRI001', 'PRI002']),
        ]
        for priorities, pin, expected in cases:
            with self.subTest(priorities=priorities, pin=pin), TemporaryDirectory() as folder:
                config = AppConfig(
                    latitude=0, longitude=0, gathering_enabled=False,
                    priority_flights=priorities, pin=pin, closest_count=3,
                    single_duration_seconds=20, map_duration_seconds=10, list_duration_seconds=0,
                    single_dwell_seconds=10, flightradar_enabled=False, flightaware_enabled=False,
                    cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
                tracker = AircraftTracker()
                for hex_id, callsign, latitude in [('NORMAL', 'AAL300', .01),
                                                   ('PRI001', 'UAL100', .2),
                                                   ('PRI002', 'DAL200', .3)]:
                    tracker.update(Aircraft(hex_id, utcnow(), callsign=callsign,
                                            latitude=latitude, longitude=0))
                shutdown, display = threading.Event(), CaptureDisplay()
                clock = [0.0]
                def advance_clock(generation, timeout):
                    clock[0] += 10
                    if clock[0] >= 40:
                        shutdown.set()
                    return generation
                with patch('feederboard.core.runtime.AircraftTracker', return_value=tracker), \
                     patch('feederboard.led.app.time.monotonic', side_effect=lambda: clock[0]), \
                     patch.object(tracker, 'wait_for_change', side_effect=advance_clock), \
                     patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(_run_session(config, ControlState(config), 0, shutdown, display), 0)
                    network.assert_not_called()
                # t=0 and t=10: first single phase; t=20: map; t=30: next single phase.
                # An unchanged pinned flight needs no redraw at t=10.
                self.assertEqual(display.flight_ids, expected)

    def test_schedule_boundaries_overnight_and_override(self):
        for start, end, states in [('07:00', '22:00', [(6, False), (7, True), (21, True), (22, False)]),
                                   ('22:00', '07:00', [(6, True), (7, False), (21, False), (22, True)]),
                                   ('07:00', '07:00', [(0, True), (12, True)])]:
            config = AppConfig(schedule_enabled=True, schedule_start=start, schedule_end=end)
            for hour, expected in states:
                self.assertEqual(scheduled_on(config, datetime(2026, 1, 1, hour)), expected)
        control = ControlState(AppConfig(schedule_enabled=True))
        now = datetime(2026, 1, 1, 1)
        self.assertEqual(control.effective(now), dict(screen=False, gathering=False))
        control.set_overrides(dict(screen=True, gathering=False))
        self.assertEqual(control.effective(now), dict(screen=True, gathering=False))
        control.set_overrides(dict(screen=None))
        self.assertFalse(control.effective(now)['screen'])
        with self.assertRaises(ValueError):
            control.set_overrides(dict(screen='off'))

    def test_validation_cli_and_remote_access(self):
        for kwargs in [dict(web_port=0), dict(web_port=True), dict(schedule_start='25:00'),
                       dict(priority_flights=['<script>']), dict(web_token='bad\nvalue'), dict(web_enabled=True, web_host='0.0.0.0')]:
            with self.assertRaises(ValueError):
                AppConfig(**kwargs)
        config = AppConfig(**vars(build_parser().parse_args(['--web-enabled', '--web-port', '8090',
                           '--priority-flights', ' aa123,UAL8,AA123 ', '--no-screen-enabled'])))
        self.assertEqual(config.priority_flights, ('AA123', 'UAL8'))
        self.assertFalse(config.screen_enabled)
        self.assertEqual(config.web_port, 8090)

    def test_atomic_save_secrets_and_revision(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            control = ControlState(AppConfig(config=str(path)))
            control.update_config(dict(brightness=42, priority_flights=['aa123'], flightradar_api_key='secret'), 0)
            self.assertEqual(load_config(str(path))['brightness'], 42)
            self.assertEqual(load_config(str(path))['flightradar_api_key'], 'secret')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            snapshot = control.snapshot()
            self.assertNotIn('secret', json.dumps(snapshot['config']))
            self.assertTrue(snapshot['configured_secrets']['flightradar_api_key'])
            with self.assertRaises(ValueError):
                control.update_config(dict(brightness=1), 0)
            with self.assertRaises(ValueError):
                control.update_config(dict(brightness=101), 1)
            with patch('feederboard.core.control.os.replace', side_effect=OSError):
                with self.assertRaises(OSError):
                    control.update_config(dict(brightness=2), 1)
            self.assertEqual(control.config.brightness, 42)
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_priority_keeps_real_distance_all_priorities_and_expires(self):
        tracker = AircraftTracker()
        now = utcnow()
        for hex_id, callsign, lat in [('ABC001', 'UAL1', .01), ('ABC002', 'AAL123', 1), ('ABC003', 'DAL9', 2)]:
            tracker.update(Aircraft(hex_id, now, callsign=callsign, latitude=lat, longitude=0))
        selected = FilteredTracker(tracker, AppConfig(priority_flights=('AA123', 'DL9')))
        rows = selected.closest(0, 0, 1)
        self.assertEqual([row[0].callsign for row in rows], ['AAL123', 'DAL9'])
        self.assertGreater(rows[0][1], 50)
        with patch('feederboard.core.tracker.utcnow', return_value=now + timedelta(seconds=61)):
            self.assertEqual(selected.closest(0, 0, None), [])

    def test_friends_rank_above_standing_priorities_and_expire_without_reload(self):
        tracker = AircraftTracker()
        now = utcnow()
        for hex_id, callsign, latitude in [
            ('ABC001', 'DAL9', .01), ('ABC002', 'AF1', .1),
            ('ABC003', 'AAL123', .2), ('ABC004', 'UAL456', .3),
        ]:
            tracker.update(Aircraft(hex_id, now, callsign=callsign, latitude=latitude, longitude=0))
        selected = FilteredTracker(tracker, AppConfig(
            priority_flights=('AF1', 'UA456'), friends_flights={'AA123': 200, 'UA456': 200},
        ))
        with patch('feederboard.core.selection.time.time', return_value=199):
            self.assertEqual([a.callsign for a, _ in selected.closest(0, 0, 1)],
                             ['AAL123', 'UAL456', 'AF1'])
            self.assertEqual(selected.priority_kind(tracker.aircraft('ABC004')), 'friend')
        with patch('feederboard.core.selection.time.time', return_value=200):
            self.assertEqual([a.callsign for a, _ in selected.closest(0, 0, None)],
                             ['AF1', 'UAL456', 'DAL9', 'AAL123'])
            self.assertEqual(selected.priority_kind(tracker.aircraft('ABC004')), 'priority')

    def test_paused_transport_does_not_reserve_budget_or_request(self):
        from feederboard.core.providers import ApiTransport
        database = Mock()
        transport = ApiTransport(database, request_allowed=lambda: False)
        with patch('feederboard.core.providers.urlopen') as network:
            self.assertIsNone(transport.get(None, 'fr24', 'flight'))
        database.reserve_request.assert_not_called()
        network.assert_not_called()

    def test_observation_totals_survive_settings_changes(self):
        control = ControlState(AppConfig())
        tracker = AircraftTracker()
        tracker.observer = control.observe
        tracker.update(Aircraft('ABC123', utcnow(), callsign='AAL123', altitude_ft=20000))
        tracker.update(Aircraft('ABC123', utcnow(), altitude_ft=21000))
        stats = control.snapshot()['stats']
        self.assertEqual((stats['messages'], stats['unique_aircraft'], stats['unique_flights']), (2, 1, 1))
        self.assertEqual(stats['max_altitude_ft'], 21000)
        self.assertEqual(stats['recent'][0]['callsign'], 'AAL123')

    def test_paused_runtime_does_no_network_and_blanks_screen(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(gathering_enabled=False, screen_enabled=False, scene='list', once=True,
                               cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
            control, display = ControlState(config), CaptureDisplay()
            with patch('feederboard.core.runtime.receive_forever') as receiver, \
                 patch('feederboard.core.providers.urlopen') as network:
                self.assertEqual(_run_session(config, control, 0, threading.Event(), display), 0)
            receiver.assert_not_called()
            network.assert_not_called()
            self.assertTrue(display.frames)
            self.assertFalse(any(any(any(color) for color in row) for row in display.frames[-1].pixels))
            self.assertFalse(control.snapshot()['status']['metadata']['alive'])

    def test_runtime_error_keeps_panel_available_for_correction(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(web_enabled=True, config=str(Path(folder) / 'config.yaml'))
            control = ControlState(config)
            publish = control.publish
            def correct_error(status):
                publish(status)
                if status.get('error'):
                    control.update_config({'brightness': 42}, control.revision)
            with patch('feederboard.led.app.ControlState', return_value=control), \
                 patch('feederboard.led.app.ControlServer') as server, \
                 patch('feederboard.led.app.TerminalDisplay', return_value=CaptureDisplay()), \
                 patch('feederboard.led.app._run_session', side_effect=[OSError('bad cache path'), 0]) as session, \
                 patch.object(control, 'publish', side_effect=correct_error), \
                 self.assertLogs('feederboard.led.app', 'ERROR'):
                self.assertEqual(run(config), 0)
            self.assertEqual(session.call_count, 2)
            self.assertEqual(session.call_args.args[0].brightness, 42)
            server.assert_called_once()
            server.return_value.close.assert_called_once()

    def test_gathering_override_restarts_session_and_stops_receiver(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
            control, display = ControlState(config), CaptureDisplay()
            stopped = threading.Event()
            def receiver(tracker, host, port, stop, reconnect, health):
                control.set_overrides({'gathering': False})
                stop.wait(2)
                if stop.is_set():
                    stopped.set()
            with patch('feederboard.core.runtime.receive_forever', side_effect=receiver):
                self.assertEqual(_run_session(config, control, 0, threading.Event(), display), -1)
            self.assertTrue(stopped.is_set())


class WebTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        config = AppConfig(web_enabled=True, web_port=port, web_token='test-token',
                           config=str(Path(self.folder.name) / 'settings.json'))
        self.control = ControlState(config)
        self.server = ControlServer(self.control)
        self.addCleanup(self.server.close)
        self.port = port

    def request(self, path, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            supplied = {'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'}
            supplied.update(headers or {})
            connection.request('GET' if body is None else 'POST', path,
                               body=None if body is None else json.dumps(body), headers=supplied)
            response = connection.getresponse()
            self.response_headers = dict(response.getheaders())
            return response.status, response.read().decode()
        finally:
            connection.close()

    def test_page_and_authenticated_state_never_expose_secrets(self):
        code, body = self.request('/')
        self.assertEqual(code, 200)
        self.assertIn('Feederboard', body)
        self.assertNotIn('test-token', body)
        code, body = self.request('/api/state')
        self.assertEqual(code, 200)
        self.assertNotIn('test-token', body)
        self.assertEqual(self.request('/api/state', headers={'Authorization': ''})[0], 401)
        self.assertEqual(self.request('/', headers={'Host': 'attacker.example'})[0], 403)

    def test_bearer_token_creates_a_30_day_authenticated_session(self):
        self.assertEqual(self.request('/api/state')[0], 200)
        cookie = self.response_headers['Set-Cookie']
        self.assertIn('Max-Age=2592000', cookie)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.assertIn('Path=/', cookie)
        session = cookie.split(';', 1)[0]
        self.assertEqual(self.request('/api/state', headers={'Authorization': '', 'Cookie': session})[0], 200)
        self.assertEqual(self.request('/api/state', headers={'Authorization': '', 'Cookie': 'feederboard_session=invalid'})[0], 401)

    def test_write_validation_origin_and_live_controls(self):
        self.assertEqual(self.request('/api/control', {'screen': False}, {'Origin': 'http://attacker.example'})[0], 403)
        self.assertEqual(self.request('/api/control', {'screen': False}, {'Authorization': ''})[0], 401)
        self.assertTrue(self.control.effective()['screen'])
        self.assertEqual(self.request('/api/control', {'screen': False})[0], 200)
        self.assertFalse(self.control.effective()['screen'])
        self.assertEqual(self.request('/api/config', {'config': {'brightness': -1}, 'revision': 0})[0], 400)
        self.assertEqual(self.request('/api/config', {'config': {'map_zoom_levels': []}, 'revision': 0})[0], 400)
        self.assertEqual(self.request('/api/config', {'config': {'brightness': 50}, 'revision': 0})[0], 200)
        self.assertEqual(self.control.config.brightness, 50)
        self.assertEqual(self.request('/api/config', {'config': {'brightness': 60}, 'revision': 0})[0], 400)

    def test_override_objects_roundtrip_through_web_and_saved_config(self):
        settings = {'airport_overrides': {'KDCA': 'DCA'},
                    'airline_color_overrides': {'DAL': [230, 55, 80]}, 'map_api_lookups': True}
        self.assertEqual(self.request('/api/config', {'config': settings, 'revision': 0})[0], 200)
        code, body = self.request('/api/state')
        self.assertEqual(code, 200)
        current = json.loads(body)['config']
        saved = config_yaml().load(Path(self.control.config.config).read_text())
        for name, value in settings.items():
            self.assertEqual(current[name], value)
            self.assertEqual(saved[name], value)
        invalid = {'airline_color_overrides': {'DAL': [256, 0, 0]}}
        self.assertEqual(self.request('/api/config', {'config': invalid, 'revision': 1})[0], 400)
        self.assertEqual(self.control.config.airline_color_overrides, {'DAL': (230, 55, 80)})
