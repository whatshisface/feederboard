"""Read a shared Airframes live-flight snapshot for the active receiver session."""
from collections import defaultdict
from http.client import HTTPException
import json
import logging
import re
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .airports import known_airport_code, route_quality
from .models import FlightMetadata
from .presentation import airline_ident, normalize_flight, normalize_ident

log = logging.getLogger(__name__)
SNAPSHOT_SECONDS = 30
MAX_SNAPSHOT_AGE = 5 * 60
MAX_LAST_SEEN_AGE = 900
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


class Airframes:
    def __init__(self, api_key, request_allowed):
        self._api_key = api_key
        self._request_allowed = request_allowed
        self._lock = Lock()
        self._flights = {}
        self._refresh_at = 0
        self._snapshot_expires_at = 0
        self._last_error = None
        self._timed_out = False
        self._operator_retry_at = 0

    def _request(self, path):
        request = Request(f'https://api.airframes.io/v1/{path}',
                          headers={'Accept': 'application/json', 'User-Agent': 'Feederboard/1.0'})
        request.add_unredirected_header('X-Api-Key', self._api_key)
        return request

    def operator(self, code):
        """Return the directory record or miss without affecting flight health."""
        if not self._request_allowed() or time.monotonic() < self._operator_retry_at:
            return None, None
        try:
            with urlopen(self._request(f'airlines/icao/{code}'), timeout=4) as response:
                payload = response.read()
            # The directory returns an empty success response for unknown codes.
            if not payload.strip():
                return None, 404
            data = json.loads(payload)
            return (data, 200) if isinstance(data, dict) else (None, None)
        except HTTPError as error:
            with error:
                if error.code == 429:
                    wait = error.headers.get('Retry-After', '') if error.headers else ''
                    seconds = int(wait) if re.fullmatch(r'[0-9]{1,10}', wait) else 60
                    self._operator_retry_at = time.monotonic() + seconds
                return None, error.code
        except (OSError, ValueError, HTTPException):
            return None, None

    def _usable_snapshot(self):
        return self._flights if time.monotonic() < self._snapshot_expires_at else {}

    @property
    def last_error(self):
        with self._lock:
            if self._timed_out and self._usable_snapshot():
                return None
            return self._last_error

    def snapshot(self):
        """Return one indexed response shared by background and selected lookups."""
        with self._lock:
            if not self._request_allowed():
                return {}
            if time.monotonic() < self._refresh_at:
                return self._usable_snapshot()
            self._refresh_at = time.monotonic() + SNAPSHOT_SECONDS
            try:
                with urlopen(self._request('flights/live?limit=15000'), timeout=4) as response:
                    payload = response.read(MAX_RESPONSE_BYTES + 1)
                if len(payload) > MAX_RESPONSE_BYTES:
                    raise ValueError('Airframes snapshot exceeds size limit')
                rows = json.loads(payload)
                if not isinstance(rows, list):
                    raise ValueError('Expected an Airframes flight list')
            except (OSError, ValueError, HTTPException) as error:
                reason = error.reason if isinstance(error, URLError) else error
                self._timed_out = isinstance(reason, TimeoutError)
                if not self._timed_out:
                    self._flights = {}
                if isinstance(error, HTTPError):
                    self._last_error = f'Airframes: HTTP {error.code}'
                else:
                    self._last_error = f'Airframes: {type(reason if self._timed_out else error).__name__}'
                if isinstance(error, HTTPError):
                    if error.code == 429:
                        retry_after = error.headers.get('Retry-After', '') if error.headers else ''
                        if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 10:
                            self._refresh_at = max(self._refresh_at, time.monotonic() + int(retry_after))
                    error.close()
                log.warning('Metadata request failed: %s', self._last_error)
                return self._usable_snapshot()

            flights = defaultdict(list)
            now = time.time()
            for row in rows:
                if not isinstance(row, dict) or row.get('transport') != 'aircraft' or row.get('status') != 'active':
                    continue
                hex_id = normalize_ident(row.get('hex'))
                seen = row.get('lastSeenAt')
                if (not re.fullmatch(r'[0-9A-F]{6}', hex_id)
                        or not isinstance(seen, (int, float)) or not now - MAX_LAST_SEEN_AGE <= seen <= now + 60
                        or row.get('phase') in ('landed', 'arrived')):
                    continue
                flights[hex_id].append(row)
            self._flights = dict(flights)
            self._snapshot_expires_at = time.monotonic() + MAX_SNAPSHOT_AGE
            self._last_error = None
            self._timed_out = False
            return self._flights

    @staticmethod
    def match(snapshot, callsign, fallback, icao, validate_airport=known_airport_code):
        oldest = time.time() - MAX_LAST_SEEN_AGE
        candidates = []
        for row in snapshot.get(icao, ()):
            if row['lastSeenAt'] >= oldest and (not callsign or callsign in (
                    normalize_ident(row.get('flightIcao')), normalize_ident(row.get('flightRaw')))):
                origin = validate_airport(row.get('departure'))
                destination = validate_airport(row.get('arrival'))
                candidates.append((row, origin, destination))
        if not candidates:
            return None
        row, origin, destination = max(candidates, key=lambda item: (
            item[0]['lastSeenAt'], route_quality(item[1], item[2])))
        ident = airline_ident(row.get('flightIata'))
        ident = normalize_flight(ident) if ident else ''
        carrier = ident[:3]
        # An operating flight number from a regional carrier does not establish
        # the marketed number for its parent airline.
        if not re.fullmatch(r'[A-Z]{3}', carrier) or carrier == callsign[:3] and carrier != fallback:
            ident = ''
        return FlightMetadata(
            carrier if ident else fallback, origin, destination,
            normalize_ident(row.get('aircraftType')) or None, normalize_ident(row.get('tail')) or None,
            str(row['dbId']) if row.get('dbId') else None, icao, 'airframes',
            marketed_ident=ident or None, identity_basis='provider_ident' if ident else None,
        )
