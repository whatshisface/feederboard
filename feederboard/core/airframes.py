"""Read a shared Airframes live-flight snapshot for the active receiver session."""
from collections import defaultdict
from http.client import HTTPException
import json
import logging
import re
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .airports import airport_code, route_quality
from .models import FlightMetadata
from .presentation import airline_ident, normalize_flight, normalize_ident

log = logging.getLogger(__name__)
SNAPSHOT_SECONDS = 30
MAX_LAST_SEEN_AGE = 900
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def _airport(value):
    code = airport_code(value)
    return code if code not in {'UNK', 'XXX', 'XXXX', 'ZZZ', 'ZZZZ', '0000'} else None


class Airframes:
    def __init__(self, api_key, request_allowed):
        self._api_key = api_key
        self._request_allowed = request_allowed
        self._lock = Lock()
        self._flights = {}
        self._refresh_at = 0
        self.last_error = None

    def snapshot(self):
        """Return one indexed response shared by background and selected lookups."""
        with self._lock:
            if not self._request_allowed():
                return {}
            if time.monotonic() < self._refresh_at:
                return self._flights
            self._refresh_at = time.monotonic() + SNAPSHOT_SECONDS
            request = Request('https://api.airframes.io/v1/flights/live?limit=15000',
                              headers={'Accept': 'application/json', 'User-Agent': 'Feederboard/1.0'})
            request.add_unredirected_header('X-Api-Key', self._api_key)
            try:
                with urlopen(request, timeout=4) as response:
                    payload = response.read(MAX_RESPONSE_BYTES + 1)
                if len(payload) > MAX_RESPONSE_BYTES:
                    raise ValueError('Airframes snapshot exceeds size limit')
                rows = json.loads(payload)
                if not isinstance(rows, list):
                    raise ValueError('Expected an Airframes flight list')
            except (OSError, ValueError, HTTPException) as error:
                self._flights = {}
                self.last_error = (f'Airframes: HTTP {error.code}' if isinstance(error, HTTPError)
                                   else f'Airframes: {type(error).__name__}')
                if isinstance(error, HTTPError):
                    if error.code == 429:
                        retry_after = error.headers.get('Retry-After', '') if error.headers else ''
                        if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 10:
                            self._refresh_at = max(self._refresh_at, time.monotonic() + int(retry_after))
                    error.close()
                log.warning('Metadata request failed: %s', self.last_error)
                return self._flights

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
            self.last_error = None
            return self._flights

    @staticmethod
    def match(snapshot, callsign, fallback, icao):
        candidates = [row for row in snapshot.get(icao, ()) if not callsign or
                      callsign in (normalize_ident(row.get('flightIcao')), normalize_ident(row.get('flightRaw')))]
        if not candidates:
            return None
        row = max(candidates, key=lambda item: (
            item['lastSeenAt'], route_quality(_airport(item.get('departure')), _airport(item.get('arrival')))))
        ident = airline_ident(row.get('flightIata'))
        ident = normalize_flight(ident) if ident else ''
        carrier = ident[:3]
        # An operating flight number from a regional carrier does not establish
        # the marketed number for its parent airline.
        if not re.fullmatch(r'[A-Z]{3}', carrier) or carrier == callsign[:3] and carrier != fallback:
            ident = ''
        return FlightMetadata(
            carrier if ident else fallback, _airport(row.get('departure')), _airport(row.get('arrival')),
            normalize_ident(row.get('aircraftType')) or None, normalize_ident(row.get('tail')) or None,
            str(row['dbId']) if row.get('dbId') else None, icao, 'airframes',
            marketed_ident=ident or None, identity_basis='provider_ident' if ident else None,
        )
