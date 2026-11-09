"""On-demand raster tiles with a bounded persistent HTTP cache.

Only visible tiles should be requested by callers; this cache never prefetches.
The separate SQLite file contains map images, never tracking or provider data.
"""
from collections import OrderedDict
from contextlib import closing
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import sqlite3
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DEFAULT_TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_TILE_BYTES = 512 * 1024
DEFAULT_LIFETIME = 7 * 86400


def _cache_policy(headers, now):
    """Return expiry, persistence permission, and stale-on-error permission."""
    directives = {item.strip().lower().split('=', 1)[0]:
                  item.strip().split('=', 1)[1].strip('"') if '=' in item else ''
                  for item in headers.get('cache-control', '').split(',') if item.strip()}
    if 'no-store' in directives:
        return now, False, False
    lifetime = DEFAULT_LIFETIME
    if 'max-age' in directives:
        try:
            lifetime = max(0, int(directives['max-age']))
        except ValueError:
            lifetime = 0
    elif headers.get('expires'):
        try:
            lifetime = max(0, parsedate_to_datetime(headers['expires']).timestamp() - now)
        except (ValueError, TypeError, OverflowError):
            lifetime = 0
    if 'max-age' in directives or not headers.get('expires'):
        try:
            lifetime = max(0, lifetime - int(headers.get('age', '0')))
        except ValueError:
            lifetime = 0
    if 'no-cache' in directives:
        lifetime = 0
    stale_allowed = not {'no-cache', 'must-revalidate', 'proxy-revalidate'} & directives.keys()
    return now + lifetime, True, stale_allowed


class TileCache:
    """Serialize duplicate tile fetches while permitting four upstream requests.

    ``close()`` prevents new work and safely discards results of in-flight
    downloads. The URL template is trusted application configuration, validated
    before constructing this object. Cache namespaces include that template.
    """

    def __init__(self, path, url_template=DEFAULT_TILE_URL):
        self.path = str(path)
        self.url_template = url_template
        self._namespace = hashlib.sha256(url_template.encode()).hexdigest()
        self._lock = threading.Lock()
        self._stripes = [threading.Lock() for _ in range(64)]
        self._downloads = threading.BoundedSemaphore(4)
        self._failures = OrderedDict()
        self._connection = None
        self._closed = False

    def _db(self):
        # Only called with _lock held; construction remains side-effect free.
        if self._closed:
            raise OSError('Map tile cache is closed')
        if self._connection is None:
            connection = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            try:
                connection.execute('PRAGMA journal_mode=WAL')
                connection.execute('''CREATE TABLE IF NOT EXISTS tiles (
                    namespace TEXT, z INTEGER, x INTEGER, y INTEGER,
                    png BLOB NOT NULL, headers TEXT NOT NULL, expires REAL NOT NULL,
                    stale_allowed INTEGER NOT NULL, used REAL NOT NULL,
                    PRIMARY KEY(namespace,z,x,y))''')
                connection.execute('CREATE INDEX IF NOT EXISTS tile_recency ON tiles(used)')
                connection.commit()
            except BaseException:
                connection.close()
                raise
            self._connection = connection
        return self._connection

    def _cached(self, key, now):
        with self._lock:
            db = self._db()
            row = db.execute('SELECT png,headers,expires,stale_allowed FROM tiles '
                             'WHERE namespace=? AND z=? AND x=? AND y=?', key).fetchone()
            if row:
                db.execute('UPDATE tiles SET used=? WHERE namespace=? AND z=? AND x=? AND y=?',
                           (now, *key))
                db.commit()
            failed_until = self._failures.get(key, 0)
        return row, failed_until

    def get(self, z, x, y):
        try:
            return self._get(z, x, y)
        except sqlite3.Error as error:
            raise OSError('Map tile cache is unavailable') from error

    def _get(self, z, x, y):
        if (any(type(value) is not int for value in (z, x, y)) or not 0 <= z <= 19
                or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z):
            raise OSError('Invalid map tile coordinates')
        key = (self._namespace, z, x, y)
        with self._stripes[hash(key) % len(self._stripes)]:
            now = time.time()
            row, failed_until = self._cached(key, now)
            if row and row[2] > now:
                return row[0], max(0, math.floor(row[2] - now))
            if failed_until > now:
                if row and row[3]:
                    return row[0], 0
                raise OSError('Map tile retry is cooling down')
            headers = json.loads(row[1]) if row else {}
            request_headers = {'User-Agent': 'feederboard-screen/0.2 (Raspberry Pi flight display)'}
            if headers.get('etag'):
                request_headers['If-None-Match'] = headers['etag']
            if headers.get('last-modified'):
                request_headers['If-Modified-Since'] = headers['last-modified']
            request = Request(self.url_template.format(z=z, x=x, y=y), headers=request_headers)
            try:
                with self._downloads:
                    try:
                        with urlopen(request, timeout=8) as response:
                            png = response.read(MAX_TILE_BYTES + 1)
                            response_headers = {k.lower(): v for k, v in response.headers.items()}
                    except HTTPError as error:
                        with closing(error):
                            if error.code != 304 or row is None:
                                raise
                            png = row[0]
                            response_headers = dict(headers)
                            response_headers.update({k.lower(): v for k, v in error.headers.items()})
                if not png.startswith(PNG_SIGNATURE) or len(png) > MAX_TILE_BYTES:
                    raise OSError('Invalid map tile image')
            except (OSError, ValueError) as error:
                with self._lock:
                    self._failures[key] = time.time() + 60
                    self._failures.move_to_end(key)
                    while len(self._failures) > 256:
                        self._failures.popitem(last=False)
                if row and row[3]:
                    return row[0], 0
                raise OSError('Map tile is unavailable') from error
            now = time.time()
            expires, persist, stale_allowed = _cache_policy(response_headers, now)
            # Keep only cache metadata, rather than storing arbitrary HTTP headers.
            cache_headers = {k: v for k, v in response_headers.items()
                             if k in {'etag', 'last-modified', 'cache-control', 'expires', 'age'}}
            with self._lock:
                if self._closed:
                    return png, 0
                db = self._db()
                self._failures.pop(key, None)
                if persist:
                    db.execute('INSERT OR REPLACE INTO tiles VALUES (?,?,?,?,?,?,?,?,?)',
                               (*key, png, json.dumps(cache_headers), expires, int(stale_allowed), now))
                    db.execute('DELETE FROM tiles WHERE rowid IN '
                               '(SELECT rowid FROM tiles ORDER BY used DESC LIMIT -1 OFFSET 2048)')
                else:
                    db.execute('DELETE FROM tiles WHERE namespace=? AND z=? AND x=? AND y=?', key)
                db.commit()
            return png, max(0, math.floor(expires - now))

    def close(self):
        with self._lock:
            self._closed = True
            if self._connection is not None:
                self._connection.close()
                self._connection = None
