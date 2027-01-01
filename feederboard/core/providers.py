"""Provider response adapters; all HTTP requests pass through a budgeted transport."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import logging
from typing import Any
from urllib.parse import quote, urlencode, parse_qsl, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from .cache import CacheDatabase
from .models import FlightMetadata
from .airports import airport_code, airport_label, airport_override, reference_airports
from .presentation import airline_iata_codes, airline_ident, normalize_flight
from .identity import REGIONAL_ICAOS

log = logging.getLogger(__name__)

class ApiTransport:
    def __init__(self, database, hourly_limit=0, daily_limit=0, request_allowed=None, credit_usage=None,
                 flightaware_usage=None):
        self.credit_usage = credit_usage
        self.flightaware_usage = flightaware_usage
        self.request_allowed = request_allowed
        self.database = database
        self.hourly_limit = hourly_limit
        self.daily_limit = daily_limit
        self.last_error = None
        self.last_http_status = None
        self.requests_made = 0

    def get(self, request, provider, endpoint, *, daily_request_limit=0, request_cost_usd=None):
        import time
        self.last_http_status = None
        if self.request_allowed is not None and not self.request_allowed():
            return None
        if provider == 'flightradar24' and self.credit_usage is not None and not self.credit_usage.allowed():
            self.last_error = self.credit_usage.snapshot()['error']
            return None
        spend = self.flightaware_usage if provider == 'flightaware' else None
        if spend is not None:
            spend.refresh()
            if spend.snapshot()['blocked']:
                self.last_error = spend.snapshot()['error']
                return None
        now = time.time()
        parts = urlsplit(request.full_url)
        parameters = dict(parse_qsl(parts.query))
        can_limit = provider == 'flightradar24' and endpoint == 'flights'
        requested = int(parameters.get('limit', 1)) if can_limit else 1
        reserved = self.database.reserve_request(provider, endpoint, self.hourly_limit,
            self.daily_limit, now, result_limit=requested, daily_request_limit=daily_request_limit)
        if not reserved:
            self.last_error = 'result budget reached'
            return None
        if spend is not None and not (spend.reserve() if request_cost_usd is None else spend.reserve(request_cost_usd)):
            self.database.cancel_request(provider, endpoint, int(now // 3600), reserved)
            self.last_error = spend.snapshot()['error'] or 'FlightAware request paused'
            return None
        if can_limit and reserved < requested:
            parameters['limit'] = reserved
            request = Request(urlunsplit(parts._replace(query=urlencode(parameters))),
                              headers=dict(request.header_items()), method=request.get_method())
        success = False
        result_count = 0
        try:
            self.requests_made += 1
            with urlopen(request, timeout=2.5) as response:
                payload = json.load(response)
            if not isinstance(payload, dict):
                raise ValueError('expected a JSON object')
            if endpoint == 'flights':
                records = payload.get('flights' if provider == 'flightaware' else 'data', [])
                result_count = len(records) if isinstance(records, list) else 0
            elif endpoint == 'airports':
                result_count = int(bool(payload.get('icao') or payload.get('iata')))
            elif endpoint == 'operators':
                result_count = int(bool(payload.get('name') or payload.get('shortname')))
            success = True
            self.last_error = None
            return payload
        except (OSError, ValueError, HTTPException) as error:
            # Never include headers, API keys, or response bodies in logs/status.
            if isinstance(error, HTTPError):
                self.last_http_status = error.code
                error.close()
            detail = f'HTTP {self.last_http_status}' if self.last_http_status is not None else type(error).__name__
            self.last_error = f'{provider}: {detail}'
            if not (endpoint == 'operators' and self.last_http_status == 404):
                log.warning('Metadata request failed: %s', self.last_error)
            return None
        finally:
            self.database.record_response(provider, endpoint, success, int(now // 3600), result_count, reserved)


def _records(payload, key):
    rows = payload.get(key, [])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _icao_prefix(value: object) -> str | None:
    value = str(value or "").strip().upper()
    prefix = value[:3]
    return prefix if len(prefix) == 3 and prefix.isalpha() else None


def _airport_code(flight: dict[str, Any], name: str) -> str | None:
    """Prefer IATA, then ICAO, from either AeroAPI airport response shape."""
    for key in (f'{name}_iata', f'{name}_icao', name):
        value = flight.get(key)
        candidates = (value.get('code_iata'), value.get('code_icao'), value.get('code')) if isinstance(
            value, dict) else (value,)
        for candidate in candidates:
            if code := airport_code(candidate):
                return code
    return None


def _commercial_ident(value):
    ident = airline_ident(value)
    return normalize_flight(ident) if ident else None


def _marketing_identity(flight, fallback, operating):
    """Choose a complete identifier only when the response supports it."""
    primary = _commercial_ident(flight.get('ident_icao') or flight.get('ident_iata'))
    codeshares = []
    for name in ('codeshares', 'codeshares_iata'):
        values = flight.get(name)
        for value in values if isinstance(values, list) else []:
            ident = _commercial_ident(value.get('ident_icao') or value.get('ident_iata')
                                      if isinstance(value, dict) else value)
            if ident and ident not in codeshares:
                codeshares.append(ident)
    aliases = tuple(codeshares)
    if primary and (operating not in REGIONAL_ICAOS or primary[:3] != operating):
        return _icao_prefix(primary) or fallback, primary, 'provider_ident', aliases
    if operating not in REGIONAL_ICAOS:
        return fallback, None, 'operating_ident', aliases
    candidates = [ident for ident in codeshares if _icao_prefix(ident) and ident[:3] != operating]
    if fallback != operating:
        preferred = [ident for ident in candidates if ident[:3] == fallback]
        if preferred:
            candidates = preferred
    if len(candidates) == 1:
        ident = candidates[0]
        return ident[:3], ident, 'codeshare', aliases
    if candidates:
        carriers = {ident[:3] for ident in candidates}
        if len(carriers) == 1:
            return next(iter(carriers)), None, 'ambiguous_number', aliases
        return operating or fallback, None, 'ambiguous_codeshares', aliases
    if fallback != operating:
        return fallback, None, 'parent_rule', aliases
    return fallback, primary, 'operating_ident', aliases


def metadata_from_response(
    payload: dict[str, Any], fallback: str, operating_icao: str | None = None,
) -> FlightMetadata:
    """Extract marketed identity, route, and type from one AeroAPI response."""
    for flight in _records(payload, "flights"):
        primary = _icao_prefix(flight.get("ident_icao"))
        actual = _icao_prefix(flight.get("actual_ident_icao"))
        operating = _icao_prefix(operating_icao) or actual or primary
        carrier, ident, basis, codeshares = _marketing_identity(flight, fallback, operating)
        return FlightMetadata(
            carrier or fallback,
            _airport_code(flight, "origin"),
            _airport_code(flight, "destination"),
            str(flight["aircraft_type"]).upper() if flight.get("aircraft_type") else None,
            str(flight["registration"]).upper() if flight.get("registration") else None,
            str(flight["fa_flight_id"]) if flight.get("fa_flight_id") else None,
            str(flight["hex"]).upper() if flight.get("hex") else None,
            "flightaware",
            marketed_ident=ident, identity_basis=basis, codeshares=codeshares,
        )
    return FlightMetadata(fallback)


def metadata_from_flightradar_response(
    payload: dict[str, Any], fallback: str,
) -> FlightMetadata:
    """Extract display metadata from a Flight Summary Light response."""
    for flight in _records(payload, "data"):
        ident = _commercial_ident(flight.get('flight'))
        painted = _icao_prefix(flight.get('painted_as'))
        operating = _icao_prefix(flight.get('operating_as') or flight.get('operated_as'))
        operating = operating or _icao_prefix(flight.get('callsign'))
        if operating in REGIONAL_ICAOS and painted and painted != operating and ident:
            operating_iata = airline_iata_codes().get(operating)
            if _icao_prefix(ident) == operating or (ident[:2] == operating_iata and ident[2:3].isdigit()):
                ident = None
        return FlightMetadata(
            _icao_prefix(ident) or painted or operating or fallback,
            airport_code(flight.get("orig_icao")) or airport_code(flight.get("origin_icao")),
            airport_code(flight.get("dest_icao_actual")) or airport_code(flight.get("destination_icao_actual"))
            or airport_code(flight.get("dest_icao")) or airport_code(flight.get("destination_icao")),
            str(flight["type"]).upper() if flight.get("type") else None,
            str(flight.get("reg") or flight.get("registration")).upper()
            if flight.get("reg") or flight.get("registration") else None,
            str(flight["fr24_id"]) if flight.get("fr24_id") else None,
            str(flight["hex"]).upper() if flight.get("hex") else None,
            "flightradar24",
            marketed_ident=ident,
            identity_basis='commercial_number' if ident else 'provider_carrier',
        )
    return FlightMetadata(fallback)


class AirportCodeResolver:
    """Permanently cache FlightRadar24 Airports Light metadata."""

    def __init__(
        self, api_key: str | None, database: CacheDatabase, transport=None, overrides=None, peer_cache=None,
    ) -> None:
        self._api_key = api_key
        self._peer_cache = peer_cache
        self._database = database
        self.transport = transport or ApiTransport(database)
        self._overrides = overrides or {}

    def cached(self, code: str | None) -> str | None:
        """Translate from the permanent cache without making an API request."""
        code = airport_code(code)
        if not code:
            return None
        overridden = airport_override(code, self._overrides)
        if overridden != code:
            return overridden
        if len(code) == 3:
            return airport_label(code)
        return airport_code(self._database.get_airport(code)) or airport_label(code)

    def resolve(self, code: str | None) -> str | None:
        code = airport_code(code)
        if not code:
            return None
        overridden = airport_override(code, self._overrides)
        if overridden != code:
            return overridden
        if len(code) == 3:
            return airport_label(code)
        cached_code = airport_code(self._database.get_airport(code))
        if cached_code:
            return cached_code
        if code in reference_airports():
            return airport_label(code)
        if self._peer_cache is not None:
            self._peer_cache.lookup(self._database, airports=[code])
            cached_code = airport_code(self._database.get_airport(code))
            if cached_code:
                return cached_code
        if not self._api_key:
            return code

        return self.refresh(code) or code

    def refresh(self, code: str) -> str | None:
        """Fetch and permanently store one airport's IATA code and name."""
        code = airport_code(code)
        if not code or len(code) == 3:
            return None
        if self._peer_cache is not None:
            self._peer_cache.lookup(self._database, airports=[code])
            cached = self._database.get_airport_metadata(code)
            if cached and cached[1] and (cached_code := airport_code(cached[0])):
                return cached_code
        if not self._api_key:
            return None

        request = Request(
            f"https://fr24api.flightradar24.com/api/static/airports/{quote(code, safe='')}/light",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Accept": "application/json",
                "Accept-Version": "v1",
                "User-Agent": "FR24 API Python SDK/1.0.0",
            },
        )
        payload = self.transport.get(request, 'flightradar24', 'airports')
        if not payload:
            return None

        iata = airport_code(payload.get('iata'))
        if not iata and not airport_code(payload.get('icao')):
            return None
        iata = iata or code
        name = str(payload.get("name") or "").strip() or None
        self._database.put_airport(code, iata, name)
        return iata


