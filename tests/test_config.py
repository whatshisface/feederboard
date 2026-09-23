import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feederboard.config import load_config


class ConfigTests(unittest.TestCase):
    def test_loads_known_values_and_ignores_unknown_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({
                "host": "receiver", "dwell_seconds": 12,
                "flightradar_api_key": "token",
                "cache_database_file": "custom.sqlite3", "unknown": True,
            }))
            self.assertEqual(load_config(str(path)), {
                "host": "receiver", "dwell_seconds": 12,
                "flightradar_api_key": "token",
                "cache_database_file": "custom.sqlite3",
            })
