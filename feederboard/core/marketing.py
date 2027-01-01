"""Flight cache policy and safe merging of verified aircraft identity."""
from __future__ import annotations

from dataclasses import replace
import time

from .aircraft_reference import reference_aircraft
from .airframes import Airframes
from .cache import (DEFAULT_CACHE_DATABASE, DEFAULT_FLIGHT_CACHE_SECONDS, FLIGHT_SOURCE_QUALITY,
                    SHORT_FLIGHT_CACHE_SECONDS, CacheDatabase, flight_carrier_missing)
from .identity import REGISTRATION_CALLSIGN, marketing_icao
from .models import FlightMetadata
from .operators import OperatorDirectory
from .airports import airport_override, route_quality
from .presentation import normalize_ident
from .credit_usage import CreditUsage
from .flightaware_usage import FlightAwareUsage, SPEND_LIMIT_REASONS
from .providers import AirportCodeResolver, ApiTransport, FlightProviders


def complete_route(metadata):
    return bool(metadata and (metadata.origin or '').strip() and (metadata.destination or '').strip())


def _route_quality(metadata):
    return route_quality(metadata.origin, metadata.destination) if metadata else -1


class MarketingCarrierResolver:
    def __init__(self, flightradar_api_key: str | None = None,
                 flightaware_api_key: str | None = None,
                 cache_database_path: str = DEFAULT_CACHE_DATABASE,
                 cache_seconds: float = 30,
                 flightradar_enabled: bool = True, flightaware_enabled: bool = True,
                 flight_cache_seconds: float = DEFAULT_FLIGHT_CACHE_SECONDS,
                 api_hourly_limit: int = 0, api_daily_limit: int = 0, request_allowed=None,
                 check_credit_usage: bool = False, credit_check_session: str = "",
                 airport_overrides=None, flightaware_daily_limit_usd=1.0,
                 flightaware_monthly_limit_usd=9.5, flightaware_usage_check_seconds=600,
                 flightaware_request_cost_usd=.005, peer_cache=None, airframes=None,
                 operator_name_lookups=False) -> None:
        self._database = CacheDatabase(cache_database_path)
        fr24 = flightradar_api_key if flightradar_enabled else None
        fa = flightaware_api_key if flightaware_enabled else None
        self._credit_usage = CreditUsage(self._database, fr24, api_daily_limit, request_allowed, credit_check_session) if fr24 and check_credit_usage else None
        self._flightaware_usage = FlightAwareUsage(
            self._database, fa, flightaware_daily_limit_usd, flightaware_monthly_limit_usd,
            flightaware_usage_check_seconds, flightaware_request_cost_usd, request_allowed) if fa else None
        self._transport = ApiTransport(self._database, api_hourly_limit, api_daily_limit, request_allowed,
                                       self._credit_usage, self._flightaware_usage)
        # Keep directory outages separate from flight lookup health and LEDs.
        self._operator_directory = None
        if operator_name_lookups and (airframes or fr24 or fa):
            operator_transport = ApiTransport(self._database, api_hourly_limit, api_daily_limit, request_allowed,
                                              self._credit_usage, self._flightaware_usage)
            self._operator_directory = OperatorDirectory(self._database, operator_transport, airframes=airframes,
                                                          fr24_token=fr24, flightaware_token=fa)
        self._next_operator_prune = time.monotonic() + 3600
        self._peer_cache = peer_cache
        self._airframes = airframes
        self._peer_attempts = {}
        self._airport_overrides = airport_overrides or {}
        self._airports = AirportCodeResolver(fr24, self._database, self._transport, peer_cache=peer_cache)
        self._providers = FlightProviders(fr24, fa, self._airports, self._transport)
        self._online = bool(fr24 or fa)
        self._has_fallback = bool(fa)
        self._cache_seconds = cache_seconds
        self.flight_cache_seconds = flight_cache_seconds
        self._negative: dict[tuple[str, str], float] = {}
        self.cache_hits = 0
        self.fallbacks = 0
        self.last_lookup_success = False

    def cached_operator(self, code):
        return self._database.get_operator(code)

    @property
    def operator_lookup_available(self):
        return self._operator_directory is not None

    def refresh_operator(self, code):
        if self._operator_directory:
            return self._operator_directory.refresh(code)
        return None

    def refresh_usage(self):
        now = time.monotonic()
        if now >= self._next_operator_prune:
            self._database.prune_operator_names(time.time())
            self._next_operator_prune = now + 3600
        if self._flightaware_usage:
            self._flightaware_usage.refresh()
            if not self.spend_status()['blocked'] and (self._transport.last_error or '').startswith('FlightAware'):
                self._transport.last_error = None
        if self._credit_usage:
            self._credit_usage.refresh()
            if not self._credit_usage.snapshot()['blocked'] and (self._transport.last_error or '').startswith(
                    ('FR24 usage', 'FR24 credit', 'FR24 rolling')):
                self._transport.last_error = None

    def credit_status(self):
        return self._credit_usage.snapshot() if self._credit_usage else {'enabled': False, 'blocked': False}

    def spend_status(self):
        return self._flightaware_usage.snapshot() if self._flightaware_usage else {'enabled': False, 'blocked': False}

    @property
    def last_error(self):
        # Spending ceilings are intentional pauses, not display faults. Keep
        # their reasons in spend_status, but do not light the API-error pixel
        # or hide a genuine error from the other provider behind that pause.
        errors = (self.credit_status().get('error'), self.spend_status().get('error'),
                  self._transport.last_error, self._airframes.last_error if self._airframes else None)
        return next((error for error in errors if error and error not in SPEND_LIMIT_REASONS), None)

    def with_aircraft_cache(self, icao: str, metadata: FlightMetadata,
                            observed_registration: str | None = None, *, fill_only=False) -> FlightMetadata:
        """Only a matching Mode S response can update permanent type/registration."""
        icao = str(icao or '').strip().upper()
        observed = str(observed_registration or '').strip().upper() or None
        cached = self._database.get_aircraft(icao) if icao else None
        cached_type, cached_registration = cached or (None, None)
        verified = bool(icao and metadata.hex_id and metadata.hex_id.upper() == icao)
        supplied_type, supplied_registration = (metadata.aircraft_type, metadata.registration) if verified else (None, None)
        if fill_only:
            supplied_type = cached_type or supplied_type
            supplied_registration = cached_registration or supplied_registration
        aircraft_type = supplied_type or cached_type
        registration = observed or supplied_registration or cached_registration
        if icao and (aircraft_type or registration) and cached != (aircraft_type, registration):
            self._database.put_aircraft(icao, aircraft_type, registration)
        # The reference fills display gaps after verified aircraft data. A
        # callsign-level type is the last fallback and never seeds this lookup.
        if icao and not metadata.hex_id and not (aircraft_type and registration):
            reference = reference_aircraft(icao, registration=registration, aircraft_type=aircraft_type)
            if reference:
                aircraft_type = aircraft_type or reference[0]
                registration = registration or reference[1]
        display_type = aircraft_type or (metadata.aircraft_type if not metadata.hex_id else None)
        return replace(metadata, aircraft_type=display_type, registration=registration)

    def _normalize_airports(self, metadata: FlightMetadata, allow_api: bool) -> FlightMetadata:
        def convert(code):
            # An explicit local label needs no paid conversion. Persist only
            # canonical endpoints; overrides belong to the presentation layer.
            overridden = airport_override(code, self._airport_overrides) != code
            return self._airports.resolve(code) if allow_api and not overridden else self._airports.cached(code)
        return replace(metadata, origin=convert(metadata.origin), destination=convert(metadata.destination))

    def cached_or_fallback(self, callsign: str | None, fallback: str, icao: str = '') -> FlightMetadata:
        callsign = (callsign or '').strip().upper()
        cached = self._database.get_flight(callsign)
        return self._normalize_airports(cached, False) if cached else FlightMetadata(fallback)

    def metadata_current(self, callsign):
        """Check both the cached route and airline identity for a selection."""
        callsign = normalize_ident(callsign)
        cached = self._database.get_flight(callsign)
        route_complete = _route_quality(cached) == 3 if self._airframes else complete_route(cached)
        return route_complete and not flight_carrier_missing(callsign, cached)

    def _save_if_better(self, callsign, metadata):
        return self._database.put_flight(
            callsign, metadata, time.time() + self.flight_cache_seconds, only_if_better=True)

    def _cache_airframes(self, snapshot, callsign, fallback, icao):
        result = Airframes.match(snapshot, callsign, fallback, icao, self._database.airframes_airport)
        if result is None:
            return False
        before = self._database.get_aircraft(icao)
        observed = callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None
        cached = self._database.get_flight(callsign) if callsign else None
        higher_source = cached and FLIGHT_SOURCE_QUALITY.get(cached.source, 0) > FLIGHT_SOURCE_QUALITY['airframes']
        metadata = self.with_aircraft_cache(icao, result, observed, fill_only=bool(higher_source))
        changed = (metadata.aircraft_type, metadata.registration) != (before or (None, None))
        if callsign:
            result = self._normalize_airports(result, False)
            changed = self._save_if_better(callsign, result) or changed
        return changed

    def enrich_airframes(self, aircraft):
        """Cache Airframes matches for every tracked aircraft without a paid lookup."""
        if not aircraft:
            return False
        snapshot = self._airframes.snapshot()
        if not snapshot:
            return False
        changed = False
        for flight in aircraft:
            callsign, icao = normalize_ident(flight.callsign), normalize_ident(flight.hex_id)
            changed = self._cache_airframes(snapshot, callsign, marketing_icao(callsign[:3]), icao) or changed
        return changed

    def _query_peers(self, callsign, icao):
        if self._peer_cache is None:
            return
        cached = self._database.get_flight(callsign) if callsign else None
        aircraft = self._database.get_aircraft(icao) if icao else None
        def missing_airports(metadata):
            airports = list(dict.fromkeys(code for code in (metadata.origin, metadata.destination) if code)) if metadata else []
            return [code for code in airports if not self._database._connection.execute(
                'SELECT 1 FROM airport_metadata WHERE (icao=? OR iata=?) AND name IS NOT NULL', (code, code)).fetchone()]
        missing = missing_airports(cached)
        need_aircraft = bool(icao and not (aircraft and all(aircraft)))
        if complete_route(cached) and not need_aircraft and not missing:
            return
        now = time.monotonic()
        key = callsign, icao
        if self._peer_attempts.get(key, 0) > now:
            return
        self._peer_attempts = {key: expires for key, expires in self._peer_attempts.items() if expires > now}
        if len(self._peer_attempts) >= 4096:
            self._peer_attempts.pop(next(iter(self._peer_attempts)))
        self._peer_attempts[key] = now + 30
        self._peer_cache.lookup(self._database, callsign=callsign if not complete_route(cached) else '',
                                icao=icao if need_aircraft else '', airports=missing)
        cached = self._database.get_flight(callsign) if callsign else None
        additional = [code for code in missing_airports(cached) if code not in missing]
        if additional:
            self._peer_cache.lookup(self._database, airports=additional)

    def _paid_results(self, callsign, fallback, icao, registration, *, complete_fallback=False):
        aircraft = self._database.get_aircraft(icao) if icao else None
        registration = (registration or '').strip().upper()
        registration = registration or (callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None)
        registration = registration or (aircraft[1] if aircraft else None)
        result = self._providers.flightradar(callsign, fallback, icao, registration=registration)
        if result and icao and result.hex_id and result.hex_id != icao:
            result = None
        if result:
            yield result
        if self._has_fallback and (result is None or flight_carrier_missing(callsign, result) or
                complete_fallback and _route_quality(self._normalize_airports(result, False)) < 3):
            self.fallbacks += 1
            alternative = self._providers.flightaware(callsign, fallback)
            if alternative and (not icao or not alternative.hex_id or alternative.hex_id == icao):
                yield alternative

    def _resolve_with_airframes(self, callsign, fallback, icao, registration, cached, *, explicit=False):
        if icao and (not self._transport.request_allowed or self._transport.request_allowed()):
            self._cache_airframes(self._airframes.snapshot(), callsign, fallback, icao)
            cached = self._database.get_flight(callsign)
        if (flight_carrier_missing(callsign, cached) or
                _route_quality(cached) < 3 and (not cached or cached.source == 'airframes' or explicit)):
            return self._refresh_paid(callsign, fallback, icao, registration, cached,
                                      explicit=explicit, complete_fallback=True)
        self.last_lookup_success = cached is not None
        return self._normalize_airports(cached, False) if cached else FlightMetadata(fallback)

    def _provider_available(self):
        allowed = self._transport.request_allowed
        return self._online and (allowed is None or allowed())

    def _repair_selected_route(self, callsign, fallback, icao, registration, cached):
        generation = self._database.route_repair_generation(callsign, cached)
        if generation is None:
            return self.cached_or_fallback(callsign, fallback)
        result = next(self._paid_results(callsign, fallback, icao, registration), None)
        if result:
            result = self._normalize_airports(result, True)
            # Do not combine endpoints from a different route/leg. Retain all
            # known cache fields, including commercial identity and its expiry.
            conflict = any(old and new and old != new for old, new in
                           ((cached.origin, result.origin), (cached.destination, result.destination)))
            if not conflict:
                self._database.fill_missing_route(callsign, result, generation)
        metadata = self.cached_or_fallback(callsign, fallback)
        self.last_lookup_success = complete_route(metadata)
        return metadata

    def _refresh_paid(self, callsign, fallback, icao, registration, cached, *, explicit=False, complete_fallback=False):
        now = time.monotonic()
        key = callsign, icao
        if self._provider_available() and (explicit or self._negative.get(key, 0) <= now):
            requests_before = self._transport.requests_made
            returned_metadata = False
            for result in self._paid_results(callsign, fallback, icao, registration, complete_fallback=complete_fallback):
                returned_metadata = True
                result = self._normalize_airports(result, True)
                previous = self._database.get_flight(callsign)
                higher_source = previous and FLIGHT_SOURCE_QUALITY.get(previous.source, 0) > FLIGHT_SOURCE_QUALITY.get(result.source, 0)
                self.with_aircraft_cache(icao, result, fill_only=bool(higher_source))
                self._save_if_better(callsign, result)
            cached = self._database.get_flight(callsign)
            if not explicit and (cached is None or flight_carrier_missing(callsign, cached) or
                                 complete_fallback and _route_quality(cached) < 3):
                delay = self._cache_seconds
                if cached and (returned_metadata or
                               self._transport.requests_made > requests_before and not self._transport.last_error):
                    delay = min(self.flight_cache_seconds, SHORT_FLIGHT_CACHE_SECONDS)
                self._remember_miss(key, now, delay)
        self.last_lookup_success = cached is not None and not flight_carrier_missing(callsign, cached)
        return self._normalize_airports(cached, False) if cached else FlightMetadata(fallback)

    def _remember_miss(self, key, now, delay):
        self._negative = {key: expires for key, expires in self._negative.items() if expires > now}
        if len(self._negative) >= 4096:
            self._negative.pop(next(iter(self._negative)))
        self._negative[key] = now + delay

    def resolve(self, callsign: str | None, fallback: str, icao: str = '',
                registration: str | None = None) -> FlightMetadata:
        callsign = (callsign or '').strip().upper()
        icao = (icao or '').strip().upper()
        self.last_lookup_success = False
        if not callsign:
            if icao:
                self._query_peers('', icao)
            return FlightMetadata(fallback)
        self._query_peers(callsign, icao)
        cached = self._database.get_flight(callsign)
        carrier_missing = flight_carrier_missing(callsign, cached)
        if self._airframes and (_route_quality(cached) < 3 or carrier_missing):
            return self._resolve_with_airframes(callsign, fallback, icao, registration, cached)
        if not cached or carrier_missing:
            return self._refresh_paid(callsign, fallback, icao, registration, cached)
        self.cache_hits += 1
        self.last_lookup_success = True
        normalized = self._normalize_airports(cached, cached.source != 'airframes')
        if normalized != cached:
            self._database.update_airports(callsign, normalized, previous=cached)
        return normalized

    def usage(self) -> list[dict]:
        return self._database.usage()

    def close(self) -> None:
        self._database.close()


