from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from feederboard.led.app import run
from feederboard.core.config import AppConfig
from feederboard.core.diagnostics import diagnose, write_status
from feederboard.led.display import Matrix, MatrixDisplay, api_error_size, draw_overview
from feederboard.core.models import Aircraft, utcnow
from feederboard.led.preferences import brightness_at
from feederboard.core.receiver import FeedHealth, replay_forever, replay_records
from feederboard.core.selection import FilteredTracker
from feederboard.core.tracker import AircraftTracker
from test_reliability import message
import threading


class CaptureDisplay(MatrixDisplay):
    def __init__(self):
        self.frames = []
        self.closed = False
        self.flight_ids = []

    def render(self, frame):
        self.flight_ids.append(frame.aircraft.hex_id)
        super().render(frame)

    def _render_matrix(self, matrix):
        self.frames.append(matrix)

    def close(self):
        self.closed = True


class DisplayPreferenceTests(unittest.TestCase):
    def test_night_brightness_handles_midnight_and_boundaries(self):
        config = AppConfig(night_enabled=True, brightness=80, night_brightness=10)
        for hour, expected in [(21, 80), (22, 10), (0, 10), (6, 10), (7, 80)]:
            self.assertEqual(brightness_at(config, datetime(2026, 1, 1, hour)), expected)
        self.assertEqual(brightness_at(AppConfig(night_enabled=False), datetime(2026, 1, 1, 23)), 100)
        self.assertEqual(brightness_at(AppConfig(night_enabled=True, night_start='12:00', night_end='14:00'),
                                       datetime(2026, 1, 1, 13)), 20)

    def test_brightness_and_health_overlay_do_not_mutate_source_frame(self):
        display = CaptureDisplay()
        display.brightness = 50
        display.status_color = (200, 0, 0)
        display.api_error_width = api_error_size('flightradar24: HTTP 401')
        source = Matrix()
        source.rect(0, 0, 128, 64, (100, 80, 60))
        display.render_matrix(source)
        self.assertEqual(source.pixels[0][127], (100, 80, 60))
        self.assertEqual(display.frames[0].pixels[10][10], (50, 40, 30))
        self.assertEqual(display.frames[0].pixels[0][127], (100, 0, 0))
        self.assertEqual(display.frames[0].pixels[0][126], (50, 40, 30))
        self.assertEqual(display.frames[0].pixels[1][127], (50, 40, 30))
        self.assertEqual(display.frames[0].pixels[0][123], (128, 0, 110))
        display.status_color = None
        display.brightness = 100
        display.render_matrix(source)
        self.assertEqual(display.frames[-1].pixels[0][127], (100, 80, 60))
        self.assertEqual(display.frames[-1].pixels[0][123], (255, 0, 220))
        display.api_error_width = api_error_size(None)
        display.render_matrix(source)
        self.assertEqual(display.frames[-1].pixels, source.pixels)

    def test_api_error_overlay_uses_one_pixel_for_transient_failures(self):
        display = CaptureDisplay()
        display.status_color = (200, 0, 0)
        for error, pixels in (
            ('Airframes: TimeoutError', 1),
            ('flightradar24: URLError', 1),
            ('FR24 usage check failed: HTTP 503', 1),
            ('Airframes: HTTP 429', 1),
            ('flightaware: HTTP 403', 4),
            ('result budget reached', 4),
            (None, 0),
        ):
            with self.subTest(error=error):
                display.api_error_width = api_error_size(error)
                display.render_matrix(Matrix())
                frame = display.frames[-1]
                self.assertEqual(sum(row.count((255, 0, 220)) for row in frame.pixels), pixels)
                self.assertEqual(frame.pixels[0][127], (200, 0, 0))

    def test_map_details_add_trail_without_heading_or_labels(self):
        aircraft = Aircraft('ABC123', utcnow(), latitude=39.0, longitude=-77.0,
                            track_deg=90, trail=((38.9, -77.2), (39, -77)))
        plain = draw_overview([(aircraft, (255, 0, 0))], 38.8, -77, 30)
        detailed = draw_overview([(aircraft, (255, 0, 0))], 38.8, -77, 30, details=True)
        aircraft.track_deg = None
        self.assertEqual(
            detailed.pixels,
            draw_overview([(aircraft, (255, 0, 0))], 38.8, -77, 30, details=True).pixels,
        )
        self.assertNotEqual(plain.pixels, detailed.pixels)
        self.assertEqual(
            draw_overview([], 38.8, -77, 30, details=True).pixels,
            draw_overview([], 38.8, -77, 30).pixels,
        )
        red_pixels = lambda matrix: sum(r > 0 and g == 0 and b == 0 for row in matrix.pixels for r, g, b in row)
        self.assertGreater(red_pixels(detailed), red_pixels(plain))
        red_intensities = [r for row in detailed.pixels for r, g, b in row if r > 0 and g == 0 and b == 0]
        self.assertEqual(red_intensities.count(255), 1)
        self.assertLess(max(value for value in red_intensities if value < 255), 128)
        for radius, trails_visible in ((60, True), (60.1, False), (200, False)):
            with self.subTest(radius=radius):
                overview = draw_overview([(aircraft, (255, 0, 0))], 38.8, -77, radius)
                with_details = draw_overview([(aircraft, (255, 0, 0))], 38.8, -77, radius, details=True)
                self.assertEqual(with_details.pixels != overview.pixels, trails_visible)

    def test_airborne_altitude_distance_filters_and_pin(self):
        tracker = AircraftTracker()
        for hex_id, lat, altitude, ground in [('ABC123', .01, 10000, False), ('DEF456', .02, 200, True),
                                              ('ABC456', 3, 12000, False), ('DEF123', .03, None, None)]:
            tracker.update(Aircraft(hex_id, utcnow(), callsign='AAL123', latitude=lat, longitude=0,
                                    altitude_ft=altitude, on_ground=ground))
        view = FilteredTracker(tracker, AppConfig(latitude=0, longitude=0, airborne_only=True,
            min_altitude_ft=1000, max_altitude_ft=20000, max_distance_nm=10, pin='ABC123'))
        self.assertEqual([a.hex_id for a in view.all_aircraft()], ['ABC123'])
        self.assertEqual(view.pinned().hex_id, 'ABC123')
        self.assertIsNone(view.aircraft('DEF456'))

    def test_tracker_trail_is_bounded(self):
        tracker = AircraftTracker(trail_points=3)
        started = utcnow()
        for index in range(8):
            now = started + timedelta(seconds=index * 60)
            with patch('feederboard.core.tracker.utcnow', return_value=now):
                tracker.update(Aircraft('ABC123', now, latitude=index, longitude=0))
        self.assertEqual(tracker.aircraft('ABC123').trail, ((5, 0), (6, 0), (7, 0)))


