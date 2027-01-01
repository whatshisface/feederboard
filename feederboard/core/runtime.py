"""UI-independent flight tracking lifecycle and read/query API.

Create and use a session on one owner thread. Receiver and metadata I/O run in
background workers; cached queries never make HTTP requests. Front ends decide
which flights to enrich and when to redraw. Each process owns its live tracker,
but may use the same on-disk configuration, assets and SQLite cache.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
import threading
import time
import re

from .airframes import Airframes
from .config import AppConfig
from .control import ControlState
from .enrichment import MetadataLoader
from .identity import REGISTRATION_CALLSIGN, marketing_icao
from .marketing import MarketingCarrierResolver, SelectedFlightResolver
from .models import Aircraft, FlightMetadata
from .operators import unnamed_operator_code
from .peer_cache import PeerCache
from .receiver import EmptyFeedReconnect, FeedHealth, receive_forever, replay_forever
from .selection import FilteredTracker
from .tracker import AircraftTracker, bearing_deg


def cached_flight_metadata(aircraft, resolver):
    operating = (aircraft.callsign or '').strip().upper()[:3]
    return resolver.cached_or_fallback(aircraft.callsign, marketing_icao(operating), aircraft.hex_id)


def cache_aircraft_metadata(aircraft, metadata, resolver):
    callsign = (aircraft.callsign or '').strip().upper().replace(' ', '')
    registration = callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None
    return resolver.with_aircraft_cache(aircraft.hex_id, metadata, registration)


def submit_aircraft(loader, aircraft):
    for flight in aircraft:
        fallback = marketing_icao((flight.callsign or '').strip().upper()[:3])
        loader.submit(flight.callsign, fallback, flight.hex_id)


@dataclass(frozen=True)
class TrackedFlight:
    """A positioned flight with cached identity and observer-relative geometry."""
    aircraft: Aircraft
    metadata: FlightMetadata
    distance_nm: float
    bearing_deg: float
    priority: bool
    priority_kind: str | None = None


class FlightTrackingSession:
    """Own one generation of receiver, tracker, filtering and API workers.

    Configuration and gathering changes require a new session. ``needs_restart``
    lets a front end detect those changes without duplicating that policy.
    Screen controls do not stop data collection. Use as a context manager so
    workers and SQLite connections are closed even when rendering fails.
    """

    def __init__(self, config: AppConfig, control: ControlState | None = None,
                 revision: int | None = None, shutdown: threading.Event | None = None):
        self.control = control if control is not None else ControlState(config)
        self.revision = self.control.settings()[1] if revision is None else revision
        self.shutdown = shutdown if shutdown is not None else threading.Event()
        self.config = replace(config, airframes_enabled=False, flightradar_enabled=False, flightaware_enabled=False,
                              list_api_lookups=False, map_api_lookups=False) if config.replay else config
        self.stop = threading.Event()
        self.reconnect = threading.Event()
        self.gathering = self.control.effective()['gathering']
        self._cleanup = None
        self._started = False
        self._ready = False
        self._final_snapshot = None
        self._selected_loader = None
        self._airframes = None
        self._peer_cache = None
        self._peer_closed = False

    def __enter__(self):
        if self._started:
            raise RuntimeError('A tracking session can only be started once')
        self._started = True
        cleanup = self._cleanup = ExitStack()
        args = self.config
        try:
            self.tracker = AircraftTracker(args.stale_seconds, args.position_stale_seconds,
                                           args.trail_points, args.trail_duration_seconds)
            self.tracker.observer = self.control.observe
            self._feed_reconnect = EmptyFeedReconnect()
            self.health = FeedHealth(mode='replay' if args.replay else 'live')
            if args.peer_enabled and not args.replay:
                self._peer_cache = PeerCache(args, self.requests_allowed, serve_allowed=self.peer_serving_allowed)
                cleanup.callback(self._close_peer_cache)
            if args.airframes_enabled and args.airframes_api_key:
                self._airframes = Airframes(args.airframes_api_key, self.requests_allowed)
            options = dict(
                flightradar_api_key=args.flightradar_api_key, flightaware_api_key=args.flightaware_api_key,
                cache_database_path=args.cache_database_file,
                flightradar_enabled=args.flightradar_enabled, flightaware_enabled=args.flightaware_enabled,
                flight_cache_seconds=args.flight_cache_seconds, cache_seconds=args.metadata_retry_seconds,
                api_hourly_limit=args.api_hourly_limit, api_daily_limit=args.api_daily_limit,
                flightaware_daily_limit_usd=args.flightaware_daily_limit_usd,
                flightaware_monthly_limit_usd=args.flightaware_monthly_limit_usd,
                flightaware_usage_check_seconds=args.flightaware_usage_check_seconds,
                flightaware_request_cost_usd=args.flightaware_request_cost_usd,
                airport_overrides=args.airport_overrides, peer_cache=self._peer_cache,
                check_credit_usage=True, credit_check_session=self.control.credit_check_session,
                request_allowed=self.requests_allowed, airframes=self._airframes,
                operator_name_lookups=args.operator_name_lookups,
            )
            self._resolver_options = options
            self.resolver = MarketingCarrierResolver(**options)
            cleanup.callback(self.resolver.close)
            if self._peer_cache is not None:
                self._peer_cache.start(self.resolver._database)
            cleanup.callback(self._capture_final_snapshot)
            if self._peer_cache is not None:
                cleanup.callback(self._close_peer_cache)
            self.selected = FilteredTracker(self.tracker, args, self.metadata)
            self.loader = MetadataLoader(
                lambda: MarketingCarrierResolver(**options),
                retry_seconds=args.metadata_retry_seconds, refresh_seconds=min(60, args.flight_cache_seconds),
                maintenance=True,
                airframes_aircraft=self.tracker.all_aircraft if self._airframes else None,
            )
            cleanup.callback(self.loader.close)
            cleanup.callback(self._close_selected_loader)
            if args.replay:
                target = replay_forever
                worker_args = (self.tracker, args.replay, self.stop, self.health)
                worker_options = dict(interval=args.replay_interval, speed=args.replay_speed, loop=args.replay_loop)
            else:
                target = receive_forever
                worker_args = (self.tracker, args.host, args.port, self.stop, self.reconnect, self.health)
                worker_options = {}
            self.receiver = threading.Thread(target=target, args=worker_args, kwargs=worker_options,
                                             daemon=True, name='replay' if args.replay else 'receiver')
            # Signal both workers before waiting for either of them.
            cleanup.callback(lambda: self.receiver.join(timeout=6) if self.receiver.ident is not None else None)
            cleanup.callback(self._stop_workers)
            if self.gathering:
                self.receiver.start()
            self._ready = True
            return self
        except BaseException:
            self.close()
            raise

    def _close_peer_cache(self):
        if self._peer_cache is not None and not self._peer_closed:
            self._peer_closed = True
            self._peer_cache.close()

    def _stop_workers(self):
        self.stop.set()
        self.loader.stop()
        if self._selected_loader is not None:
            self._selected_loader.stop()

    def _close_selected_loader(self):
        if self._selected_loader is not None:
            self._selected_loader.close()

    def _capture_final_snapshot(self):
        # Registered before workers: run after they finish, while the owner
        # resolver is still open, so final usage includes in-flight requests.
        if self._ready:
            self._final_snapshot = self.snapshot()

    def close(self):
        if self._cleanup is not None:
            cleanup = self._cleanup
            try:
                cleanup.close()
            finally:
                self._cleanup = None

    def __exit__(self, *_):
        self.close()

    def needs_restart(self):
        return (self.control.settings()[1] != self.revision
                or self.control.effective()['gathering'] != self.gathering)

    def peer_serving_allowed(self):
        """Read-only LAN serving is independent of gathering and display hours."""
        return (not self.stop.is_set() and not self.shutdown.is_set()
                and self.control.settings()[1] == self.revision)

    def requests_allowed(self):
        return (not self.stop.is_set() and not self.shutdown.is_set()
                and not self.needs_restart() and self.control.effective()['gathering'])

    def metadata(self, aircraft):
        """Resolve identity from the shared cache, without initiating a lookup."""
        return cache_aircraft_metadata(
            aircraft, cached_flight_metadata(aircraft, self.resolver), self.resolver)

    def enrich(self, aircraft):
        """Queue optional paid enrichment, subject to controls and API budgets."""
        if self.requests_allowed():
            submit_aircraft(self.loader, aircraft)

    def operator_name(self, aircraft, metadata):
        """Read a learned name even when paid discovery is off."""
        code = unnamed_operator_code(aircraft, metadata)
        record = self.resolver.cached_operator(code) if code else None
        return (record.name or record.short_name) if record else None

    def discover_operator_name(self, aircraft, metadata):
        if not self.resolver.operator_lookup_available or not self._selected_requests_allowed():
            return False
        code = unnamed_operator_code(aircraft, metadata)
        if not code:
            return False
        record = self.resolver.cached_operator(code)
        return (record is None or record.retry_at <= time.time()) and self.loader.submit_operator(code)

    def _selected_requests_allowed(self):
        return self.requests_allowed() and self.control.effective()['screen']

    def refresh_selected(self, hex_id):
        """Queue a refresh for a missing, expired, or incomplete selected route.

        Try LAN peers first when enabled, then Airframes. A tap can request
        FR24 with its usual quotas when Airframes is configured.
        """
        args = self.config
        if not self._ready or self._cleanup is None or args.replay or not self._selected_requests_allowed():
            return False
        fr24_available = args.flightradar_enabled and bool(args.flightradar_api_key)
        if not (self.resolver.operator_lookup_available or self._peer_cache or self._airframes or fr24_available):
            return False
        ident = str(hex_id or '').strip().upper()
        if not re.fullmatch(r'[0-9A-F]{6}', ident):
            return False
        aircraft = self.tracker.aircraft(ident)
        if (aircraft is None or aircraft.latitude is None or aircraft.longitude is None
                or aircraft.position_seen is None or not (aircraft.callsign or '').strip()
                or time.time() - aircraft.position_seen.timestamp() > args.position_stale_seconds):
            return False
        name_queued = (self.discover_operator_name(aircraft, self.metadata(aircraft))
                       if self.resolver.operator_lookup_available else False)
        if not (self._peer_cache or self._airframes or fr24_available) or self.resolver.metadata_current(aircraft.callsign):
            return name_queued
        if self._selected_loader is None:
            options = dict(self._resolver_options, request_allowed=self._selected_requests_allowed)
            self._selected_loader = MetadataLoader(
                lambda: SelectedFlightResolver(**options),
                retry_seconds=args.metadata_retry_seconds, refresh_seconds=min(60, args.flight_cache_seconds),
            )
        fallback = marketing_icao(aircraft.callsign.strip().upper()[:3])
        return self._selected_loader.submit(aircraft.callsign, fallback, aircraft.hex_id) or name_queued

    def flights(self, count=None, *, origin=None):
        """Return fresh eligible flights, priorities first then nearest first."""
        latitude, longitude = origin if origin is not None else (self.config.latitude, self.config.longitude)
        flights = []
        for aircraft, distance in self.selected.closest(latitude, longitude, count):
            kind = self.selected.priority_kind(aircraft)
            flights.append(TrackedFlight(
                aircraft=aircraft, metadata=self.metadata(aircraft), distance_nm=distance,
                bearing_deg=bearing_deg(latitude, longitude, aircraft.latitude, aircraft.longitude),
                priority=kind is not None, priority_kind=kind,
            ))
        return tuple(flights)

    def poll(self):
        """Drain completed enrichment; return whether cached presentation changed."""
        if self.gathering and not self.config.replay and self._feed_reconnect.update(
                bool(self.tracker.closest(self.config.latitude, self.config.longitude, 1)), time.monotonic()):
            self.reconnect.set()
        changed = bool(self.loader.drain())
        if self._airframes:
            changed = self.loader.airframes_changed() or changed
        if self._selected_loader is not None:
            changed = bool(self._selected_loader.drain()) or changed
        return changed

    def wait_for_change(self, generation, timeout=0.5):
        return self.tracker.wait_for_change(generation, timeout)

    def peer_status(self):
        return self._peer_cache.snapshot() if self._peer_cache is not None else {'enabled': False}

    def snapshot(self):
        """Return transport/worker health and usage, independent of UI scenes."""
        if self._cleanup is None and self._final_snapshot is not None:
            return dict(self._final_snapshot)
        status = dict(feed=self.health.snapshot(), metadata=self.loader.snapshot(),
                    tracked=len(self.tracker.all_aircraft()), visible=len(self.selected.all_aircraft()),
                    api_usage_today_utc=self.resolver.usage(), effective=self.control.effective(),
                    applied_revision=self.revision)
        if self._peer_cache is not None:
            status['peer_cache'] = self._peer_cache.snapshot()
        if self._selected_loader is not None:
            status['selected_metadata'] = self._selected_loader.snapshot()
        return status
