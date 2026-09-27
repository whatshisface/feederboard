"""Provider response adapters; all HTTP requests pass through a budgeted transport."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any
from urllib.parse import quote, urlencode, parse_qsl, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from .cache import CacheDatabase
from .models import FlightMetadata

log = logging.getLogger(__name__)

class ApiTransport:
    def __init__(self, database, hourly_limit=0, daily_limit=0, request_allowed=None, credit_usage=None):
        self.credit_usage = credit_usage
        self.request_allowed = request_allowed
        self.database = database
        self.hourly_limit = hourly_limit
        self.daily_limit = daily_limit
        self.last_error = None

    def get(self, request, provider, endpoint):
        import time
        if self.request_allowed is not None and not self.request_allowed():
            return None
        if provider == 'flightradar24' and self.credit_usage is not None and not self.credit_usage.allowed():
            self.last_error = self.credit_usage.snapshot()['error']
            return None
        now = time.time()
        parts = urlsplit(request.full_url)
        parameters = dict(parse_qsl(parts.query))
        can_limit = provider == 'flightradar24' and endpoint == 'flights'
        requested = int(parameters.get('limit', 1)) if can_limit else 1
        reserved = self.database.reserve_request(provider, endpoint, self.hourly_limit,
            self.daily_limit, now, result_limit=requested)
        if not reserved:
            self.last_error = 'result budget reached'
            return None
        if can_limit and reserved < requested:
            parameters['limit'] = reserved
            request = Request(urlunsplit(parts._replace(query=urlencode(parameters))),
                              headers=dict(request.header_items()), method=request.get_method())
        success = False
        result_count = 0
        try:
            with urlopen(request, timeout=2.5) as response:
                payload = json.load(response)
            if not isinstance(payload, dict):
                raise ValueError('expected a JSON object')
            if endpoint == 'flights':
                records = payload.get('flights' if provider == 'flightaware' else 'data', [])
                result_count = len(records) if isinstance(records, list) else 0
            elif endpoint == 'airports':
                result_count = int(bool(payload.get('icao') or payload.get('iata')))
            success = True
            self.last_error = None
            return payload
        except (OSError, ValueError) as error:
            # Never include headers, API keys, or response bodies in logs/status.
            self.last_error = f'{provider}: HTTP {getattr(error, "code", "unknown")}' if isinstance(error, HTTPError) else f'{provider}: {type(error).__name__}'
            log.warning('Metadata request failed: %s', self.last_error)
            return None
        finally:
            self.database.record_response(provider, endpoint, success, int(now // 3600), result_count, reserved)


def _records(payload, key):
    rows = payload.get(key, [])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


# These operators fly marketed services for other airlines. Their AeroAPI
# codeshares can therefore supply the passenger-facing carrier identity.
REGIONAL_ICAOS = frozenset({"RPA", "ENY", "PDT", "JIA", "ASH", "SKW", "EDV"})
PREFERRED_REGIONAL_PARTNERS = ("AAL", "DAL", "UAL")


def _icao_prefix(value: object) -> str | None:
    value = str(value or "").strip().upper()
    prefix = value[:3]
    return prefix if len(prefix) == 3 and prefix.isalpha() else None


def _airport_code(flight: dict[str, Any], name: str) -> str | None:
    """Prefer IATA, then ICAO, from either AeroAPI airport response shape."""
    for key in (f"{name}_iata", f"{name}_icao", name):
        value = flight.get(key)
        if isinstance(value, dict):
            value = value.get("code_iata") or value.get("code_icao") or value.get("code")
        if value:
            return str(value).upper()
    return None


def metadata_from_response(
    payload: dict[str, Any], fallback: str, operating_icao: str | None = None,
) -> FlightMetadata:
    """Extract marketed identity, route, and type from one AeroAPI response."""
    for flight in _records(payload, "flights"):
        primary = _icao_prefix(flight.get("ident_icao"))
        actual = _icao_prefix(flight.get("actual_ident_icao"))
        operating = _icao_prefix(operating_icao) or actual or primary
        carrier = primary or fallback

        if operating in REGIONAL_ICAOS:
            candidates = []
            if primary and primary != operating:
                candidates.append(primary)
            codeshares = flight.get("codeshares")
            for codeshare in codeshares if isinstance(codeshares, list) else []:
                candidate = _icao_prefix(
                    codeshare.get("ident_icao") if isinstance(codeshare, dict) else codeshare
                )
                if candidate and candidate != operating:
                    candidates.append(candidate)
            preferred = next(
                (partner for partner in PREFERRED_REGIONAL_PARTNERS if partner in candidates),
                None,
            )
            carrier = preferred or (candidates[0] if candidates else fallback)
        return FlightMetadata(
            carrier or fallback,
            _airport_code(flight, "origin"),
            _airport_code(flight, "destination"),
            str(flight["aircraft_type"]).upper() if flight.get("aircraft_type") else None,
            str(flight["registration"]).upper() if flight.get("registration") else None,
            str(flight["fa_flight_id"]) if flight.get("fa_flight_id") else None,
            str(flight["hex"]).upper() if flight.get("hex") else None,
            "flightaware" if flight.get("fa_flight_id") else None,
        )
    return FlightMetadata(fallback)


def metadata_from_flightradar_response(
    payload: dict[str, Any], fallback: str,
) -> FlightMetadata:
    """Extract display metadata from a Flight Summary Light response."""
    for flight in _records(payload, "data"):
        return FlightMetadata(
            _icao_prefix(flight.get("painted_as"))
            or _icao_prefix(flight.get("operating_as") or flight.get("operated_as"))
            or fallback,
            str(flight.get("orig_icao") or flight.get("origin_icao")).upper() if flight.get("orig_icao") or flight.get("origin_icao") else None,
            str(flight.get("dest_icao_actual") or flight.get("destination_icao_actual") or flight.get("dest_icao") or flight.get("destination_icao")).upper()
            if flight.get("dest_icao_actual") or flight.get("destination_icao_actual") or flight.get("dest_icao") or flight.get("destination_icao") else None,
            str(flight["type"]).upper() if flight.get("type") else None,
            str(flight.get("reg") or flight.get("registration")).upper()
            if flight.get("reg") or flight.get("registration") else None,
            str(flight["fr24_id"]) if flight.get("fr24_id") else None,
            str(flight["hex"]).upper() if flight.get("hex") else None,
            "flightradar24" if flight.get("fr24_id") else None,
        )
    return FlightMetadata(fallback)


class AirportCodeResolver:
    """Permanently cache FlightRadar24 Airports Light metadata."""

    def __init__(
        self, api_key: str | None, database: CacheDatabase, transport=None,
    ) -> None:
        self._api_key = api_key
        self._database = database
        self.transport = transport or ApiTransport(database)

    def cached(self, code: str | None) -> str | None:
        """Translate from the permanent cache without making an API request."""
        code = str(code or "").strip().upper()
        if not code:
            return None
        if len(code) == 3:
            return code
        return self._database.get_airport(code) or code

    def resolve(self, code: str | None) -> str | None:
        code = str(code or "").strip().upper()
        if not code:
            return None
        if len(code) == 3:
            return code
        cached_code = self._database.get_airport(code)
        if cached_code:
            return cached_code
        if not self._api_key:
            return code

        return self.refresh(code) or code

    def refresh(self, code: str) -> str | None:
        """Fetch and permanently store one airport's IATA code and name."""
        code = str(code or "").strip().upper()
        if not code or len(code) == 3 or not self._api_key:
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
        if not payload or not (payload.get('iata') or payload.get('icao')):
            return None

        iata = str(payload.get("iata") or code).strip().upper()
        name = str(payload.get("name") or "").strip() or None
        self._database.put_airport(code, iata, name)
        return iata

    def backfill_missing_names(self) -> tuple[int, int]:
        """Refresh only cached airports without names; return attempted/saved."""
        missing = self._database.airports_missing_names()
        saved = 0
        for code in missing:
            self.refresh(code)
            metadata = self._database.get_airport_metadata(code)
            saved += bool(metadata and metadata[1])
        return len(missing), saved


def marketed_icao_from_response(payload: dict[str, Any]) -> str | None:
    """Backward-compatible helper for the carrier-only part of a lookup."""
    metadata = metadata_from_response(payload, "")
    return metadata.marketing_icao or None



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
            f"https://aeroapi.flightaware.com/aeroapi/flights/{quote(callsign, safe='')}",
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
