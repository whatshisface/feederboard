from __future__ import annotations

import argparse
import os
import queue
import re
import socket
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from typing import Callable

from .config import load_config
from .display import (
    PanelDisplay, TerminalDisplay, build_frame, flight_list_color,
    marketing_icao,
)
from .marketing import MarketingCarrierResolver
from .sbs import parse_message
from .models import Aircraft, FlightMetadata
from .tracker import AircraftTracker, bearing_deg, distance_nm


REGISTRATION_CALLSIGN = re.compile(r"N[0-9]{1,5}[A-Z]{0,2}")


def parse_overview_zoom_levels(value: object) -> tuple[float, ...]:
    """Parse positive map zoom factors from JSON or a comma-separated CLI value."""
    values = value.split(",") if isinstance(value, str) else value
    try:
        levels = tuple(float(level) for level in values)  # type: ignore[union-attr]
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError(
            "zoom levels must be positive numbers separated by commas"
        ) from error
    if not levels or any(level <= 0 for level in levels):
        raise argparse.ArgumentTypeError("zoom levels must be positive numbers")
    return levels


def cache_aircraft_metadata(
    aircraft: Aircraft, metadata: FlightMetadata,
    marketing: MarketingCarrierResolver,
) -> FlightMetadata:
    """Reuse metadata by ICAO hex and learn registration-like ADS-B idents."""
    callsign = (aircraft.callsign or "").strip().upper().replace(" ", "")
    observed_registration = (
        callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None
    )
    return marketing.with_aircraft_cache(
        aircraft.hex_id, metadata, observed_registration,
    )


def receive_forever(
    tracker: AircraftTracker, host: str, port: int, stop: threading.Event,
    reconnect: threading.Event | None = None,
) -> None:
    """Reconnect continuously, allowing a receiver restart without app restart."""
    reconnect = reconnect or threading.Event()
    while not stop.is_set():
        reconnect.clear()
        try:
            with closing(socket.create_connection((host, port), timeout=5)) as connection:
                connection.settimeout(1)
                with connection.makefile("r", encoding="ascii", errors="replace") as stream:
                    while not stop.is_set() and not reconnect.is_set():
                        try:
                            line = stream.readline()
                        except socket.timeout:
                            continue
                        if not line:
                            break
                        message = parse_message(line)
                        if message:
                            tracker.update(message)
        except (ConnectionError, OSError):
            stop.wait(3)


@dataclass
class EmptyFeedReconnect:
    """Request receiver resets when a previously active feed becomes empty."""

    retry_seconds: float = 60.0
    saw_aircraft: bool = False
    next_retry: float | None = None

    def update(self, has_aircraft: bool, now: float) -> bool:
        if has_aircraft:
            self.saw_aircraft = True
            self.next_retry = None
            return False
        if not self.saw_aircraft:
            return False
        if self.next_retry is None or now >= self.next_retry:
            self.next_retry = now + self.retry_seconds
            return True
        return False

    def limit_deadline(self, deadline: float) -> float:
        if self.next_retry is None:
            return deadline
        return min(deadline, self.next_retry)


@dataclass
class FlightRotation:
    """Keep a selected flight pinned while refreshing its available data."""

    index: int = 0
    current: Aircraft | None = None
    deadline: float = 0.0

    def choose(
        self, tracker: AircraftTracker, latitude: float, longitude: float,
        count: int, dwell_seconds: float, now: float,
    ) -> tuple[Aircraft, float] | None:
        if self.current is not None and now < self.deadline:
            updated = tracker.aircraft(self.current.hex_id)
            if updated is not None and updated.latitude is not None and updated.longitude is not None:
                self.current = updated
            assert self.current.latitude is not None and self.current.longitude is not None
            return self.current, distance_nm(
                latitude, longitude, self.current.latitude, self.current.longitude,
            )

        nearby = tracker.closest(latitude, longitude, count)
        if not nearby:
            self.current = None
            self.deadline = now + dwell_seconds
            return None

        chosen = nearby[self.index % len(nearby)]
        self.index += 1
        self.current = chosen[0]
        self.deadline = now + dwell_seconds
        return chosen

    def is_dwelling(self, now: float) -> bool:
        return self.current is not None and now < self.deadline

    def next_aircraft(
        self, tracker: AircraftTracker, latitude: float, longitude: float,
        count: int,
    ) -> Aircraft | None:
        """Peek at the next rotation candidate without advancing the index."""
        nearby = tracker.closest(latitude, longitude, count)
        return nearby[self.index % len(nearby)][0] if nearby else None


