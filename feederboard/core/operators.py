"""Learn display names from the configured operator directories."""
import re
import time
from urllib.request import Request

from .cache import FR24_OPERATOR_LIFETIME_SECONDS
from .identity import AIRLINES, is_registration_callsign, military_service_for_flight
from .presentation import display_carrier, normalize_ident

OPERATOR_DAILY_LIMIT = 5
FLIGHTAWARE_OPERATOR_COST_USD = .015
NAME_LIFETIME_SECONDS = 180 * 86400
MISS_LIFETIME_SECONDS = 7 * 86400
FAILURE_RETRY_SECONDS = 300


def unnamed_operator_code(aircraft, metadata):
    """Identify an operator eligible for a name, without inferring a flight number."""
    callsign = normalize_ident(aircraft.callsign)
    marketed = normalize_ident(metadata.marketed_ident)
    ident_pattern = r'[A-Z]{3}[0-9][A-Z0-9]{0,5}'
    if not re.fullmatch(ident_pattern, marketed):
        if not re.fullmatch(ident_pattern, callsign) or is_registration_callsign(callsign, metadata.registration):
            return None
    carrier = display_carrier(aircraft, metadata)
    if not carrier or carrier in AIRLINES or military_service_for_flight(callsign, carrier):
        return None
    return carrier


def _clean_name(value):
    if not isinstance(value, str):
        return None
    name = ' '.join(value.split())
    return name if name.isprintable() and 1 <= len(name) <= 96 else None


class OperatorDirectory:
    def __init__(self, database, transport, *, airframes=None, fr24_token=None, flightaware_token=None):
        self.database = database
        self.transport = transport
        self.airframes = airframes
        self.fr24_token = fr24_token
        self.flightaware_token = flightaware_token

    def _lookups(self, code):
        if self.airframes:
            data, status = self.airframes.operator(code)
            yield 'airframes', data, status
        if self.fr24_token:
            request = Request(f'https://fr24api.flightradar24.com/api/static/airlines/{code}/light', headers={
                'Accept': 'application/json', 'Accept-Version': 'v1', 'User-Agent': 'feederboard',
            })
            request.add_unredirected_header('Authorization', f'Bearer {self.fr24_token}')
            data = self.transport.get(request, 'flightradar24', 'operators', daily_request_limit=OPERATOR_DAILY_LIMIT)
            yield 'flightradar24', data, self.transport.last_http_status
        if self.flightaware_token:
            request = Request(f'https://aeroapi.flightaware.com/aeroapi/operators/{code}', headers={
                'Accept': 'application/json', 'User-Agent': 'feederboard',
            })
            request.add_unredirected_header('x-apikey', self.flightaware_token)
            data = self.transport.get(request, 'flightaware', 'operators', daily_request_limit=OPERATOR_DAILY_LIMIT,
                                      request_cost_usd=FLIGHTAWARE_OPERATOR_COST_USD)
            yield 'flightaware', data, self.transport.last_http_status

    def refresh(self, code):
        """Look up one due code and return its newly verified display name."""
        if not re.fullmatch(r'[A-Z]{3}', code):
            raise ValueError('Expected a three-letter ICAO operator code')
        now = time.time()
        lease_until = now + 60
        if not self.database.claim_operator_lookup(code, now, lease_until):
            return None
        statuses = []
        for provider, data, status in self._lookups(code):
            statuses.append(status)
            if not data or data.get('icao') != code:
                continue
            name, short_name = _clean_name(data.get('name')), _clean_name(data.get('shortname'))
            if name or short_name:
                checked = time.time()
                lifetime = FR24_OPERATOR_LIFETIME_SECONDS if provider == 'flightradar24' else NAME_LIFETIME_SECONDS
                self.database.finish_operator_lookup(code, lease_until, checked + lifetime, name=name,
                                                     short_name=short_name, source=provider, checked_at=checked)
                return name or short_name
        checked = time.time()
        if statuses and all(status == 404 for status in statuses):
            self.database.finish_operator_lookup(code, lease_until, checked + MISS_LIFETIME_SECONDS,
                                                 checked_at=checked)
        else:
            self.database.finish_operator_lookup(code, lease_until, checked + FAILURE_RETRY_SECONDS)
        return None