class SelectedFlightResolver(MarketingCarrierResolver):
    """Refresh selected routes with the providers allowed for a tap."""

    def __init__(self, **options):
        options.update(flightaware_enabled=False)
        if not options.get('airframes'):
            options.update(api_hourly_limit=0, api_daily_limit=0, check_credit_usage=False)
        super().__init__(**options)

    def resolve(self, callsign, fallback, icao='', registration=None):
        callsign = (callsign or '').strip().upper()
        icao = (icao or '').strip().upper()
        self.last_lookup_success = False
        if not callsign:
            if icao:
                self._query_peers('', icao)
            return FlightMetadata(fallback)
        self._query_peers(callsign, icao)
        cached = self._database.get_flight(callsign)
        carrier_missing = flight_carrier_missing(callsign, cached)
        if self._airframes and (_route_quality(cached) < 3 or carrier_missing):
            return self._resolve_with_airframes(callsign, fallback, icao, registration, cached, explicit=True)
        if not cached or carrier_missing:
            return self._refresh_paid(callsign, fallback, icao, registration, cached, explicit=True)
        if complete_route(cached):
            self.cache_hits += 1
            self.last_lookup_success = True
            return self._normalize_airports(cached, False)
        if not self._provider_available():
            return cached
        normalized = self._normalize_airports(cached, False)
        if normalized != cached:
            self._database.update_airports(callsign, normalized, previous=cached)
        return self._repair_selected_route(callsign, fallback, icao, registration, normalized)
