from __future__ import annotations

import argparse
import os
import socket
import threading
import time
from contextlib import closing
from dataclasses import dataclass

from .config import load_config
from .display import PanelDisplay, TerminalDisplay, airline_for_callsign, build_frame
from .marketing import MarketingCarrierResolver
from .sbs import parse_message
from .models import Aircraft
from .tracker import AircraftTracker, bearing_deg, distance_nm
from .display import marketing_icao


def receive_forever(tracker: AircraftTracker, host: str, port: int, stop: threading.Event) -> None:
    """Reconnect continuously, allowing a receiver restart without app restart."""
    while not stop.is_set():
        try:
            with closing(socket.create_connection((host, port), timeout=5)) as connection:
                connection.settimeout(1)
                with connection.makefile("r", encoding="ascii", errors="replace") as stream:
                    while not stop.is_set():
                        try:
                            message = parse_message(stream.readline())
                        except socket.timeout:
                            continue
                        if message:
                            tracker.update(message)
        except (ConnectionError, OSError):
            stop.wait(3)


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


def build_overview_aircraft(
    tracker: AircraftTracker, marketing: MarketingCarrierResolver,
) -> list[tuple[Aircraft, tuple[int, int, int]]]:
    """Color map aircraft from cache, falling back to the operating carrier."""
    overview = []
    for aircraft in tracker.all_aircraft():
        operating_icao = (aircraft.callsign or "").strip().upper()[:3]
        # This method only reads memory/SQLite cache and never calls an API.
        metadata = marketing.cached_or_fallback(aircraft.callsign, operating_icao)
        overview.append((aircraft, airline_for_callsign(metadata.marketing_icao).primary))
    return overview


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
    parser.add_argument("--cache-database-file", default="feederboard-cache.sqlite3", help="SQLite flight and airport cache")
    parser.add_argument("--overview-interval-seconds", default=60, type=float, help="Seconds between overview-map starts")
    parser.add_argument("--overview-duration-seconds", default=20, type=float, help="Seconds to show each overview map")
    parser.add_argument("--overview-radius-miles", default=200, type=float, help="Overview-map radius in statute miles")
    parser.add_argument("--overview-vertical-radius-miles", default=100, type=float, help="Overview-map vertical radius in statute miles")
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
        parser.set_defaults(**config)
    return parser


def main() -> None:
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument("--config", default="feederboard.json")
    config_path, _ = config_parser.parse_known_args()
    args = build_parser(load_config(config_path.config), config_path.config).parse_args()
    if (args.closest_count < 1 or args.dwell_seconds <= 0 or args.stale_seconds <= 0
            or args.overview_interval_seconds <= 0 or args.overview_duration_seconds <= 0
            or args.overview_radius_miles <= 0 or args.overview_vertical_radius_miles <= 0):
        raise SystemExit("timing, range, count, and stale values must be positive")
    if not -90 <= args.latitude <= 90 or not -180 <= args.longitude <= 180:
        raise SystemExit("latitude must be within -90..90 and longitude within -180..180")
    if args.display not in ("terminal", "panel"):
        raise SystemExit("display must be terminal or panel")
    try:
        display = PanelDisplay() if args.display == "panel" else TerminalDisplay()
    except (RuntimeError, OSError) as error:
        raise SystemExit(f"Unable to initialize display: {error}") from error
    tracker, stop = AircraftTracker(args.stale_seconds), threading.Event()
    marketing = MarketingCarrierResolver(
        args.flightradar_api_key, args.flightaware_api_key,
        args.cache_database_file,
    )
    receiver = threading.Thread(target=receive_forever, args=(tracker, args.host, args.port, stop), daemon=True)
    receiver.start()
    rotation = FlightRotation()
    generation = tracker.generation()
    next_overview = time.monotonic() + args.overview_interval_seconds
    overview_until = 0.0
    last_render_key: object | None = None
    try:
        while True:
            now = time.monotonic()
            if now >= next_overview and not rotation.is_dwelling(now):
                overview_until = now + args.overview_duration_seconds
                next_overview = now + args.overview_interval_seconds
            if now < overview_until:
                overview_aircraft = build_overview_aircraft(tracker, marketing)
                overview_key = (
                    "overview", args.overview_radius_miles, args.overview_vertical_radius_miles,
                    tuple(sorted((aircraft.hex_id, aircraft.latitude, aircraft.longitude, color)
                                 for aircraft, color in overview_aircraft)),
                )
                if overview_key != last_render_key:
                    display.render_overview(
                        overview_aircraft, args.latitude, args.longitude, args.overview_radius_miles,
                        args.overview_vertical_radius_miles,
                    )
                    last_render_key = overview_key
                generation = tracker.wait_for_change(generation, max(0, overview_until - time.monotonic()))
                continue
            now = time.monotonic()
            chosen = rotation.choose(
                tracker, args.latitude, args.longitude, args.closest_count,
                args.dwell_seconds, now,
            )
            if chosen:
                aircraft, distance = chosen
                bearing = bearing_deg(args.latitude, args.longitude, aircraft.latitude, aircraft.longitude)
                fallback = marketing_icao((aircraft.callsign or "")[:3])
                metadata = marketing.resolve(aircraft.callsign, fallback)
                frame = build_frame(
                    aircraft, distance, bearing, metadata.marketing_icao,
                    metadata.origin, metadata.destination, metadata.aircraft_type,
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
            overview_deadline = next_overview if next_overview > now else rotation.deadline
            deadline = min(rotation.deadline, overview_deadline)
            generation = tracker.wait_for_change(generation, max(0, deadline - time.monotonic()))
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        display.close()
        marketing.close()
