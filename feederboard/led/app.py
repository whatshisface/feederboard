"""Application composition; scene policy and I/O live in dedicated modules."""
from __future__ import annotations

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

from ..core.control import ControlState
from .web import ControlServer
from ..core.config import AppConfig, PANEL_CONFIG_KEYS, parse_config_args
from ..core.identity import friends_logo_path
from ..core.diagnostics import diagnose, write_status
from .display import (PanelDisplay, TerminalDisplay, airline_name_scroll, api_error_size,
                      build_frame, flight_list_color, flight_route_scroll)
from ..core.runtime import FlightTrackingSession, cached_flight_metadata
from .preferences import brightness_at
from .presentation import single_flight_route
from ..core.presentation import flight_summary
from .scenes import FlightRotation, FlightListSnapshot, OverviewZoomRotation, SceneRotation, ranked_list_rows
from ..core.tracker import bearing_deg, distance_nm

log = logging.getLogger(__name__)


def display_snapshot(display) -> dict[str, object]:
    """Return optional display instrumentation without coupling all adapters to it."""
    snapshot = getattr(display, 'debug_snapshot', None)
    return snapshot() if callable(snapshot) else {'backend': type(display).__name__}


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
    status_path = args.status_file
    with FlightTrackingSession(args, control, revision, shutdown) as session:
        try:
            return _render_session(session, control, revision, shutdown, display)
        finally:
            session.close()
            final_status = dict(control.snapshot()['status'], running=False,
                                **session.snapshot())
            control.publish(final_status)
            try:
                write_status(status_path, final_status)
            except OSError:
                pass