@dataclass
class SupplementalSceneRotation:
    """Run the map and nearby-flight list between single-flight dwells."""

    next_cycle: float
    scene: str | None = None
    deadline: float = 0.0
    started_at: float = 0.0

    def update(
        self, now: float, flight_is_dwelling: bool, interval_seconds: float,
        overview_duration_seconds: float, list_duration_seconds: float,
    ) -> str | None:
        if self.scene is not None and now < self.deadline:
            return self.scene
        if self.scene == "overview":
            self.scene = None
            if list_duration_seconds > 0:
                self.scene = "list"
                self.started_at = now
                self.deadline = now + list_duration_seconds
                return self.scene
            if self.next_cycle <= now:
                self.next_cycle = now + interval_seconds
        if self.scene == "list":
            self.scene = None
            if self.next_cycle <= now:
                self.next_cycle = now + interval_seconds
        if now >= self.next_cycle and not flight_is_dwelling:
            self.next_cycle = now + interval_seconds
            if overview_duration_seconds > 0:
                self.scene = "overview"
                self.started_at = now
                self.deadline = now + overview_duration_seconds
            elif list_duration_seconds > 0:
                self.scene = "list"
                self.started_at = now
                self.deadline = now + list_duration_seconds
        return self.scene


@dataclass
class OverviewZoomRotation:
    """Cycle map radii using configured zoom factors."""

    levels: tuple[float, ...]
    index: int = 0

    def next(self, base_radius_miles: float) -> tuple[float, float]:
        zoom = self.levels[self.index % len(self.levels)]
        self.index += 1
        return zoom, base_radius_miles / zoom


