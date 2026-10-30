import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feederboard.core.config import AppConfig, build_parser, load_config


class ConfigTests(unittest.TestCase):
    def test_loads_validated_known_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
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
            path = Path(directory) / 'config.json'
            path.write_text(json.dumps({'map_background_brightness': 250}))
            args = build_parser(load_config(str(path))).parse_args([])
            self.assertEqual(args.map_background_brightness, 250)
        self.assertNotIn('--map-background-brightness', build_parser().format_help())
        for value in (-1, 1001, float('nan'), True, '50'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                AppConfig(map_background_brightness=value)
