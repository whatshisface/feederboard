"""Flight cache policy and safe merging of verified aircraft identity."""
from __future__ import annotations

from dataclasses import replace
import time
import re

from .cache import CACHE_VERSION, DEFAULT_CACHE_DATABASE, DEFAULT_FLIGHT_CACHE_SECONDS, CacheDatabase
from .models import FlightMetadata
from .airports import airport_override
from .credit_usage import CreditUsage
from .flightaware_usage import FlightAwareUsage, SPEND_LIMIT_REASONS
from .providers import (
    AirportCodeResolver, ApiTransport, FlightProviders,
    marketed_icao_from_response, metadata_from_flightradar_response, metadata_from_response,
)

DISK_CACHE_SECONDS = DEFAULT_FLIGHT_CACHE_SECONDS
INCOMPLETE_ROUTE_RETRY_SECONDS = 60 * 60


def complete_route(metadata):
    return bool(metadata and (metadata.origin or '').strip() and (metadata.destination or '').strip())


class MarketingCarrierResolver:
    def __init__(self, flightradar_api_key: str | None = None,
                 flightaware_api_key: str | None = None,
                 cache_database_path: str = DEFAULT_CACHE_DATABASE,
                 cache_seconds: float = 30,
                 legacy_metadata_path: str | None = 'marketed_carriers.json',
                 legacy_airport_path: str | None = 'airport_codes.json',
                 flightradar_enabled: bool = True, flightaware_enabled: bool = True,
                 flight_cache_seconds: float = DISK_CACHE_SECONDS,
                 api_hourly_limit: int = 0, api_daily_limit: int = 0, request_allowed=None,
                 check_credit_usage: bool = False, credit_check_session: str = "",
                 airport_overrides=None, flightaware_daily_limit_usd=1.0,
                 flightaware_monthly_limit_usd=9.5, flightaware_usage_check_seconds=600,
                 flightaware_request_cost_usd=.005, peer_cache=None) -> None:
        self._database = CacheDatabase(cache_database_path, legacy_metadata_path, legacy_airport_path)
        fr24 = flightradar_api_key if flightradar_enabled else None
        fa = flightaware_api_key if flightaware_enabled else None
        self._credit_usage = CreditUsage(self._database, fr24, api_daily_limit, request_allowed, credit_check_session) if fr24 and check_credit_usage else None
        self._flightaware_usage = FlightAwareUsage(
            self._database, fa, flightaware_daily_limit_usd, flightaware_monthly_limit_usd,
            flightaware_usage_check_seconds, flightaware_request_cost_usd, request_allowed) if fa else None
        self._transport = ApiTransport(self._database, api_hourly_limit, api_daily_limit, request_allowed,
                                       self._credit_usage, self._flightaware_usage)
        self._peer_cache = peer_cache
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

    def refresh_usage(self):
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
                  self._transport.last_error)
        return next((error for error in errors if error and error not in SPEND_LIMIT_REASONS), None)

    def with_aircraft_cache(self, icao: str, metadata: FlightMetadata,
                            observed_registration: str | None = None) -> FlightMetadata:
        """Only a matching Mode S response can update permanent type/registration."""
        icao = str(icao or '').strip().upper()
        observed = str(observed_registration or '').strip().upper() or None
        cached = self._database.get_aircraft(icao) if icao else None
        cached_type, cached_registration = cached or (None, None)
        verified = bool(icao and metadata.hex_id and metadata.hex_id.upper() == icao)
        aircraft_type = (metadata.aircraft_type if verified else None) or cached_type
        registration = observed or (metadata.registration if verified else None) or cached_registration
        if icao and (aircraft_type or registration) and cached != (aircraft_type, registration):
            self._database.put_aircraft(icao, aircraft_type, registration)
        # A flight's cached type is a display fallback, never evidence for the
        # permanent aircraft cache. Its registration always comes from this plane.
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
        """A current route is complete and unexpired under the shared cache policy."""
        return complete_route(self._database.get_flight((callsign or '').strip().upper()))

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

    def _lookup(self, callsign, fallback, icao, registration):
        aircraft = self._database.get_aircraft(icao) if icao else None
        registration = (registration or '').strip().upper()
        registration = registration or (callsign if re.fullmatch(r'N[0-9]{1,5}[A-Z]{0,2}', callsign) else None)
        registration = registration or (aircraft[1] if aircraft else None)
        result = self._providers.flightradar(callsign, fallback, icao, registration=registration)
        if result is None and self._has_fallback:
            self.fallbacks += 1
            result = self._providers.flightaware(callsign, fallback)
        if result and icao and result.hex_id and result.hex_id != icao:
            return None
        return result

    def _refresh_route(self, callsign, fallback, icao, registration, cached, *, force=False):
        if not self._online or (cached.origin and cached.destination):
            return cached
        generation = self._database.claim_route_refresh(callsign, INCOMPLETE_ROUTE_RETRY_SECONDS, force=force)
        if generation is None:
            return cached
        result = self._lookup(callsign, fallback, icao, registration)
        if result:
            result = self._normalize_airports(result, True)
            # Do not combine endpoints from a different route/leg. Retain all
            # known cache fields, including commercial identity and its expiry.
            conflict = any(old and new and old != new for old, new in
                           ((cached.origin, result.origin), (cached.destination, result.destination)))
            if not conflict:
                self._database.fill_missing_route(callsign, result, generation)
        return self._database.get_flight(callsign) or cached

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
        if cached:
            self.cache_hits += 1
            self.last_lookup_success = True
            normalized = self._normalize_airports(cached, True)
            if normalized != cached:
                self._database.update_airports(callsign, normalized)
            return self._refresh_route(callsign, fallback, icao, registration, normalized)
        now = time.monotonic()
        key = callsign, icao
        if not self._online or self._negative.get(key, 0) > now:
            return FlightMetadata(fallback)
        self._negative = {key: expires for key, expires in self._negative.items() if expires > now}
        result = self._lookup(callsign, fallback, icao, registration)
        if result:
            result = self._normalize_airports(result, True)
            self.with_aircraft_cache(icao, result)
            saved_at = time.time()
            retry_after = saved_at + INCOMPLETE_ROUTE_RETRY_SECONDS if not (result.origin and result.destination) else 0
            self._database.put_flight(callsign, result, saved_at + self.flight_cache_seconds,
                                      route_retry_after=retry_after)
            self.last_lookup_success = True
        else:
            if len(self._negative) >= 4096:
                self._negative.pop(next(iter(self._negative)))
            self._negative[key] = now + self._cache_seconds
        return result or FlightMetadata(fallback)

    def usage(self) -> list[dict]:
        return self._database.usage()

    def close(self) -> None:
        self._database.close()


