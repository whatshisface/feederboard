import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from feederboard.screen.tiles import TileCache, PNG_SIGNATURE, MAX_TILE_BYTES, DEFAULT_CACHE_SECONDS, _cache_policy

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
        self.cache = TileCache(self.path, cache_seconds=0)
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

    def test_year_override_replaces_provider_freshness_but_preserves_cache_directives(self):
        headers = {'cache-control': 'max-age=604800', 'age': '200', 'expires': 'Thu, 01 Jan 1970 00:00:00 GMT'}
        self.assertEqual(_cache_policy(headers, 100, DEFAULT_CACHE_SECONDS), (100 + 31536000, True, True))
        self.assertEqual(_cache_policy({'cache-control': 'no-store'}, 100, DEFAULT_CACHE_SECONDS), (100, False, False))
        self.assertEqual(_cache_policy({'cache-control': 'no-cache'}, 100, DEFAULT_CACHE_SECONDS), (100, True, False))
        self.assertEqual(_cache_policy({'cache-control': 'max-age=60, must-revalidate'}, 100, DEFAULT_CACHE_SECONDS),
                         (100 + 31536000, True, False))

    def test_year_expiry_revalidates_without_extending_lifetime_on_reads(self):
        cache = TileCache(self.path)
        self.addCleanup(cache.close)
        with patch('feederboard.screen.tiles.time.time', return_value=100), patch(
                'feederboard.screen.tiles.urlopen', return_value=response({'Cache-Control': 'max-age=604800', 'ETag': 'v1'})):
            self.assertEqual(cache.get(1, 0, 0), (PNG, 31536000))
        with patch('feederboard.screen.tiles.time.time', return_value=100 + 30*86400), patch(
                'feederboard.screen.tiles.urlopen') as fetch:
            self.assertEqual(cache.get(1, 0, 0), (PNG, 335*86400))
            fetch.assert_not_called()
        not_modified = HTTPError('https://tiles/1/0/0.png', 304, 'Not modified',
                                 {'Cache-Control': 'max-age=604800'}, io.BytesIO())
        with patch('feederboard.screen.tiles.time.time', return_value=101 + 31536000), patch(
                'feederboard.screen.tiles.urlopen', side_effect=not_modified) as fetch:
            self.assertEqual(cache.get(1, 0, 0), (PNG, 31536000))
            self.assertEqual(fetch.call_args.args[0].get_header('If-none-match'), 'v1')
        cache.close()
        # A later configuration can restore the original provider expiry.
        provider_cache = TileCache(self.path, cache_seconds=0)
        self.addCleanup(provider_cache.close)
        with patch('feederboard.screen.tiles.time.time', return_value=102 + 31536000), patch(
                'feederboard.screen.tiles.urlopen') as fetch:
            self.assertEqual(provider_cache.get(1, 0, 0), (PNG, 604799))
            fetch.assert_not_called()

    def test_existing_legacy_tiles_gain_year_lifetime_without_redownload(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE tiles (namespace TEXT,z INTEGER,x INTEGER,y INTEGER,png BLOB,headers TEXT,'
                       'expires REAL,stale_allowed INTEGER,used REAL,PRIMARY KEY(namespace,z,x,y))')
            db.execute('INSERT INTO tiles VALUES (?,?,?,?,?,?,?,?,?)',
                       (self.cache._namespace, 1, 0, 0, PNG, json.dumps({'cache-control': 'max-age=604800', 'age': '20'}),
                        100 + 604800 - 20, 1, 50000))
            db.commit()
        cache = TileCache(self.path)
        self.addCleanup(cache.close)
        with patch('feederboard.screen.tiles.time.time', return_value=100 + 8*86400), patch(
                'feederboard.screen.tiles.urlopen') as fetch:
            self.assertEqual(cache.get(1, 0, 0), (PNG, 357*86400))
            fetch.assert_not_called()
        cache.close()
        reopened = TileCache(self.path)
        self.addCleanup(reopened.close)
        with patch('feederboard.screen.tiles.time.time', return_value=100 + 30*86400), patch(
                'feederboard.screen.tiles.urlopen') as fetch:
            self.assertEqual(reopened.get(1, 0, 0), (PNG, 335*86400))
            fetch.assert_not_called()

    def test_configurable_capacity_evicts_least_recently_used_tiles(self):
        cache = TileCache(self.path, max_tiles=3)
        self.addCleanup(cache.close)
        with patch('feederboard.screen.tiles.urlopen', return_value=response()):
            for x in range(3):
                with patch('feederboard.screen.tiles.time.time', return_value=x+1):
                    cache.get(3, x, 0)
            with patch('feederboard.screen.tiles.time.time', return_value=4):
                cache.get(3, 0, 0)
            with patch('feederboard.screen.tiles.time.time', return_value=5):
                cache.get(3, 3, 0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual({row[0] for row in db.execute('SELECT x FROM tiles')}, {0, 2, 3})
        cache.close()
        smaller = TileCache(self.path, max_tiles=2)
        self.addCleanup(smaller.close)
        with patch('feederboard.screen.tiles.time.time', return_value=6), patch(
                'feederboard.screen.tiles.urlopen') as fetch:
            smaller.get(3, 0, 0)
            fetch.assert_not_called()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual({row[0] for row in db.execute('SELECT x FROM tiles')}, {0, 3})


if __name__ == '__main__':
    unittest.main()
