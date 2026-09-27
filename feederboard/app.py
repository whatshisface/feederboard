"""Application composition; scene policy and I/O live in dedicated modules."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import replace
import json
import logging
import signal
import sqlite3
import sys
import threading
import time

from .config import AppConfig, build_parser, load_config, parse_overview_zoom_levels
from .diagnostics import diagnose, write_status
from .display import PanelDisplay, TerminalDisplay, build_frame, flight_list_color, marketing_icao
from .enrichment import MetadataLoader, REGISTRATION_CALLSIGN
from .marketing import MarketingCarrierResolver
from .models import Aircraft, FlightMetadata
from .preferences import brightness_at
from .receiver import FeedHealth, receive_forever, replay_forever
from .scenes import EmptyFeedReconnect, FlightRotation, FlightListSnapshot, OverviewZoomRotation, SupplementalSceneRotation
from .selection import FilteredTracker
from .tracker import AircraftTracker, bearing_deg, distance_nm

log = logging.getLogger(__name__)


def cache_aircraft_metadata(aircraft, metadata, marketing):
    callsign = (aircraft.callsign or '').strip().upper().replace(' ', '')
    registration = callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None
    return marketing.with_aircraft_cache(aircraft.hex_id, metadata, registration)


def build_overview_aircraft(tracker, marketing):
    overview = []
    for aircraft in tracker.all_aircraft():
        operating = (aircraft.callsign or '').strip().upper()[:3]
        metadata = marketing.cached_or_fallback(aircraft.callsign, marketing_icao(operating), aircraft.hex_id)
        overview.append((aircraft, flight_list_color(aircraft, metadata)))
    return overview


def build_nearby_flights(tracker, marketing, latitude, longitude, count=None):
    flights = []
    for aircraft, distance in tracker.closest(latitude, longitude, count):
        fallback = marketing_icao((aircraft.callsign or '').strip().upper()[:3])
        metadata = marketing.cached_or_fallback(aircraft.callsign, fallback, aircraft.hex_id)
        flights.append((aircraft, distance, metadata))
    return flights


def run(args: AppConfig) -> int:
    if args.replay:
        args = replace(args, flightradar_enabled=False, flightaware_enabled=False,
                       list_api_lookups=False)
    stop, reconnect = threading.Event(), threading.Event()
    previous_scene = None
    status_path = args.status_file
    tracker = AircraftTracker(args.stale_seconds, args.position_stale_seconds,
                              args.trail_points, args.trail_duration_seconds)
    selected = FilteredTracker(tracker, args)
    health = FeedHealth(mode='replay' if args.replay else 'live')
    resolver_options = dict(
        flightradar_api_key=args.flightradar_api_key, flightaware_api_key=args.flightaware_api_key,
        cache_database_path=args.cache_database_file,
        flightradar_enabled=args.flightradar_enabled, flightaware_enabled=args.flightaware_enabled,
        flight_cache_seconds=args.flight_cache_seconds, cache_seconds=args.metadata_retry_seconds,
        api_hourly_limit=args.api_hourly_limit, api_daily_limit=args.api_daily_limit,
    )
    with ExitStack() as cleanup:
        marketing = MarketingCarrierResolver(**resolver_options)
        cleanup.callback(marketing.close)
        display = PanelDisplay() if args.display == 'panel' else TerminalDisplay()
        cleanup.callback(display.close)
        display.map_details = args.map_details
        display.position_stale_seconds = args.position_stale_seconds
        loader = MetadataLoader(
            lambda: MarketingCarrierResolver(**resolver_options, legacy_metadata_path=None, legacy_airport_path=None),
            retry_seconds=args.metadata_retry_seconds, refresh_seconds=min(60, args.flight_cache_seconds),
        )
        def finish_metadata():
            loader.close()
            try:
                write_status(status_path, {'running': False, 'scene': previous_scene,
                    'feed': health.snapshot(), 'metadata': loader.snapshot(),
                    'api_usage_today_utc': marketing.usage()})
            except OSError:
                pass
        cleanup.callback(finish_metadata)
        if args.replay:
            receiver = threading.Thread(target=replay_forever, args=(tracker, args.replay, stop, health),
                kwargs=dict(interval=args.replay_interval, speed=args.replay_speed, loop=args.replay_loop), daemon=True, name='replay')
        else:
            receiver = threading.Thread(target=receive_forever,
                args=(tracker, args.host, args.port, stop, reconnect, health), daemon=True, name='receiver')
        receiver.start()
        cleanup.callback(lambda: receiver.join(timeout=6))
        cleanup.callback(stop.set)
        if threading.current_thread() is threading.main_thread():
            for name in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(name, lambda *_: stop.set())
                cleanup.callback(signal.signal, name, previous)
        rotation = FlightRotation()
        feed_reconnect = EmptyFeedReconnect()
        scenes = SupplementalSceneRotation(time.monotonic() + args.overview_interval_seconds)
        zooms = OverviewZoomRotation(args.overview_zoom_levels)
        active_radius = args.overview_radius_miles
        snapshot = None
        previous_scene = None
        last_key = None
        next_status = 0
        status_path = args.status_file
        generation = tracker.generation()
        rendered_flight = False
        while not stop.is_set():
            now = time.monotonic()
            if loader.drain():
                last_key = None
            feed = health.snapshot()
            worker = loader.snapshot()
            # Filters must not make a healthy feed appear empty to reconnect policy.
            if not args.replay and feed_reconnect.update(bool(tracker.closest(args.latitude, args.longitude, 1)), now):
                reconnect.set()
            pinned = selected.pinned()
            if pinned or args.scene == 'flight':
                scene = 'flight'
            elif args.scene != 'auto':
                scene = args.scene
            else:
                scene = scenes.update(now, rotation.is_dwelling(now), args.overview_interval_seconds,
                                      args.overview_duration_seconds, args.list_duration_seconds) or 'flight'
            if scene != previous_scene:
                snapshot = None
                if scene == 'overview':
                    _, active_radius = zooms.next(args.overview_radius_miles)
            display.brightness = brightness_at(args)
            age = feed['message_age_seconds']
            display.status_color = (None if age is not None and age < args.stale_seconds else (255, 170, 0)) if feed['connected'] else (220, 25, 20)
            display.api_problem = bool(worker['last_error'])
            decoration = (display.brightness, display.status_color, display.api_problem)
            if scene == 'overview':
                aircraft_colors = build_overview_aircraft(selected, marketing)
                key = (scene, active_radius, decoration, int(now) if args.map_details else None,
                       tuple((a.hex_id, a.latitude, a.longitude, a.trail, c) for a, c in aircraft_colors))
                if key != last_key:
                    display.render_overview(aircraft_colors, args.latitude, args.longitude, active_radius)
                    last_key = key
            elif scene == 'list':
                # Fixed list mode starts a fresh interval after its pages have had time to display.
                refresh_after = max(args.list_duration_seconds, args.list_page_seconds * ((len(snapshot.flights) + 4) // 5)) if snapshot else 0
                if snapshot is None or (args.scene == 'list' and now >= snapshot.started_at + refresh_after):
                    snapshot = FlightListSnapshot(tuple(build_nearby_flights(selected, marketing, args.latitude, args.longitude)), now, args.list_page_seconds)
                if args.list_api_lookups:
                    for index in snapshot.prefetch_indices(now):
                        saved = snapshot.flights[index][0]
                        aircraft = selected.aircraft(saved.hex_id)
                        if aircraft:
                            loader.submit(aircraft.callsign, marketing_icao((aircraft.callsign or '')[:3]), aircraft.hex_id)
                rows = []
                for aircraft, distance, _ in snapshot.live_page(now, selected, args.latitude, args.longitude, {}):
                    metadata = marketing.cached_or_fallback(aircraft.callsign, marketing_icao((aircraft.callsign or '')[:3]), aircraft.hex_id)
                    rows.append((aircraft, distance, cache_aircraft_metadata(aircraft, metadata, marketing)))
                key = (scene, snapshot.page_index(now), decoration,
                       tuple((a.hex_id, a.callsign, a.altitude_ft, d, m) for a, d, m in rows))
                if key != last_key:
                    display.render_flight_list(rows)
                    last_key = key
            else:
                chosen = (pinned, distance_nm(args.latitude, args.longitude, pinned.latitude, pinned.longitude)) if pinned else rotation.choose(
                    selected, args.latitude, args.longitude, args.closest_count, args.dwell_seconds, now)
                if chosen:
                    aircraft, distance = chosen
                    fallback = marketing_icao((aircraft.callsign or '').strip().upper()[:3])
                    loader.submit(aircraft.callsign, fallback, aircraft.hex_id)
                    if pinned is None:
                        following = rotation.next_aircraft(selected, args.latitude, args.longitude, args.closest_count)
                        if following:
                            loader.submit(following.callsign, marketing_icao((following.callsign or '')[:3]), following.hex_id)
                    metadata = cache_aircraft_metadata(aircraft,
                        marketing.cached_or_fallback(aircraft.callsign, fallback, aircraft.hex_id), marketing)
                    bearing = bearing_deg(args.latitude, args.longitude, aircraft.latitude, aircraft.longitude)
                    frame = build_frame(aircraft, distance, bearing, metadata.marketing_icao,
                                        metadata.origin, metadata.destination, metadata.aircraft_type, metadata.registration)
                    key = (scene, decoration, aircraft.hex_id, aircraft.callsign, aircraft.latitude, aircraft.longitude,
                           aircraft.altitude_ft, aircraft.groundspeed_kts, aircraft.track_deg, aircraft.vertical_rate_fpm, metadata)
                    if key != last_key:
                        display.render(frame)
                        last_key = key
                    rendered_flight = True
                else:
                    title = 'REPLAY COMPLETE' if feed['finished'] else 'NO AIRCRAFT' if feed['connected'] else 'FEED OFFLINE'
                    detail = 'FILTERED OUT' if tracker.closest(args.latitude, args.longitude, 1) else 'WAITING FOR DATA'
                    key = (title, detail, decoration)
                    if key != last_key:
                        display.render_waiting(title, detail)
                        last_key = key
            previous_scene = scene
            if now >= next_status:
                try:
                    write_status(status_path, {'running': True, 'scene': scene, 'feed': feed, 'metadata': worker,
                        'tracked': len(tracker.all_aircraft()), 'visible': len(selected.all_aircraft()),
                        'brightness': display.brightness, 'pin': args.pin, 'api_usage_today_utc': marketing.usage()})
                except OSError as error:
                    log.warning('Unable to write runtime status: %s', type(error).__name__)
                    status_path = ''
                next_status = now + 1
            if args.once and (rendered_flight or args.scene in {'overview', 'list'}):
                break
            if args.replay and feed['finished']:
                if feed['error']:
                    return 1
                break
            # Bounded waits expire stale positions, retry lookups and apply night schedules even on a quiet feed.
            generation = tracker.wait_for_change(generation, 0.1 if loader.has_pending() else 0.5)
        stop.set()
    return 0


def main() -> None:
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument('--config', default='feederboard.json')
    preliminary, _ = config_parser.parse_known_args()
    required = any(arg == '--config' or arg.startswith('--config=') for arg in sys.argv[1:])
    parser = build_parser(load_config(preliminary.config, required=required), preliminary.config)
    try:
        config = AppConfig(**vars(parser.parse_args()))
    except (ValueError, argparse.ArgumentTypeError) as error:
        parser.error(str(error))
    logging.basicConfig(level=config.log_level, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    if config.diagnose:
        print(json.dumps(diagnose(config), indent=2))
        return
    try:
        code = run(config)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        raise SystemExit(f'Unable to run feederboard: {error}') from error
    if code:
        raise SystemExit(code)