@dataclass(frozen=True)
class FlightListSnapshot:
    """A fixed nearest-flight ranking that advances in five-row pages."""

    flights: tuple[tuple[Aircraft, float, FlightMetadata], ...]
    started_at: float
    page_seconds: float
    page_size: int = 5

    def page_index(self, now: float) -> int:
        last_page = max(0, (len(self.flights) - 1) // self.page_size)
        elapsed = max(0.0, now - self.started_at)
        return min(int(elapsed // self.page_seconds), last_page)

    def page(self, now: float) -> list[tuple[Aircraft, float, FlightMetadata]]:
        start = self.page_index(now) * self.page_size
        return list(self.flights[start:start + self.page_size])

    def live_page(
        self, now: float, tracker: AircraftTracker,
        latitude: float, longitude: float,
        metadata_updates: dict[str, FlightMetadata],
    ) -> list[tuple[Aircraft, float, FlightMetadata]]:
        """Refresh row values while retaining the snapshot's original order."""
        start = self.page_index(now) * self.page_size
        rows = []
        for index in range(start, min(start + self.page_size, len(self.flights))):
            saved_aircraft, saved_distance, saved_metadata = self.flights[index]
            aircraft = tracker.aircraft(saved_aircraft.hex_id) or saved_aircraft
            distance = saved_distance
            if aircraft.latitude is not None and aircraft.longitude is not None:
                distance = distance_nm(
                    latitude, longitude, aircraft.latitude, aircraft.longitude,
                )
            callsign = (aircraft.callsign or "").strip().upper()
            rows.append((
                aircraft, distance, metadata_updates.get(callsign, saved_metadata),
            ))
        return rows

    def prefetch_indices(self, now: float) -> range:
        """Return rows on the current page and the immediately following page."""
        start = self.page_index(now) * self.page_size
        return range(start, min(start + self.page_size * 2, len(self.flights)))

    def next_page_at(self, now: float) -> float | None:
        page_index = self.page_index(now)
        if (page_index + 1) * self.page_size >= len(self.flights):
            return None
        return self.started_at + (page_index + 1) * self.page_seconds


class MetadataLoader:
    """Resolve flight metadata serially without blocking display rendering."""

    def __init__(
        self, resolver_factory: Callable[[], MarketingCarrierResolver],
    ) -> None:
        self._resolver_factory = resolver_factory
        self._requests: queue.Queue[tuple[str, str, str] | None] = queue.Queue()
        self._results: queue.Queue[tuple[str, FlightMetadata]] = queue.Queue()
        self._requested: set[str] = set()
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(
        self, callsign: str | None, fallback: str, icao: str,
    ) -> None:
        callsign = (callsign or "").strip().upper()
        icao = str(icao or "").strip().upper()
        with self._lock:
            if not callsign or callsign in self._requested:
                return
            self._requested.add(callsign)
            self._pending.add(callsign)
        self._requests.put((callsign, fallback, icao))

    def drain(self) -> list[tuple[str, FlightMetadata]]:
        results = []
        while True:
            try:
                results.append(self._results.get_nowait())
            except queue.Empty:
                return results

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._pending)

    def close(self) -> None:
        self._stop.set()
        self._requests.put(None)

    def _run(self) -> None:
        resolver = self._resolver_factory()
        try:
            while not self._stop.is_set():
                request = self._requests.get()
                if request is None or self._stop.is_set():
                    break
                callsign, fallback, icao = request
                metadata = resolver.resolve(callsign, fallback)
                observed_registration = (
                    callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None
                )
                metadata = resolver.with_aircraft_cache(
                    icao, metadata, observed_registration,
                )
                self._results.put((callsign, metadata))
                with self._lock:
                    self._pending.discard(callsign)
        finally:
            resolver.close()


def build_overview_aircraft(
    tracker: AircraftTracker, marketing: MarketingCarrierResolver,
) -> list[tuple[Aircraft, tuple[int, int, int]]]:
    """Color map aircraft from cache, falling back to the operating carrier."""
    overview = []
    for aircraft in tracker.all_aircraft():
        operating_icao = (aircraft.callsign or "").strip().upper()[:3]
        # This method only reads memory/SQLite cache and never calls an API.
        metadata = marketing.cached_or_fallback(aircraft.callsign, operating_icao)
        overview.append((aircraft, flight_list_color(aircraft, metadata)))
    return overview


def build_nearby_flights(
    tracker: AircraftTracker, marketing: MarketingCarrierResolver,
    latitude: float, longitude: float, count: int | None = None,
) -> list[tuple[Aircraft, float, FlightMetadata]]:
    """Build a distance-sorted list immediately from cached metadata."""
    flights = []
    for aircraft, distance in tracker.closest(latitude, longitude, count):
        operating_icao = (aircraft.callsign or "").strip().upper()[:3]
        fallback = marketing_icao(operating_icao)
        metadata = marketing.cached_or_fallback(aircraft.callsign, fallback)
        flights.append((aircraft, distance, metadata))
    return flights


def build_parser(config: dict | None = None, config_path: str = "feederboard.json") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Show nearest aircraft from a BaseStation receiver.")
    parser.add_argument("--display", choices=("terminal", "panel"), default="terminal", help="Output mode (default: terminal)")
    parser.add_argument("--latitude", default=38.85644, type=float, help="Display latitude (default: 38.85644)")
    parser.add_argument("--longitude", default=-77.18697, type=float, help="Display longitude (default: -77.18697)")
    parser.add_argument("--host", default="10.0.1.230")
    parser.add_argument("--port", default=30003, type=int)
    parser.add_argument("--closest-count", default=5, type=int)
    parser.add_argument("--dwell-seconds", default=10, type=float)
    parser.add_argument("--flightradar-api-key", default=os.getenv("FR24_API_TOKEN"), help="FlightRadar24 API token; defaults to FR24_API_TOKEN")
    parser.add_argument("--flightaware-api-key", default=os.getenv("FLIGHTAWARE_API_KEY"), help="AeroAPI key; defaults to FLIGHTAWARE_API_KEY")
    parser.add_argument(
        "--flightradar-enabled", action=argparse.BooleanOptionalAction,
        default=True, help="Allow all Flightradar24 API requests",
    )
    parser.add_argument(
        "--flightaware-enabled", action=argparse.BooleanOptionalAction,
        default=True, help="Allow all FlightAware API requests",
    )
    parser.add_argument("--cache-database-file", default="feederboard-cache.sqlite3", help="SQLite flight and airport cache")
    parser.add_argument("--overview-interval-seconds", default=60, type=float, help="Seconds between map/list cycle starts")
    parser.add_argument("--overview-duration-seconds", default=20, type=float, help="Seconds to show each overview map; 0 disables it")
    parser.add_argument("--list-duration-seconds", default=20, type=float, help="Seconds to show the nearby-flight list; 0 disables it")
    parser.add_argument("--list-page-seconds", default=5, type=float, help="Seconds between five-flight list pages")
    parser.add_argument(
        "--list-api-lookups", action=argparse.BooleanOptionalAction,
        default=False,
        help="Allow API metadata lookups while creating the list snapshot",
    )
    parser.add_argument("--overview-radius-miles", default=200, type=float, help="Overview-map radius in statute miles")
    parser.add_argument(
        "--overview-zoom-levels", default=(1.0, 2.0, 3.0),
        type=parse_overview_zoom_levels,
        help="Comma-separated map zoom factors, cycled each time the map appears",
    )
    parser.add_argument("--stale-seconds", default=120, type=float)
    parser.add_argument("--config", default=config_path, help="JSON configuration file (default: feederboard.json)")
    parser.add_argument("--once", action="store_true", help="Render one available frame then exit.")
    if config:
        # An empty key is a placeholder, not an instruction to discard a key
        # supplied via FLIGHTAWARE_API_KEY.
        config = {
            key: value for key, value in config.items()
            if key not in {"flightradar_api_key", "flightaware_api_key"} or value
        }
        if "overview_zoom_levels" in config:
            config["overview_zoom_levels"] = parse_overview_zoom_levels(
                config["overview_zoom_levels"]
            )
        parser.set_defaults(**config)
    return parser


def main() -> None:
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument("--config", default="feederboard.json")
    config_path, _ = config_parser.parse_known_args()
    args = build_parser(load_config(config_path.config), config_path.config).parse_args()
    if (args.closest_count < 1 or args.dwell_seconds <= 0 or args.stale_seconds <= 0
            or args.overview_interval_seconds <= 0 or args.overview_duration_seconds < 0
            or args.list_duration_seconds < 0 or args.list_page_seconds <= 0
            or args.overview_radius_miles <= 0):
        raise SystemExit(
            "range, count, interval, dwell, and stale values must be positive; "
            "map and list durations may be zero"
        )
    if not -90 <= args.latitude <= 90 or not -180 <= args.longitude <= 180:
        raise SystemExit("latitude must be within -90..90 and longitude within -180..180")
    if args.display not in ("terminal", "panel"):
        raise SystemExit("display must be terminal or panel")
    try:
        display = PanelDisplay() if args.display == "panel" else TerminalDisplay()
    except (RuntimeError, OSError) as error:
        raise SystemExit(f"Unable to initialize display: {error}") from error
    tracker, stop = AircraftTracker(args.stale_seconds), threading.Event()
    reconnect = threading.Event()
    feed_reconnect = EmptyFeedReconnect()
    marketing = MarketingCarrierResolver(
        args.flightradar_api_key, args.flightaware_api_key,
        args.cache_database_file,
        flightradar_enabled=args.flightradar_enabled,
        flightaware_enabled=args.flightaware_enabled,
    )
    metadata_loader = MetadataLoader(lambda: MarketingCarrierResolver(
        args.flightradar_api_key, args.flightaware_api_key,
        args.cache_database_file,
        legacy_metadata_path=None, legacy_airport_path=None,
        flightradar_enabled=args.flightradar_enabled,
        flightaware_enabled=args.flightaware_enabled,
    ))
    metadata_updates: dict[str, FlightMetadata] = {}
    receiver = threading.Thread(
        target=receive_forever,
        args=(tracker, args.host, args.port, stop, reconnect),
        daemon=True,
    )
    receiver.start()
    rotation = FlightRotation()
    generation = tracker.generation()
    scenes = SupplementalSceneRotation(
        time.monotonic() + args.overview_interval_seconds,
    )
    overview_zooms = OverviewZoomRotation(args.overview_zoom_levels)
    active_overview_zoom = 1.0
    active_overview_radius = args.overview_radius_miles
    list_snapshot: FlightListSnapshot | None = None
    single_prefetched_for: str | None = None
    last_render_key: object | None = None
    try:
        while True:
            now = time.monotonic()
            has_aircraft = bool(tracker.closest(
                args.latitude, args.longitude, 1,
            ))
            if feed_reconnect.update(has_aircraft, now):
                reconnect.set()
            for callsign, metadata in metadata_loader.drain():
                metadata_updates[callsign] = metadata
            previous_scene = scenes.scene
            scene = scenes.update(
                now, rotation.is_dwelling(now), args.overview_interval_seconds,
                args.overview_duration_seconds, args.list_duration_seconds,
            )
            if scene == "overview":
                if previous_scene != "overview":
                    active_overview_zoom, active_overview_radius = overview_zooms.next(
                        args.overview_radius_miles,
                    )
                list_snapshot = None
                single_prefetched_for = None
                overview_aircraft = build_overview_aircraft(tracker, marketing)
                overview_key = (
                    "overview", active_overview_zoom, active_overview_radius,
                    tuple(sorted((aircraft.hex_id, aircraft.latitude, aircraft.longitude, color)
                                 for aircraft, color in overview_aircraft)),
                )
                if overview_key != last_render_key:
                    display.render_overview(
                        overview_aircraft, args.latitude, args.longitude,
                        active_overview_radius,
                    )
                    last_render_key = overview_key
                wait_deadline = feed_reconnect.limit_deadline(scenes.deadline)
                if metadata_loader.has_pending():
                    wait_deadline = min(wait_deadline, time.monotonic() + 0.1)
                generation = tracker.wait_for_change(
                    generation, max(0, wait_deadline - time.monotonic()),
                )
                continue
            if scene == "list":
                single_prefetched_for = None
                if list_snapshot is None:
                    initial_flights = build_nearby_flights(
                        tracker, marketing, args.latitude, args.longitude,
                    )
                    list_snapshot = FlightListSnapshot(
                        tuple((aircraft, distance, cache_aircraft_metadata(
                            aircraft, metadata, marketing,
                        )) for aircraft, distance, metadata in initial_flights),
                        scenes.started_at,
                        args.list_page_seconds,
                    )
                page_index = list_snapshot.page_index(now)
                if args.list_api_lookups:
                    for index in list_snapshot.prefetch_indices(now):
                        saved_aircraft = list_snapshot.flights[index][0]
                        aircraft = tracker.aircraft(saved_aircraft.hex_id) or saved_aircraft
                        operating_icao = (aircraft.callsign or "").strip().upper()[:3]
                        metadata_loader.submit(
                            aircraft.callsign, marketing_icao(operating_icao),
                            aircraft.hex_id,
                        )
                nearby_flights = list_snapshot.live_page(
                    now, tracker, args.latitude, args.longitude, metadata_updates,
                )
                nearby_flights = [
                    (aircraft, distance, cache_aircraft_metadata(
                        aircraft, metadata, marketing,
                    ))
                    for aircraft, distance, metadata in nearby_flights
                ]
                list_key = (
                    "list", page_index,
                    tuple((
                        aircraft.hex_id, aircraft.callsign, aircraft.altitude_ft,
                        distance, metadata,
                    ) for aircraft, distance, metadata in nearby_flights),
                )
                if list_key != last_render_key:
                    display.render_flight_list(nearby_flights)
                    last_render_key = list_key
                next_page_at = list_snapshot.next_page_at(now)
                list_deadline = feed_reconnect.limit_deadline(min(
                    scenes.deadline,
                    next_page_at if next_page_at is not None else scenes.deadline,
                ))
                if metadata_loader.has_pending():
                    list_deadline = min(list_deadline, time.monotonic() + 0.1)
                generation = tracker.wait_for_change(
                    generation, max(0, list_deadline - time.monotonic()),
                )
                continue
            list_snapshot = None
            now = time.monotonic()
            chosen = rotation.choose(
                tracker, args.latitude, args.longitude, args.closest_count,
                args.dwell_seconds, now,
            )
            if chosen:
                aircraft, distance = chosen
                bearing = bearing_deg(args.latitude, args.longitude, aircraft.latitude, aircraft.longitude)
                fallback = marketing_icao((aircraft.callsign or "")[:3])
                callsign = (aircraft.callsign or "").strip().upper()
                metadata_loader.submit(callsign, fallback, aircraft.hex_id)
                if single_prefetched_for != aircraft.hex_id:
                    next_aircraft = rotation.next_aircraft(
                        tracker, args.latitude, args.longitude, args.closest_count,
                    )
                    if next_aircraft is not None:
                        next_callsign = (next_aircraft.callsign or "").strip().upper()
                        next_operating_icao = next_callsign[:3]
                        metadata_loader.submit(
                            next_callsign, marketing_icao(next_operating_icao),
                            next_aircraft.hex_id,
                        )
                    single_prefetched_for = aircraft.hex_id
                metadata = metadata_updates.get(
                    callsign,
                    marketing.cached_or_fallback(callsign, fallback),
                )
                metadata = cache_aircraft_metadata(aircraft, metadata, marketing)
                frame = build_frame(
                    aircraft, distance, bearing, metadata.marketing_icao,
                    metadata.origin, metadata.destination, metadata.aircraft_type,
                    metadata.registration,
                )
                frame_key = (
                    "flight", aircraft.hex_id, aircraft.callsign, aircraft.altitude_ft,
                    aircraft.groundspeed_kts, aircraft.track_deg, aircraft.latitude,
                    aircraft.longitude, aircraft.vertical_rate_fpm, aircraft.on_ground,
                    distance, bearing, metadata,
                )
                if frame_key != last_render_key:
                    display.render(frame)
                    last_render_key = frame_key
                if args.once:
                    return
            else:
                if last_render_key != ("waiting",):
                    display.render_waiting()
                    last_render_key = ("waiting",)
            # A data update redraws the current aircraft immediately; timeout
            # advances the rotating nearest-aircraft selection.
            scene_deadline = (
                scenes.next_cycle if scenes.next_cycle > now else rotation.deadline
            )
            deadline = feed_reconnect.limit_deadline(min(
                rotation.deadline, scene_deadline,
            ))
            if metadata_loader.has_pending():
                deadline = min(deadline, time.monotonic() + 0.1)
            generation = tracker.wait_for_change(generation, max(0, deadline - time.monotonic()))
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        metadata_loader.close()
        display.close()
        marketing.close()