class SelectedFlightResolver(MarketingCarrierResolver):
    """Explicit selected-flight FR24 refresh, with usage accounting but no quota gate.

    This policy is used only by the session's explicit-selection worker. It
    never enables a disabled provider and never falls back to FlightAware.
    """

    def __init__(self, **options):
        options.update(api_hourly_limit=0, api_daily_limit=0, check_credit_usage=False,
                       flightaware_enabled=False)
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
        if complete_route(cached):
            self.cache_hits += 1
            self.last_lookup_success = True
            return self._normalize_airports(cached, False)
        if (not self._online or (self._transport.request_allowed is not None
                                and not self._transport.request_allowed())):
            return cached or FlightMetadata(fallback)
        if cached:
            normalized = self._normalize_airports(cached, False)
            if normalized != cached:
                self._database.update_airports(callsign, normalized)
            # The explicit tap may retry a partial route despite its automatic
            # refresh cooldown. Keep the normal conflict/expiry merge contract.
            refreshed = self._refresh_route(callsign, fallback, icao, registration, normalized, force=True)
            self.last_lookup_success = complete_route(refreshed)
            return refreshed
        result = self._lookup(callsign, fallback, icao, registration)
        if result:
            result = self._normalize_airports(result, True)
            self.with_aircraft_cache(icao, result)
            saved_at = time.time()
            retry_after = saved_at + INCOMPLETE_ROUTE_RETRY_SECONDS if not complete_route(result) else 0
            self._database.put_flight(callsign, result, saved_at + self.flight_cache_seconds,
                                      route_retry_after=retry_after)
            self.last_lookup_success = True
        return result or FlightMetadata(fallback)
