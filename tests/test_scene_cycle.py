from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from feederboard.led.app import _run_session
from feederboard.core.config import AppConfig, build_parser, validate_values
from feederboard.core.control import ControlState
from test_features import CaptureDisplay


class SceneCycleTests(unittest.TestCase):
    def test_legacy_json_names_migrate_to_new_settings(self):
        values = validate_values({'overview_interval_seconds': 40, 'overview_duration_seconds': 0,
                                  'overview_radius_miles': 100, 'overview_zoom_levels': [1, 3],
                                  'dwell_seconds': 8, 'scene': 'overview'})
        self.assertEqual(values, dict(single_duration_seconds=40, map_duration_seconds=0,
            map_radius_miles=100, map_zoom_levels=(1., 3.), single_dwell_seconds=8, scene='map'))
        with self.assertRaises(ValueError):
            validate_values({'overview_interval_seconds': 40, 'single_duration_seconds': 20})

    def test_new_cli_and_zero_phase_validation(self):
        config = AppConfig(**vars(build_parser().parse_args(['--single-duration-seconds', '0',
            '--map-duration-seconds', '0', '--list-duration-seconds', '0', '--scene', 'single'])))
        self.assertEqual(config.single_duration_seconds, 0)
        for field in ('single_duration_seconds', 'map_duration_seconds', 'list_duration_seconds'):
            with self.assertRaises(ValueError):
                AppConfig(**{field: -1})

    def test_runtime_repeats_single_map_list_without_waiting_for_flight_dwell(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(gathering_enabled=False, single_duration_seconds=.06,
                map_duration_seconds=.06, list_duration_seconds=.06, single_dwell_seconds=100,
                cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
            shutdown = threading.Event()
            scenes = []
            display = CaptureDisplay()
            def single(*_):
                scenes.append('single')
                if len(scenes) >= 4:
                    shutdown.set()
            display.render_waiting = single
            display.render_overview = lambda *_: scenes.append('map')
            display.render_flight_list = lambda *_, **__: scenes.append('list')
            timer = threading.Timer(3, shutdown.set)
            timer.start()
            try:
                self.assertEqual(_run_session(config, ControlState(config), 0, shutdown, display), 0)
            finally:
                timer.cancel()
            self.assertEqual(scenes, ['single', 'map', 'list', 'single'])

    def test_list_page_count_caps_rows_and_divides_duration_equally(self):
        for aircraft_count, page_count, rows, seconds in [(15, 3, 15, 2 / 3),
                (15, 2, 10, 1), (5, 4, 5, 2), (0, 4, 0, 2)]:
            with self.subTest(aircraft=aircraft_count, pages=page_count), TemporaryDirectory() as folder:
                config = AppConfig(gathering_enabled=False, single_duration_seconds=0,
                    map_duration_seconds=0, list_duration_seconds=2, list_page_count=page_count, once=True,
                    cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
                from feederboard.led.scenes import FlightListSnapshot
                snapshots = []
                def make_snapshot(flights, started_at, page_seconds):
                    snapshots.append((len(flights), page_seconds))
                    return FlightListSnapshot((), started_at, page_seconds)
                from feederboard.core.models import Aircraft, utcnow
                from feederboard.core.tracker import AircraftTracker
                tracker = AircraftTracker()
                for index in range(aircraft_count):
                    tracker.update(Aircraft(f'ABC{index:03}', utcnow(), latitude=0.1, longitude=0))
                with patch('feederboard.core.runtime.AircraftTracker', return_value=tracker), \
                     patch('feederboard.led.app.FlightListSnapshot', side_effect=make_snapshot):
                    _run_session(config, ControlState(config), 0, threading.Event(), CaptureDisplay())
                self.assertEqual(snapshots, [(rows, seconds)])

    def test_page_count_validation_cli_and_legacy_conversion(self):
        self.assertEqual(validate_values({'list_page_seconds': 4, 'list_duration_seconds': 20}),
                         {'list_page_count': 5, 'list_duration_seconds': 20})
        self.assertEqual(validate_values({'list_page_seconds': 6, 'list_duration_seconds': 20})['list_page_count'], 4)
        self.assertEqual(build_parser().parse_args(['--list-page-count', '3']).list_page_count, 3)
        for value in (0, -1, 1.5, True):
            with self.assertRaises(ValueError):
                AppConfig(list_page_count=value)

    def test_all_disabled_blanks_display_even_with_fixed_scene(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(gathering_enabled=False, single_duration_seconds=0,
                map_duration_seconds=0, list_duration_seconds=0, scene='map', once=True,
                cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
            display, control = CaptureDisplay(), ControlState(config)
            _run_session(config, control, 0, threading.Event(), display)
            self.assertEqual(control.snapshot()['status']['scene'], 'off')
            self.assertTrue(display.frames)
            self.assertFalse(any(any(any(pixel) for pixel in row) for row in display.frames[-1].pixels))