def _render_session(session, control, revision, shutdown, display):
    gathering = session.gathering
    args = session.config
    tracker, selected = session.tracker, session.selected
    marketing, loader, health = session.resolver, session.loader, session.health
    display.map_background_brightness = args.map_background_brightness
    display.map_details = args.map_details
    display.position_stale_seconds = args.position_stale_seconds
    display.airline_color_overrides = args.airline_color_overrides
    display.airport_overrides = args.airport_overrides
    rotation = FlightRotation(metadata_for=session.metadata)
    scenes = SceneRotation()
    zooms = OverviewZoomRotation(args.map_zoom_levels)
    active_radius = args.map_radius_miles
    snapshot = None
    priority_ids = ()
    previous_scene = None
    previous_phase = None
    last_key = None
    name_key = None
    name_started = 0.0
    route_key = None
    route_started = 0.0
    next_status = 0
    status_path = args.status_file
    generation = tracker.generation()
    rendered_flight = False
    next_heartbeat = 0.0
    while not shutdown.is_set():
        effective = control.effective()
        if session.needs_restart():
            if not effective['screen']:
                display.brightness = 0
                display.render_waiting()
            return -1  # Close workers before applying new transport/cache settings.
        now = time.monotonic()
        if session.poll():
            last_key = None
        feed = health.snapshot()
        worker = loader.snapshot()
        pinned = selected.pinned()
        scene = scenes.update(now, args.single_duration_seconds, args.map_duration_seconds,
                              args.list_duration_seconds, args.scene)
        phase = (scene, scenes.started_at) if scene != 'off' else ('off', 0)
        if phase != previous_phase:
            snapshot = None
            name_key = None
            route_key = None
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
        display.api_error_width = api_error_size(worker['last_error'])
        decoration = (display.brightness, display.status_color, display.api_error_width)
        rendered = None
        scroll_deadline = None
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
                session.enrich(map_enrichment_candidates(
                    selected, args.latitude, args.longitude, active_radius, args.closest_count))
            aircraft_colors = build_overview_aircraft(selected, marketing, args.airline_color_overrides)
            key = (scene, active_radius, decoration, int(now) if args.map_details else None,
                   tuple((a.hex_id, a.latitude, a.longitude, a.trail, c) for a, c in aircraft_colors))
            if key != last_key:
                display.render_overview(aircraft_colors, args.latitude, args.longitude, active_radius)
                last_key = key
                rendered = f'map ({len(aircraft_colors)} tracked aircraft, radius={active_radius:g}mi)'
        elif scene == 'list':
            highlights = {a.hex_id: kind for a in selected.all_aircraft()
                          if (kind := selected.priority_kind(a))}
            current_priorities = tuple(sorted(highlights.items()))
            if current_priorities != priority_ids:
                snapshot = None
                priority_ids = current_priorities
            limit = args.list_page_count * 5
            if snapshot is None:
                nearby = selected.closest(args.latitude, args.longitude, None)
                flights = tuple(ranked_list_rows(nearby, session.metadata, limit, highlights))
                pages = max(1, (len(flights) + 4) // 5)
                # Fit a pass through every page inside the remaining list phase.
                page_seconds = max(1e-9, scenes.deadline - now) / pages
                snapshot = FlightListSnapshot(flights, now, page_seconds)
            snapshot = snapshot.refresh(selected, args.latitude, args.longitude, limit,
                                        metadata_for=session.metadata, highlights=highlights)
            if gathering and args.list_api_lookups:
                for index in snapshot.prefetch_indices(now):
                    saved = snapshot.flights[index][0]
                    aircraft = selected.aircraft(saved.hex_id)
                    if aircraft:
                        session.enrich([aircraft])
            rows = []
            for aircraft, distance, _ in snapshot.live_page(now, selected, args.latitude, args.longitude, {}):
                rows.append((aircraft, distance, session.metadata(aircraft)))
            key = (scene, snapshot.page_index(now), decoration, current_priorities,
                   tuple((a.hex_id, a.callsign, a.altitude_ft, d, m) for a, d, m in rows))
            if key != last_key:
                display.render_flight_list(rows, highlights=highlights)
                last_key = key
                rendered = f'flight list ({len(rows)} visible rows)'
        else:
            chosen = (pinned, distance_nm(args.latitude, args.longitude, pinned.latitude, pinned.longitude)) if pinned else rotation.choose(
                selected, args.latitude, args.longitude, args.closest_count, args.single_dwell_seconds, now)
            if chosen:
                aircraft, distance = chosen
                if gathering:
                    session.enrich([aircraft])
                if gathering and pinned is None:
                    following = rotation.next_aircraft(selected)
                    if following:
                        session.enrich([following])
                metadata = session.metadata(aircraft)
                session.discover_operator_name(aircraft, metadata)
                bearing = bearing_deg(args.latitude, args.longitude, aircraft.latitude, aircraft.longitude)
                friend_logo = friends_logo_path(args) if selected.priority_kind(aircraft) == 'friend' else None
                frame = build_frame(aircraft, distance, bearing, metadata.marketing_icao,
                                    metadata.origin, metadata.destination, metadata.aircraft_type, metadata.registration,
                                    metadata.marketed_ident, friend_logo=friend_logo,
                                    operator_name=session.operator_name(aircraft, metadata))
                current_name = (aircraft.hex_id, aircraft.callsign, frame.airline_name)
                if name_key != current_name:
                    name_key, name_started = current_name, now
                route = single_flight_route(frame.origin, frame.destination, args.airport_overrides)
                current_route = (aircraft.hex_id, aircraft.callsign, route)
                if route_key != current_route:
                    route_key, route_started = current_route, now
                airline_offset = route_offset = 0
                if effective['screen']:
                    airline_offset, name_step = airline_name_scroll(frame.airline_name, now - name_started)
                    route_offset, route_step = flight_route_scroll(frame, route, now - route_started)
                    next_step = min((step for step in (name_step, route_step) if step is not None), default=None)
                    if next_step is not None:
                        scroll_deadline = now + next_step
                key = (scene, decoration, aircraft.hex_id, aircraft.callsign, aircraft.latitude, aircraft.longitude,
                       aircraft.altitude_ft, aircraft.groundspeed_kts, aircraft.track_deg, aircraft.vertical_rate_fpm,
                       metadata, friend_logo, frame.airline_name, airline_offset, route_offset)
                if key != last_key:
                    display.render(replace(frame, airline_name_offset=airline_offset, route_offset=route_offset))
                    last_key = key
                    rendered = f'flight {aircraft.hex_id} ({aircraft.callsign or "no callsign"})'
                rendered_flight = True
            else:
                name_key = None
                route_key = None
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
                status_flights = []
                for aircraft, distance in selected.closest(args.latitude, args.longitude, args.list_page_count * 5):
                    metadata = cached_flight_metadata(aircraft, marketing)
                    status_flights.append(flight_summary(
                        aircraft, metadata, args.airport_overrides, distance=distance,
                        bearing=bearing_deg(args.latitude, args.longitude, aircraft.latitude, aircraft.longitude),
                        color_overrides=args.airline_color_overrides,
                        operator_name=session.operator_name(aircraft, metadata),
                    ))
                status = {'running': True, 'scene': scene, 'feed': feed, 'metadata': worker,
                    'trail_api_version': 1,
                    'tracked': len(tracker.all_aircraft()), 'visible': len(selected.all_aircraft()),
                    'brightness': display.brightness, 'pin': args.pin, 'api_usage_today_utc': marketing.usage(),
                    'effective': effective, 'applied_revision': revision,
                    'flights': status_flights,
                    'display': display_snapshot(display), 'peer_cache': session.peer_status()}
                control.publish(status, trails={aircraft.hex_id: aircraft.trail
                                                for aircraft in tracker.all_aircraft()})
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
        if scroll_deadline is not None:
            deadlines.append(scroll_deadline)
        if scene == 'list' and snapshot.next_page_at(now) is not None:
            deadlines.append(snapshot.next_page_at(now))
        if deadlines:
            timeout = min(timeout, max(0.001, min(deadlines) - time.monotonic()))
        generation = session.wait_for_change(generation, timeout)
    return 0


def main() -> None:
    config = parse_config_args()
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
