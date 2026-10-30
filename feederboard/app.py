"""Application composition; scene policy and I/O live in dedicated modules."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import replace
import json
import logging
import math
import signal
import sqlite3
import sys
import threading
import time

from .control import ControlState
from .web import ControlServer
from .config import AppConfig, PANEL_CONFIG_KEYS, build_parser, load_config
from .diagnostics import diagnose, write_status
from .display import PanelDisplay, TerminalDisplay, build_frame, flight_list_color, marketing_icao
from .enrichment import MetadataLoader, REGISTRATION_CALLSIGN
from .marketing import MarketingCarrierResolver
from .preferences import brightness_at
from .presentation import flight_summary
from .receiver import FeedHealth, receive_forever, replay_forever
from .scenes import EmptyFeedReconnect, FlightRotation, FlightListSnapshot, OverviewZoomRotation, SceneRotation
from .selection import FilteredTracker
from .tracker import AircraftTracker, bearing_deg, distance_nm

log = logging.getLogger(__name__)


def display_snapshot(display) -> dict[str, object]:
    """Return optional display instrumentation without coupling all adapters to it."""
    snapshot = getattr(display, 'debug_snapshot', None)
    return snapshot() if callable(snapshot) else {'backend': type(display).__name__}


def cache_aircraft_metadata(aircraft, metadata, marketing):
    callsign = (aircraft.callsign or '').strip().upper().replace(' ', '')
    registration = callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None
    return marketing.with_aircraft_cache(aircraft.hex_id, metadata, registration)


def cached_flight_metadata(aircraft, marketing):
    operating = (aircraft.callsign or '').strip().upper()[:3]
    return marketing.cached_or_fallback(aircraft.callsign, marketing_icao(operating), aircraft.hex_id)


def submit_aircraft(loader, aircraft):
    """Use the same bounded enrichment queue for every scene."""
    for flight in aircraft:
        fallback = marketing_icao((flight.callsign or '').strip().upper()[:3])
        loader.submit(flight.callsign, fallback, flight.hex_id)


def map_enrichment_candidates(selected, latitude, longitude, radius, count):
    lon_scale = 60 * 1.15078 * math.cos(math.radians(latitude))
    return [aircraft for aircraft, _ in selected.closest(latitude, longitude, None)
            if abs((aircraft.latitude - latitude) * 60 * 1.15078) <= radius / 2
            and abs(((aircraft.longitude - longitude + 180) % 360 - 180) * lon_scale) <= radius][:count]


def build_overview_aircraft(tracker, marketing, color_overrides=None):
    overview = []
    for aircraft in tracker.all_aircraft():
        metadata = cached_flight_metadata(aircraft, marketing)
        overview.append((aircraft, flight_list_color(aircraft, metadata, color_overrides)))
    return overview


def build_nearby_flights(tracker, marketing, latitude, longitude, count=None):
    flights = []
    for aircraft, distance in tracker.closest(latitude, longitude, count):
        metadata = cached_flight_metadata(aircraft, marketing)
        flights.append((aircraft, distance, metadata))
    return flights


def run(args: AppConfig) -> int:
    log.info(
        'Starting feederboard (display=%s, scene=%s, receiver=%s:%s, status_file=%s)',
        args.display, args.scene, args.host, args.port, args.status_file or 'disabled',
    )
    control = ControlState(args)
    shutdown = threading.Event()
    server = display = None
    web_settings = display_kind = None
    display_settings = None
    bound_web_config = None
    with ExitStack() as cleanup:
        if threading.current_thread() is threading.main_thread():
            for name in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(name, lambda *_: shutdown.set())
                cleanup.callback(signal.signal, name, previous)
        try:
            while not shutdown.is_set():
                args, revision = control.settings()
                try:
                    logging.getLogger().setLevel(args.log_level)
                    desired_web = (args.web_enabled, args.web_host, args.web_port, args.web_token)
                    if desired_web != web_settings:
                        if server:
                            server.close()
                            server = None
                        try:
                            if args.web_enabled:
                                server = ControlServer(control)
                        except OSError:
                            # Keep a reachable panel on its previous address so a
                            # bad bind address/occupied port can be corrected.
                            if bound_web_config:
                                server = ControlServer(control, bound_web_config)
                            raise
                        bound_web_config = args if args.web_enabled else None
                        web_settings = desired_web
                        log.info(
                            'Web controls %s',
                            f'enabled on {args.web_host}:{args.web_port}' if server else 'disabled',
                        )
                    desired_display = (args.display, *(getattr(args, key) for key in PANEL_CONFIG_KEYS)) if args.display == 'panel' else ('terminal',)
                    if desired_display != display_settings:
                        if display:
                            log.debug('Closing %s display before switching modes', display_kind)
                            display.close()
                            display = None
                        display_settings = None
                        log.debug('Initializing %s display backend', args.display)
                        display = PanelDisplay(args) if args.display == 'panel' else TerminalDisplay()
                        display_kind = args.display
                        display_settings = desired_display
                        if args.display == 'terminal' and not sys.stdout.isatty():
                            log.info(
                                'Terminal display selected but stdout is not a TTY; frames are ANSI output in the log, not a visible screen. '
                                'Run interactively or use --display panel for the LED matrix.'
                            )
                        log.info('Display ready: %s', display_snapshot(display))
                    result = _run_session(args, control, revision, shutdown, display)
                    if result != -1:
                        return result
                except (OSError, RuntimeError, sqlite3.Error) as error:
                    if server is None:
                        raise
                    message = f'Unable to apply runtime settings ({type(error).__name__}); correct settings and save again'
                    log.error(message)
                    control.publish(dict(control.snapshot()['status'], running=False, error=message))
                    while not shutdown.is_set() and control.settings()[1] == revision:
                        shutdown.wait(0.5)
        finally:
            if server:
                server.close()
            if display:
                display.close()
    return 0


def _run_session(args, control, revision, shutdown, display):
    if args.replay:
        args = replace(args, flightradar_enabled=False, flightaware_enabled=False,
                       list_api_lookups=False, map_api_lookups=False)
    stop, reconnect = threading.Event(), threading.Event()
    gathering = control.effective()['gathering']
    screen_enabled = control.effective()['screen']
    log.info(
        'Starting session revision=%s (screen=%s, gathering=%s, mode=%s)',
        revision, screen_enabled, gathering, 'replay' if args.replay else 'live',
    )
    if not screen_enabled:
        if args.screen_enabled and args.schedule_enabled:
            log.warning(
                'Display is intentionally blank: the screen schedule %s-%s is currently inactive. '
                'Use --no-schedule-enabled to test outside that window.',
                args.schedule_start, args.schedule_end,
            )
        else:
            log.warning('Display is intentionally blank: screen output is disabled by the current controls.')
    if not gathering and args.gathering_enabled and args.schedule_enabled:
        log.warning('Receiver is paused because the active schedule is outside %s-%s.', args.schedule_start, args.schedule_end)
    previous_scene = None
    status_path = args.status_file
    tracker = AircraftTracker(args.stale_seconds, args.position_stale_seconds,
                              args.trail_points, args.trail_duration_seconds)
    tracker.observer = control.observe
    health = FeedHealth(mode='replay' if args.replay else 'live')
    resolver_options = dict(
        flightradar_api_key=args.flightradar_api_key, flightaware_api_key=args.flightaware_api_key,
        cache_database_path=args.cache_database_file,
        flightradar_enabled=args.flightradar_enabled, flightaware_enabled=args.flightaware_enabled,
        flight_cache_seconds=args.flight_cache_seconds, cache_seconds=args.metadata_retry_seconds,
        api_hourly_limit=args.api_hourly_limit, api_daily_limit=args.api_daily_limit,
        flightaware_daily_limit_usd=args.flightaware_daily_limit_usd,
        flightaware_monthly_limit_usd=args.flightaware_monthly_limit_usd,
        flightaware_usage_check_seconds=args.flightaware_usage_check_seconds,
        flightaware_request_cost_usd=args.flightaware_request_cost_usd,
        airport_overrides=args.airport_overrides,
        check_credit_usage=True, credit_check_session=control.credit_check_session,
        request_allowed=lambda: not stop.is_set() and not shutdown.is_set()
            and control.settings()[1] == revision and control.effective()["gathering"],
    )
    with ExitStack() as cleanup:
        marketing = MarketingCarrierResolver(**resolver_options)
        cleanup.callback(marketing.close)
        selected = FilteredTracker(tracker, args, lambda aircraft: cached_flight_metadata(aircraft, marketing))
        display.map_background_brightness = args.map_background_brightness
        display.map_details = args.map_details
        display.position_stale_seconds = args.position_stale_seconds
        display.airline_color_overrides = args.airline_color_overrides
        display.airport_overrides = args.airport_overrides
        loader = MetadataLoader(
            lambda: MarketingCarrierResolver(**resolver_options, legacy_metadata_path=None, legacy_airport_path=None),
            retry_seconds=args.metadata_retry_seconds, refresh_seconds=min(60, args.flight_cache_seconds),
            maintenance=True,
        )
        def finish_metadata():
            loader.close()
            try:
                final_status = dict(control.snapshot()['status'], running=False, scene=previous_scene,
                    feed=health.snapshot(), metadata=loader.snapshot(), api_usage_today_utc=marketing.usage())
                control.publish(final_status)
                write_status(status_path, final_status)
            except OSError:
                pass
        cleanup.callback(finish_metadata)
        if args.replay:
            receiver = threading.Thread(target=replay_forever, args=(tracker, args.replay, stop, health),
                kwargs=dict(interval=args.replay_interval, speed=args.replay_speed, loop=args.replay_loop), daemon=True, name='replay')
        else:
            receiver = threading.Thread(target=receive_forever,
                args=(tracker, args.host, args.port, stop, reconnect, health), daemon=True, name='receiver')
        if gathering:
            log.debug('Starting %s worker', 'replay' if args.replay else f'receiver for {args.host}:{args.port}')
            receiver.start()
            cleanup.callback(lambda: receiver.join(timeout=6))
        def stop_workers():
            stop.set()
            loader.stop()
        cleanup.callback(stop_workers)
        rotation = FlightRotation()
        feed_reconnect = EmptyFeedReconnect()
        scenes = SceneRotation()
        zooms = OverviewZoomRotation(args.map_zoom_levels)
        active_radius = args.map_radius_miles
        snapshot = None
        priority_ids = ()
        previous_scene = None
        previous_phase = None
        last_key = None
        next_status = 0
        status_path = args.status_file
        generation = tracker.generation()
        rendered_flight = False
        next_heartbeat = 0.0
        while not shutdown.is_set():
            effective = control.effective()
            if control.settings()[1] != revision or effective['gathering'] != gathering:
                if not effective['screen']:
                    display.brightness = 0
                    display.render_waiting()
                return -1  # Close workers before applying new transport/cache settings.
            now = time.monotonic()
            if loader.drain():
                last_key = None
            feed = health.snapshot()
            worker = loader.snapshot()
            # Filters must not make a healthy feed appear empty to reconnect policy.
            if gathering and not args.replay and feed_reconnect.update(bool(tracker.closest(args.latitude, args.longitude, 1)), now):
                reconnect.set()
            pinned = selected.pinned()
            scene = scenes.update(now, args.single_duration_seconds, args.map_duration_seconds,
                                  args.list_duration_seconds, args.scene)
            phase = (scene, scenes.started_at) if scene != 'off' else ('off', 0)
            if phase != previous_phase:
                snapshot = None
                if scene == 'single':
                    rotation.current = None
                    rotation.deadline = 0
                    if any(selected.priority(aircraft) for aircraft in selected.all_aircraft()):
                        # Each single-flight phase starts at the front of the
                        # priority-first ranking, not a previous phase's cursor.
                        rotation.index = 0
                if scene == 'map' and (args.scene != 'map' or previous_phase is None):
                    _, active_radius = zooms.next(args.map_radius_miles)
                previous_phase = phase
            display.brightness = brightness_at(args) if effective['screen'] and scene != 'off' else 0
            age = feed['message_age_seconds']
            display.status_color = (None if age is not None and age < args.stale_seconds else (255, 170, 0)) if feed['connected'] else (220, 25, 20)
            display.api_problem = bool(worker['last_error'])
            decoration = (display.brightness, display.status_color, display.api_problem)
            rendered = None
            if scene == 'off':
                key = (scene, decoration)
                if key != last_key:
                    display.render_waiting()
                    last_key = key
                    rendered = 'blank scene'
            elif scene == 'map':
                if gathering and args.map_api_lookups:
                    # Only enrich aircraft actually inside this map viewport;
                    # bound the number to the single-scene flight count.
                    submit_aircraft(loader, map_enrichment_candidates(
                        selected, args.latitude, args.longitude, active_radius, args.closest_count))
                aircraft_colors = build_overview_aircraft(selected, marketing, args.airline_color_overrides)
                key = (scene, active_radius, decoration, int(now) if args.map_details else None,
                       tuple((a.hex_id, a.latitude, a.longitude, a.trail, c) for a, c in aircraft_colors))
                if key != last_key:
                    display.render_overview(aircraft_colors, args.latitude, args.longitude, active_radius)
                    last_key = key
                    rendered = f'map ({len(aircraft_colors)} tracked aircraft, radius={active_radius:g}mi)'
            elif scene == 'list':
                current_priorities = tuple(sorted(a.hex_id for a in selected.all_aircraft() if selected.priority(a)))
                if current_priorities != priority_ids:
                    snapshot = None
                    priority_ids = current_priorities
                if snapshot is None:
                    flights = tuple(build_nearby_flights(selected, marketing, args.latitude, args.longitude,
                                                       count=args.list_page_count * 5))[:args.list_page_count * 5]
                    pages = max(1, (len(flights) + 4) // 5)
                    # Fit a pass through every page inside the remaining list phase.
                    page_seconds = max(1e-9, scenes.deadline - now) / pages
                    snapshot = FlightListSnapshot(flights, now, page_seconds)
                snapshot = snapshot.refresh(selected, args.latitude, args.longitude, args.list_page_count * 5)
                if gathering and args.list_api_lookups:
                    for index in snapshot.prefetch_indices(now):
                        saved = snapshot.flights[index][0]
                        aircraft = selected.aircraft(saved.hex_id)
                        if aircraft:
                            submit_aircraft(loader, [aircraft])
                rows = []
                for aircraft, distance, _ in snapshot.live_page(now, selected, args.latitude, args.longitude, {}):
                    metadata = cached_flight_metadata(aircraft, marketing)
                    rows.append((aircraft, distance, cache_aircraft_metadata(aircraft, metadata, marketing)))
                key = (scene, snapshot.page_index(now), decoration,
                       tuple((a.hex_id, a.callsign, a.altitude_ft, d, m) for a, d, m in rows))
                if key != last_key:
                    display.render_flight_list(rows)
                    last_key = key
                    rendered = f'flight list ({len(rows)} visible rows)'
            else:
                chosen = (pinned, distance_nm(args.latitude, args.longitude, pinned.latitude, pinned.longitude)) if pinned else rotation.choose(
                    selected, args.latitude, args.longitude, args.closest_count, args.single_dwell_seconds, now)
                if chosen:
                    aircraft, distance = chosen
                    if gathering:
                        submit_aircraft(loader, [aircraft])
                    if gathering and pinned is None:
                        following = rotation.next_aircraft(selected, args.latitude, args.longitude, args.closest_count)
                        if following:
                            submit_aircraft(loader, [following])
                    metadata = cache_aircraft_metadata(aircraft,
                        cached_flight_metadata(aircraft, marketing), marketing)
                    bearing = bearing_deg(args.latitude, args.longitude, aircraft.latitude, aircraft.longitude)
                    frame = build_frame(aircraft, distance, bearing, metadata.marketing_icao,
                                        metadata.origin, metadata.destination, metadata.aircraft_type, metadata.registration,
                                        metadata.marketed_ident)
                    key = (scene, decoration, aircraft.hex_id, aircraft.callsign, aircraft.latitude, aircraft.longitude,
                           aircraft.altitude_ft, aircraft.groundspeed_kts, aircraft.track_deg, aircraft.vertical_rate_fpm, metadata)
                    if key != last_key:
                        display.render(frame)
                        last_key = key
                        rendered = f'flight {aircraft.hex_id} ({aircraft.callsign or "no callsign"})'
                    rendered_flight = True
                else:
                    title = 'GATHERING OFF' if not gathering else 'REPLAY COMPLETE' if feed['finished'] else 'NO AIRCRAFT' if feed['connected'] else 'FEED OFFLINE'
                    detail = 'FILTERED OUT' if tracker.closest(args.latitude, args.longitude, 1) else 'WAITING FOR DATA'
                    key = (title, detail, decoration)
                    if key != last_key:
                        display.render_waiting(title, detail)
                        last_key = key
                        rendered = f'waiting ({title}: {detail})'
            if rendered:
                log.debug('Rendered %s: %s', rendered, display_snapshot(display))
            previous_scene = scene
            if now >= next_status:
                try:
                    status = {'running': True, 'scene': scene, 'feed': feed, 'metadata': worker,
                        'tracked': len(tracker.all_aircraft()), 'visible': len(selected.all_aircraft()),
                        'brightness': display.brightness, 'pin': args.pin, 'api_usage_today_utc': marketing.usage(),
                        'effective': effective, 'applied_revision': revision,
                        'flights': [flight_summary(aircraft, cached_flight_metadata(aircraft, marketing), args.airport_overrides)
                                    for aircraft, _ in selected.closest(args.latitude, args.longitude, args.list_page_count * 5)],
                        'display': display_snapshot(display)}
                    control.publish(status)
                    write_status(status_path, dict(status, stats=control.snapshot()['stats']))
                except OSError as error:
                    log.warning('Unable to write runtime status: %s', type(error).__name__)
                    status_path = ''
                next_status = now + 1
            if now >= next_heartbeat:
                log.debug(
                    'Runtime heartbeat: scene=%s screen=%s gathering=%s tracked=%s visible=%s feed=%s messages=%s age=%s display=%s',
                    scene, effective['screen'], effective['gathering'], len(tracker.all_aircraft()),
                    len(selected.all_aircraft()), 'connected' if feed['connected'] else 'disconnected',
                    feed['messages'], feed['message_age_seconds'], display_snapshot(display),
                )
                next_heartbeat = now + 30
            if args.once and (rendered_flight or scene in {'map', 'list', 'off'}):
                break
            if args.replay and feed['finished'] and not args.web_enabled:
                if feed['error']:
                    return 1
                break
            # Bounded waits expire stale positions, retry lookups and apply night schedules even on a quiet feed.
            timeout = 0.1 if loader.has_pending() else 0.5
            deadlines = []
            if scene != 'off':
                deadlines.append(scenes.deadline)
            if scene == 'single' and rotation.deadline > now:
                deadlines.append(rotation.deadline)
            if scene == 'list' and snapshot.next_page_at(now) is not None:
                deadlines.append(snapshot.next_page_at(now))
            if deadlines:
                timeout = min(timeout, max(0.001, min(deadlines) - time.monotonic()))
            generation = tracker.wait_for_change(generation, timeout)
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
    log.debug(
        'Configuration loaded from %s (display=%s, scene=%s, screen_enabled=%s, gathering_enabled=%s, schedule_enabled=%s)',
        config.config, config.display, config.scene, config.screen_enabled,
        config.gathering_enabled, config.schedule_enabled,
    )
    if config.diagnose:
        print(json.dumps(diagnose(config), indent=2))
        return
    try:
        code = run(config)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        if logging.getLogger().isEnabledFor(logging.DEBUG):
            log.exception('Feederboard stopped during startup or runtime')
        raise SystemExit(f'Unable to run feederboard: {error}') from error
    if code:
        raise SystemExit(code)