class ReplayAndDiagnosticTests(unittest.TestCase):
    def test_timed_replay_and_malformed_offsets(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'replay.jsonl'
            path.write_text(json.dumps({'offset': 0, 'line': message()}) + '\n' +
                            json.dumps({'offset': 10, 'line': message(**{'11': 20000})}) + '\n')
            tracker, health = AircraftTracker(), FeedHealth()
            waits = []
            stop = threading.Event()
            stop.wait = lambda delay: waits.append(delay) or False
            with patch('feederboard.core.receiver.time.monotonic', return_value=100):
                replay_forever(tracker, path, stop, health, speed=2)
            self.assertEqual(waits, [0, 5])
            self.assertEqual(tracker.aircraft('ABC123').altitude_ft, 20000)
            self.assertTrue(health.finished)
            path.write_text('{"offset": -1, "line": "MSG"}\n')
            with self.assertRaises(ValueError):
                list(replay_records(path, 1))

    def test_diagnostics_are_read_only_and_exclude_credentials(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'missing.db'
            status = Path(directory) / 'status.json'
            write_status(status, {'running': True, 'feed': {'connected': True}})
            config = AppConfig(cache_database_file=str(database), status_file=str(status), flightradar_api_key='SECRET-TOKEN')
            report = diagnose(config)
            self.assertTrue(report['status']['running'])
            self.assertNotIn('SECRET-TOKEN', json.dumps(report))
            self.assertFalse(database.exists())
            self.assertFalse(Path(str(status) + '.tmp').exists())

    def test_runtime_replay_disables_network_and_exits_cleanly(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'sample.sbs'
            path.write_text(message() + '\n' + message(**{'14': 39}) + '\n')
            display = CaptureDisplay()
            config = AppConfig(replay=str(path), replay_interval=.001,
                cache_database_file=str(Path(directory) / 'cache.db'),
                status_file=str(Path(directory) / 'status.json'), flightradar_api_key='EXAMPLE')
            with patch('feederboard.led.app.TerminalDisplay', return_value=display), \
                 patch('feederboard.core.providers.urlopen', side_effect=AssertionError('offline replay used network')) as network, \
                 patch('feederboard.core.receiver.socket.create_connection', side_effect=AssertionError('offline replay used receiver')) as receiver:
                self.assertEqual(run(config), 0)
            network.assert_not_called()
            receiver.assert_not_called()
            self.assertTrue(display.frames)
            self.assertTrue(display.closed)
            self.assertIn('ABC123', display.flight_ids)
            status = json.loads(Path(config.status_file).read_text())
            self.assertFalse(status['running'])
            self.assertFalse(status['metadata']['alive'])
            self.assertEqual(status['metadata']['failures'], 0)
            self.assertEqual(status['display']['backend'], 'CaptureDisplay')
            self.assertGreater(status['display']['renders'], 0)
            self.assertGreater(status['display']['lit_pixels'], 0)

    def test_runtime_supports_all_fixed_scenes(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'sample.sbs'
            path.write_text(message() + '\n')
            for scene in ('single', 'map', 'list'):
                with self.subTest(scene=scene):
                    display = CaptureDisplay()
                    with patch('feederboard.led.app.TerminalDisplay', return_value=display):
                        code = run(AppConfig(replay=str(path), scene=scene, cache_database_file=str(Path(directory) / 'cache.db'), status_file=''))
                    self.assertEqual(code, 0)
                    self.assertTrue(display.frames)
                    self.assertTrue(display.closed)

    def test_pin_selects_target_over_nearer_aircraft(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'sample.sbs'
            path.write_text(message() + '\n' + message(**{'4': 'DEF456', '14': '39'}) + '\n')
            display = CaptureDisplay()
            config = AppConfig(replay=str(path), replay_interval=.001, pin='DEF456',
                               cache_database_file=str(Path(directory) / 'cache.db'), status_file='')
            with patch('feederboard.led.app.TerminalDisplay', return_value=display):
                self.assertEqual(run(config), 0)
            self.assertEqual(display.flight_ids[-1], 'DEF456')

    def test_replay_error_records_stopped_state_and_cleans_up(self):
        with TemporaryDirectory() as directory:
            display = CaptureDisplay()
            config = AppConfig(replay=str(Path(directory) / 'missing.sbs'),
                cache_database_file=str(Path(directory) / 'cache.db'),
                status_file=str(Path(directory) / 'status.json'))
            with patch('feederboard.led.app.TerminalDisplay', return_value=display), self.assertLogs('feederboard.core.receiver', 'ERROR'):
                self.assertEqual(run(config), 1)
            status = json.loads(Path(config.status_file).read_text())
            self.assertFalse(status['running'])
            self.assertFalse(status['metadata']['alive'])
            self.assertTrue(status['feed']['error'])
            self.assertTrue(display.closed)