class FlightProviders:
    def __init__(self, fr24_key, flightaware_key, airports, transport):
        self._flightradar_api_key = fr24_key
        self._flightaware_api_key = flightaware_key
        self._airports = airports
        self.transport = transport

    def flightradar(self, callsign: str, fallback: str, icao: str = "",
                   registration: str | None = None) -> FlightMetadata | None:
        if not self._flightradar_api_key:
            return None
        icao = icao.strip().upper()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        parameters = {
            "callsigns": callsign,
            "flight_datetime_from": (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "flight_datetime_to": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sort": "desc",
        }
        if registration and registration.strip():
            parameters['registrations'] = registration.strip().upper()
        # Most lookups need only the newest leg. Expand once when a successful
        # response does not identify the observed aircraft's active flight.
        for limit in ((1, 10) if icao else (1,)):
            query = urlencode(dict(parameters, limit=limit))
            request = Request(
                f"https://fr24api.flightradar24.com/api/flight-summary/light?{query}",
                headers={
                    "Authorization": f"Bearer {self._flightradar_api_key}",
                    "Accept": "application/json",
                    "Accept-Version": "v1",
                    "User-Agent": "FR24 API Python SDK/1.0.0",
                },
            )
            payload = self.transport.get(request, 'flightradar24', 'flights')
            if payload is None:
                return None  # Do not amplify errors, paused requests or budget denials.
            flights = _records(payload, 'data')
            if icao:
                flights = [flight for flight in flights if str(flight.get('hex') or '').upper() == icao
                           and str(flight.get('flight_ended', False)).lower() != 'true']
            if flights:
                return metadata_from_flightradar_response({'data': flights}, fallback)
        return None

    def flightaware(self, callsign: str, fallback: str) -> FlightMetadata | None:
        if not self._flightaware_api_key:
            return None
        request = Request(
            f"https://aeroapi.flightaware.com/aeroapi/flights/{quote(callsign, safe='')}?max_pages=1",
            headers={
                "x-apikey": self._flightaware_api_key,
                "Accept": "application/json",
            },
        )
        payload = self.transport.get(request, 'flightaware', 'flights')
        flights = _records(payload, 'flights') if payload else []
        flights = [flight for flight in flights if not flight.get('actual_on') and not flight.get('cancelled')]
        # Prefer a leg currently in the air, then the most recent departure.
        flights.sort(key=lambda f: (
            bool(f.get('actual_off') and not f.get('actual_on')),
            str(f.get('actual_off') or f.get('scheduled_off') or ''),
        ), reverse=True)
        return metadata_from_response({'flights': flights}, fallback, callsign[:3]) if flights else None
