import io
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from feederboard.screen.tiles import TileCache, PNG_SIGNATURE, MAX_TILE_BYTES, _cache_policy

PNG = PNG_SIGNATURE + b'test image payload'


def response(headers=None, png=PNG):
    reply = Mock()
    reply.__enter__ = Mock(return_value=reply)
    reply.__exit__ = Mock(return_value=False)
    reply.read.return_value = png
    reply.headers = headers or {}
    return reply


class TileCacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'tiles.sqlite3'
        self.cache = TileCache(self.path)
        self.addCleanup(self.cache.close)

    def test_lazy_persistent_cache_and_identifying_headers(self):
        self.assertFalse(self.path.exists())
        with patch('feederboard.screen.tiles.urlopen', return_value=response({'Cache-Control': 'max-age=3600'})) as fetch:
            self.assertEqual(self.cache.get(2, 1, 1), (PNG, 3600))
            self.assertEqual(self.cache.get(2, 1, 1)[0], PNG)
            self.assertEqual(fetch.call_count, 1)
            request = fetch.call_args.args[0]
            self.assertEqual(request.full_url, 'https://tile.openstreetmap.org/2/1/1.png')
            self.assertIn('feederboard-screen', request.get_header('User-agent'))
        self.cache.close()
        second = TileCache(self.path)
        self.addCleanup(second.close)
        with patch('feederboard.screen.tiles.urlopen') as fetch:
            self.assertEqual(second.get(2, 1, 1)[0], PNG)
            fetch.assert_not_called()

    def test_conditional_revalidation_304(self):
        with patch('feederboard.screen.tiles.time.time', return_value=100), patch(
                'feederboard.screen.tiles.urlopen', return_value=response({'Cache-Control': 'max-age=1', 'ETag': 'v1'})):
            self.cache.get(1, 0, 0)
        not_modified = HTTPError('https://tiles/1/0/0.png', 304, 'Not modified',
                                 {'Cache-Control': 'max-age=120'}, io.BytesIO())
        with patch('feederboard.screen.tiles.time.time', return_value=103), patch(
                'feederboard.screen.tiles.urlopen', side_effect=not_modified) as fetch:
            self.assertEqual(self.cache.get(1, 0, 0), (PNG, 120))
            self.assertEqual(fetch.call_args.args[0].get_header('If-none-match'), 'v1')

    def test_outage_uses_stale_and_cools_down(self):
        with patch('feederboard.screen.tiles.time.time', return_value=100), patch(
                'feederboard.screen.tiles.urlopen', return_value=response({'Cache-Control': 'max-age=1'})):
            self.cache.get(1, 0, 0)
        with patch('feederboard.screen.tiles.time.time', return_value=103), patch(
                'feederboard.screen.tiles.urlopen', side_effect=OSError('offline')) as fetch:
            self.assertEqual(self.cache.get(1, 0, 0), (PNG, 0))
            self.assertEqual(self.cache.get(1, 0, 0), (PNG, 0))
            self.assertEqual(fetch.call_count, 1)

    def test_no_store_is_not_persisted_and_no_cache_requires_validation(self):
        with patch('feederboard.screen.tiles.urlopen', return_value=response({'Cache-Control': 'no-store'})) as fetch:
            self.cache.get(1, 0, 0)
            self.cache.get(1, 0, 0)
            self.assertEqual(fetch.call_count, 2)
        with patch('feederboard.screen.tiles.urlopen', return_value=response({'Cache-Control': 'no-cache'})):
            self.cache.get(1, 0, 0)
        with patch('feederboard.screen.tiles.urlopen', side_effect=OSError('offline')):
            with self.assertRaises(OSError):
                self.cache.get(1, 0, 0)

    def test_invalid_image_and_coordinates(self):
        for values in [(-1, 0, 0), (20, 0, 0), (1, 2, 0), (1, 0, -1), (True, 0, 0)]:
            with self.subTest(values=values), self.assertRaises(OSError):
                self.cache.get(*values)
        for index, png in enumerate((b'HTML error', PNG_SIGNATURE + b'x' * MAX_TILE_BYTES)):
            with patch('feederboard.screen.tiles.urlopen', return_value=response(png=png)):
                with self.assertRaises(OSError):
                    self.cache.get(2, index, 0)

    def test_duplicate_concurrent_downloads_are_deduplicated(self):
        results = []
        def fetch(*args, **kwargs):
            time.sleep(.05)
            return response()
        with patch('feederboard.screen.tiles.urlopen', side_effect=fetch) as network:
            threads = [threading.Thread(target=lambda: results.append(self.cache.get(1, 0, 0))) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=3)
            self.assertEqual(network.call_count, 1)
            self.assertEqual(len(results), 8)

    def test_cache_namespaces_and_closed_cache(self):
        with patch('feederboard.screen.tiles.urlopen', return_value=response()):
            self.cache.get(0, 0, 0)
        other = TileCache(self.path, 'https://example.org/{z}/{x}/{y}.png')
        self.addCleanup(other.close)
        with patch('feederboard.screen.tiles.urlopen', side_effect=OSError('offline')):
            with self.assertRaises(OSError):
                other.get(0, 0, 0)
        self.cache.close()
        with self.assertRaises(OSError):
            self.cache.get(0, 0, 0)

    def test_http_cache_policy(self):
        self.assertEqual(_cache_policy({}, 100), (100 + 7*86400, True, True))
        self.assertEqual(_cache_policy({'cache-control': 'max-age=60', 'age': '20'}, 100), (140, True, True))
        self.assertEqual(_cache_policy({'cache-control': 'max-age=60, must-revalidate'}, 100), (160, True, False))
        self.assertEqual(_cache_policy({'expires': 'Thu, 01 Jan 1970 00:03:20 GMT', 'age': '20'}, 100), (200, True, True))


if __name__ == '__main__':
    unittest.main()
