import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feederboard.core.config import AppConfig, build_parser, load_config


class ConfigTests(unittest.TestCase):
    def test_loads_validated_known_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(json.dumps({
                "host": "receiver", "single_dwell_seconds": 12,
                "list_duration_seconds": 15,
                "list_page_count": 4,
                "list_api_lookups": True,
                "map_zoom_levels": [1, 2, 4],
                "flightradar_api_key": "token",
                "flightradar_enabled": False,
                "flightaware_enabled": True,
                "cache_database_file": "custom.sqlite3",
            }))
            self.assertEqual(load_config(str(path)), {
                "host": "receiver", "single_dwell_seconds": 12,
                "list_duration_seconds": 15,
                "list_page_count": 4,
                "list_api_lookups": True,
                "map_zoom_levels": (1.0, 2.0, 4.0),
                "flightradar_api_key": "token",
                "flightradar_enabled": False,
                "flightaware_enabled": True,
                "cache_database_file": "custom.sqlite3",
            })

    def test_map_background_brightness_from_json(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yaml'
            path.write_text(json.dumps({'map_background_brightness': 250}))
            args = build_parser(load_config(str(path))).parse_args([])
            self.assertEqual(args.map_background_brightness, 250)
        self.assertNotIn('--map-background-brightness', build_parser().format_help())
        for value in (-1, 1001, float('nan'), True, '50'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                AppConfig(map_background_brightness=value)

    def test_yaml_comments_native_types_and_nested_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yaml'
            path.write_text('''# Receiver location
latitude: 40.5  # Decimal degrees
schedule_start: "07:00"
night_enabled: true
min_altitude_ft: null
map_zoom_levels: [1, 2.5, 4]
priority_flights: [AA123, DL456]
airport_overrides: {KDCA: DCA}
airline_color_overrides:
  DAL: [230, 55, 80]
''')
            values = load_config(str(path), required=True)
            self.assertEqual(values['latitude'], 40.5)
            self.assertEqual(values['schedule_start'], '07:00')
            self.assertIs(values['night_enabled'], True)
            self.assertIsNone(values['min_altitude_ft'])
            self.assertEqual(values['map_zoom_levels'], (1, 2.5, 4))
            self.assertEqual(values['priority_flights'], ('AA123', 'DL456'))
            self.assertEqual(values['airline_color_overrides'], {'DAL': (230, 55, 80)})

    def test_yaml_rejects_invalid_documents_and_types_without_echoing_secrets(self):
        cases = [
            'brightness: 50\nbrightness: 70\n',
            '- brightness\n- 50\n',
            'brightness: "50"\n',
            'screen_enabled: "false"\n',
            'brightness: .nan\n',
            'night_start: 2026-10-30\n',
            'flightradar_api_key: [private-token\n',
            'host: !!python/object/apply:os.system [private-token]\n',
            'host: receiver\n---\nport: 30003\n',
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yaml'
            for contents in cases:
                with self.subTest(contents=contents):
                    path.write_text(contents)
                    with self.assertRaises(SystemExit) as raised:
                        load_config(str(path), required=True)
                    self.assertNotIn('private-token', str(raised.exception))

    def test_example_documents_all_user_settings_and_loads_with_defaults(self):
        from dataclasses import asdict
        path = Path(__file__).resolve().parents[1] / 'feederboard.example.yaml'
        values = load_config(str(path), required=True)
        defaults = asdict(AppConfig())
        defaults.pop('config')  # Selected by --config rather than inside the file.
        self.assertEqual(set(values), set(defaults))
        self.assertEqual(AppConfig(**values), AppConfig())
        lines = path.read_text().splitlines()
        for index, line in enumerate(lines):
            if line and not line.startswith(('#', ' ', '-')):
                self.assertTrue(lines[index - 1].startswith('# '), line)

    def test_browser_save_preserves_yaml_comments_quotes_order_and_permissions(self):
        from feederboard.core.control import ControlState
        import stat
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yaml'
            path.write_text('''# My board
host: "receiver.local"  # SBS server
# Adjust overall light output.
brightness: 50  # Percent
night_start: "22:00"
airline_color_overrides:
  # Delta accent
  DAL: [230, 55, 80]
''')
            control = ControlState(AppConfig(**load_config(str(path)), config=str(path)))
            control.update_config({'brightness': 42, 'map_zoom_levels': [1, 2.5]}, 0)
            saved = path.read_text()
            for fragment in ('# My board', '# SBS server', '# Percent', '# Delta accent',
                             '# Adjust overall light output.', 'host: "receiver.local"',
                             'night_start: "22:00"'):
                self.assertIn(fragment, saved)
            self.assertLess(saved.index('host:'), saved.index('brightness:'))
            self.assertEqual(load_config(str(path))['brightness'], 42)
            self.assertEqual(load_config(str(path))['map_zoom_levels'], (1, 2.5))
            self.assertNotIn('!!python', saved)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_browser_save_does_not_overwrite_malformed_external_edits(self):
        from feederboard.core.control import ControlState
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yaml'
            control = ControlState(AppConfig(config=str(path)))
            path.write_text('brightness: [private-token\n')
            with self.assertRaises(ValueError) as raised:
                control.update_config({'brightness': 42}, 0)
            self.assertNotIn('private-token', str(raised.exception))
            self.assertEqual(path.read_text(), 'brightness: [private-token\n')
            self.assertEqual(control.revision, 0)
            self.assertEqual(control.config.brightness, 100)
