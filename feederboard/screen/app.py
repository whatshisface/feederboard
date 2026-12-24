"""Local kiosk server; the main thread exclusively owns the core session."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from functools import lru_cache
import logging
import queue
import re
from pathlib import Path
import signal
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..core import AppConfig, FlightTrackingSession, bearing_deg, distance_nm, load_config
from ..core.config import build_parser
from ..core.control import ControlState
from ..core.airports import airport_city
from ..core.identity import ASSET_DIRECTORY, friends_logo_path, military_service_for_flight
from ..core.presentation import display_carrier, flight_summary, list_flight_ident
from .location import Gpsd, Position, ReceiverLocationFile
from .presentation import map_aircraft_color, aircraft_icon
from .scenes import ScreenRotation
from .tiles import TileCache
from .settings import SETTING_KEYS, settings_snapshot
from .wifi import Wifi, WifiError


@lru_cache(maxsize=1)
def major_airport_runways():
    path = Path(__file__).resolve().parents[1] / 'core/assets/major_airport_runways.json'
    return json.loads(path.read_text(encoding='utf-8'))['airports']


def airline_logo_path(icao):
    """Resolve only an ICAO-named PNG within the bundled airline-logo folder."""
    if not re.fullmatch(r'[A-Z]{3}', icao or ''):
        return None
    root = ASSET_DIRECTORY.resolve()
    path = (root / f'{icao}.png').resolve()
    return path if path.parent == root and path.is_file() else None


def flight_logo(aircraft, metadata):
    carrier = display_carrier(aircraft, metadata)
    if military_service_for_flight(aircraft.callsign, carrier):
        return None
    return f'/logos/{carrier}.png' if airline_logo_path(carrier) else None


def enrich_scene(session, config, snapshot):
    """Queue cached-first enrichment through core's bounded, budgeted worker."""
    if config.replay or not snapshot['screen'] or not snapshot['gathering']:
        return
    scene = snapshot['scene']
    if scene['mode'] == 'list' and config.list_api_lookups:
        candidates = snapshot['flights']
    elif scene['mode'] == 'map' and config.map_api_lookups:
        # Bound map work to the effective radius and the existing nearest count.
        candidates = [flight for flight in snapshot['flights']
                      if flight['distance_nm'] * 1.15078 <= scene['radius_miles']][:config.closest_count]
    else:
        return
    aircraft = [session.selected.aircraft(flight['hex_id']) for flight in candidates]
    session.enrich([flight for flight in aircraft if flight is not None])


def flight_snapshot(aircraft, metadata, distance, bearing, priority, config, *, include_trail=True, priority_kind=None):
    """Serialize cached identity and telemetry consistently for rows and details."""
    summary = flight_summary(aircraft, metadata, config.airport_overrides)
    airline = summary['airline']
    if airline in ('Unknown', summary['airline_icao']):
        airline = ''
    local_friend_logo = priority_kind == 'friend' and friends_logo_path(config) is not None
    return dict(
        hex_id=aircraft.hex_id, flight=list_flight_ident(aircraft, metadata), airline=airline,
        origin=summary['origin_name'] or summary['origin'] or '',
        destination=summary['destination_name'] or summary['destination'] or '',
        origin_city=airport_city(metadata.origin), destination_city=airport_city(metadata.destination),
        altitude_ft=aircraft.altitude_ft, speed_kts=aircraft.groundspeed_kts,
        distance_nm=round(distance, 1), priority=priority, priority_kind=priority_kind,
        latitude=aircraft.latitude, longitude=aircraft.longitude, track_deg=aircraft.track_deg,
        bearing_deg=bearing, vertical_rate_fpm=aircraft.vertical_rate_fpm,
        aircraft_type=metadata.aircraft_type, registration=metadata.registration,
        logo='/logos/friends.png' if local_friend_logo else flight_logo(aircraft, metadata),
        color=map_aircraft_color(aircraft, metadata, config.airline_color_overrides),
        icon=aircraft_icon(metadata.aircraft_type),
        trail=aircraft.trail if include_trail and config.map_details else (),
        position_age_seconds=max(0, time.time() - aircraft.position_seen.timestamp()) if aircraft.position_seen else 0,
    )


def board_snapshot(session, config, *, gps_position=None):
    """Project cached core data into a credential-free display contract."""
    automatic = config.screen_location_source == 'gps'
    fix = gps_position if automatic else None
    position = fix or Position(config.latitude, config.longitude)
    origin = (position.latitude, position.longitude)
    flights = [flight_snapshot(flight.aircraft, flight.metadata, flight.distance_nm,
                               flight.bearing_deg, flight.priority, config, priority_kind=flight.priority_kind)
               for flight in session.flights(origin=origin)]
    tracked = session.tracker.all_aircraft()
    shown = {flight['hex_id'] for flight in flights}
    now = time.time()
    detail_flights = []
    for aircraft in tracked:
        if (aircraft.hex_id in shown or aircraft.latitude is None or aircraft.longitude is None
                or aircraft.position_seen is None
                or now - aircraft.position_seen.timestamp() > config.position_stale_seconds):
            continue
        # Keep an already selected aircraft alive after it crosses a display
        # filter. These cached-only rows never become list/map/API candidates.
        detail_flights.append(flight_snapshot(
            aircraft, session.metadata(aircraft),
            distance_nm(*origin, aircraft.latitude, aircraft.longitude),
            bearing_deg(*origin, aircraft.latitude, aircraft.longitude),
            False, config, include_trail=False))
    health = session.health.snapshot()
    effective = session.control.effective()
    return dict(updated_at=time.time(), flights=flights, detail_flights=detail_flights, tracked=len(tracked),
                feed={key: health[key] for key in ('connected', 'message_age_seconds', 'mode', 'finished')},
                screen=effective['screen'], gathering=effective['gathering'],
                page_seconds=config.screen_page_seconds,
                location=dict(automatic=automatic, source='gps' if fix else 'manual',
                              latitude=position.latitude, longitude=position.longitude),
                map=dict(latitude=position.latitude, longitude=position.longitude,
                         brightness=config.screen_map_brightness, details=config.map_details,
                         position_stale_seconds=config.position_stale_seconds,
                         attribution=config.screen_map_attribution, runways=major_airport_runways()))


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, tiles=None, control=None):
        self._lock = threading.Lock()
        self._payload = b'{}'
        self.selection_token = secrets.token_urlsafe(32)
        self.settings_instance = secrets.token_hex(16)
        self.control = control
        self.wifi = Wifi()
        self._html = Path(__file__).with_name('board.html').read_bytes().replace(
            b'__FLIGHT_SELECTION_TOKEN__', self.selection_token.encode('ascii'))
        self._selections = queue.Queue(maxsize=32)
        self._selection_pending = set()
        self._visible_hexes = set()
        self._selection_available = False
        self._published_at = 0
        self._interaction_at = None
        self._mode_requests = queue.Queue(maxsize=16)
        self._mode_sequence = 0
        self._map_js = Path(__file__).with_name('map.js').read_bytes()
        self._detail_js = Path(__file__).with_name('detail.js').read_bytes()
        self._detail_css = Path(__file__).with_name('detail.css').read_bytes()
        self._settings_js = Path(__file__).with_name('settings.js').read_bytes()
        self._settings_css = Path(__file__).with_name('settings.css').read_bytes()
        self.tiles = tiles
        super().__init__(('127.0.0.1', port), BoardHandler)

    def publish(self, snapshot):
        payload = json.dumps(snapshot, allow_nan=False).encode('utf-8')
        with self._lock:
            self._payload = payload
            self._visible_hexes = {flight['hex_id'] for flight in snapshot.get('flights', [])}
            self._selection_available = bool(snapshot.get('screen') and snapshot.get('gathering'))
            self._published_at = snapshot.get('updated_at', 0)

    def payload(self):
        with self._lock:
            return self._payload

    def queue_selection(self, hex_id):
        """HTTP threads enqueue only; tracking and SQLite stay on the owner thread."""
        with self._lock:
            if (not self._selection_available or time.time() - self._published_at > 5
                    or hex_id not in self._visible_hexes):
                return 409
            if hex_id in self._selection_pending:
                return 202
            try:
                self._selections.put_nowait(hex_id)
            except queue.Full:
                return 503
            self._selection_pending.add(hex_id)
        return 202

    def drain_selections(self):
        with self._lock:
            pending = []
            while not self._selections.empty():
                hex_id = self._selections.get_nowait()
                self._selection_pending.discard(hex_id)
                pending.append(hex_id)
        return pending

    def note_interaction(self):
        with self._lock:
            # Coalesce input in bounded storage; only the owner adjusts rotation.
            self._interaction_at = time.monotonic()

    def drain_interaction(self):
        with self._lock:
            touched, self._interaction_at = self._interaction_at, None
            return touched

    def queue_mode(self, mode, direction):
        with self._lock:
            if self._mode_requests.full():
                return None
            self._mode_sequence += 1
            self._mode_requests.put_nowait((self._mode_sequence, mode, direction))
            self._interaction_at = time.monotonic()
            return self._mode_sequence

    def drain_modes(self):
        with self._lock:
            requests = []
            while not self._mode_requests.empty():
                requests.append(self._mode_requests.get_nowait())
            return requests


class BoardHandler(BaseHTTPRequestHandler):
    def valid_host(self):
        port = self.server.server_port
        allowed = {f'127.0.0.1:{port}', f'localhost:{port}'}
        if port == 80:
            allowed.update(('127.0.0.1', 'localhost'))
        return self.headers.get('Host') in allowed

    def do_GET(self):
        if not self.valid_host():
            self.send_error(403)
            return
        cache_control = 'no-store'
        if self.path == '/':
            payload, kind = self.server._html, 'text/html; charset=utf-8'
        elif self.path == '/api/board':
            payload, kind = self.server.payload(), 'application/json'
        elif self.path == '/api/settings' and self.server.control is not None:
            payload = json.dumps(settings_snapshot(self.server.control, self.server.settings_instance)).encode('utf-8')
            kind = 'application/json'
        elif self.path == '/map.js':
            payload, kind = self.server._map_js, 'text/javascript; charset=utf-8'
        elif self.path == '/detail.js':
            payload, kind = self.server._detail_js, 'text/javascript; charset=utf-8'
        elif self.path == '/detail.css':
            payload, kind = self.server._detail_css, 'text/css; charset=utf-8'
        elif self.path == '/settings.js':
            payload, kind = self.server._settings_js, 'text/javascript; charset=utf-8'
        elif self.path == '/settings.css':
            payload, kind = self.server._settings_css, 'text/css; charset=utf-8'
        elif self.path == '/logos/friends.png':
            config = self.server.control.settings()[0] if self.server.control is not None else None
            path = friends_logo_path(config)
            try:
                if path is None:
                    raise FileNotFoundError
                payload = path.read_bytes()
            except OSError:
                self.send_error(404)
                return
            kind = 'image/png'
        elif match := re.fullmatch(r'/logos/([A-Z]{3})\.png', self.path):
            path = airline_logo_path(match.group(1))
            try:
                if path is None:
                    raise FileNotFoundError
                payload = path.read_bytes()
            except OSError:
                self.send_error(404)
                return
            kind, cache_control = 'image/png', 'public, max-age=86400'
        elif self.server.tiles and (match := re.fullmatch(r'/tiles/(\d{1,2})/(\d{1,6})/(\d{1,6})\.png', self.path)):
            try:
                z, x, y = (int(value) for value in match.groups())
                if not 0 <= z <= 19 or not 0 <= x < 2**z or not 0 <= y < 2**z:
                    raise ValueError
                payload, max_age = self.server.tiles.get(z, x, y)
                kind = 'image/png'
                cache_control = f'public, max-age={max_age}' if max_age else 'no-store'
            except ValueError:
                self.send_error(404)
                return
            except OSError:
                self.send_error(503)
                return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', cache_control)
        if self.path in {'/api/board', '/api/settings'}:
            self.send_header('X-Feederboard-Token', self.server.selection_token)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        origin = self.headers.get('Origin')
        token = self.headers.get('X-Feederboard-Token', '')
        if (not self.valid_host() or (origin and origin != 'http://' + self.headers.get('Host', ''))
                or not secrets.compare_digest(token.encode('utf-8'), self.server.selection_token.encode('ascii'))):
            self.send_error(403)
            return
        if self.path == '/api/settings' and self.server.control is not None:
            self.save_settings()
            return
        if self.path in {'/api/wifi/scan', '/api/wifi/connect'} and self.server.control is not None:
            self.update_wifi(self.path.rsplit('/', 1)[1])
            return
        if self.path not in {'/api/selection', '/api/interaction', '/api/mode'}:
            self.send_error(404)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 512 or self.headers.get_content_type() != 'application/json':
                raise ValueError
            request = json.loads(self.rfile.read(length))
            if self.path == '/api/mode':
                if (not isinstance(request, dict) or set(request) != {'mode', 'direction'}
                        or request['mode'] not in ('map', 'list')
                        or type(request['direction']) is not int or request['direction'] not in (-1, 1)):
                    raise ValueError
                sequence = self.server.queue_mode(request['mode'], request['direction'])
                payload = json.dumps({'request_id': sequence}).encode('utf-8')
                self.send_response(202 if sequence is not None else 503)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == '/api/interaction':
                if request != {}:
                    raise ValueError
                self.server.note_interaction()
                self.send_response(204)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if (not isinstance(request, dict) or set(request) != {'hex_id'}
                    or not isinstance(request['hex_id'], str)
                    or not re.fullmatch(r'[A-Fa-f0-9]{6}', request['hex_id'])):
                raise ValueError
        except (ValueError, UnicodeError):
            self.send_error(400)
            return
        status = self.server.queue_selection(request['hex_id'].upper())
        payload = json.dumps({'queued': status == 202}).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def update_wifi(self, action):
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 1024 or self.headers.get_content_type() != 'application/json':
                raise ValueError
            request = json.loads(self.rfile.read(length))
            if action == 'scan':
                if request != {}:
                    raise ValueError
            else:
                if (not isinstance(request, dict) or set(request) - {'id', 'password'}
                        or not isinstance(request.get('id'), str)
                        or not re.fullmatch(r'[A-Za-z0-9_-]{22}', request['id'])):
                    raise ValueError
                password = request.get('password', '')
                if (not isinstance(password, str) or len(password.encode('utf-8')) > 64
                        or any(character in password for character in '\x00\r\n')):
                    raise ValueError
        except (ValueError, RecursionError):
            self.send_settings_json(400, {'error': 'Invalid Wi-Fi request.'})
            return
        try:
            self.send_settings_json(200, self.server.wifi.handle(action, request))
        except WifiError as error:
            self.send_settings_json(error.status, {'error': str(error)})

    def save_settings(self):
        status, result = 200, {'ok': True}
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384 or self.headers.get_content_type() != 'application/json':
                raise ValueError('Expected JSON body of at most 16 KiB')
            request = json.loads(self.rfile.read(length))
            if (not isinstance(request, dict) or set(request) != {'config', 'revision', 'instance'}
                    or type(request['revision']) is not int
                    or not isinstance(request['config'], dict) or not request['config']
                    or set(request['config']) - SETTING_KEYS):
                raise ValueError('Expected editable settings and their current revision')
            if request['instance'] != self.server.settings_instance:
                status = 409
                raise ValueError('Configuration changed; reload settings before saving')
            # Shared core performs strict validation, stale-revision rejection and
            # atomic comment-preserving YAML persistence under its settings lock.
            self.server.control.update_config(request['config'], request['revision'])
            result = settings_snapshot(self.server.control, self.server.settings_instance)
            result['ok'] = True
        except (ValueError, TypeError) as error:
            if status != 409:
                status = 409 if 'reload settings' in str(error) else 400
            result = {'error': str(error)}
        except OSError:
            status, result = 500, {'error': 'Unable to save configuration; settings have not changed.'}
        self.send_settings_json(status, result)

    def send_settings_json(self, status, result):
        payload = json.dumps(result).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(payload)

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *_):
        pass


def run(config):
    shutdown = threading.Event()
    control = ControlState(config)
    with ExitStack() as cleanup:
        for name in (signal.SIGTERM, signal.SIGINT):
            previous = signal.signal(name, lambda *_: shutdown.set())
            cleanup.callback(signal.signal, name, previous)
        tiles = TileCache(config.screen_map_cache_file, config.screen_map_tile_url,
                          cache_seconds=config.screen_map_cache_seconds, max_tiles=config.screen_map_cache_max_tiles)
        cleanup.callback(tiles.close)
        server = cleanup.enter_context(BoardServer(config.screen_port, tiles, control))
        worker = threading.Thread(target=server.serve_forever, daemon=True, name='screen-http')
        worker.start()
        cleanup.callback(worker.join, 3)
        cleanup.callback(server.shutdown)
        gpsd = Gpsd()
        gps_worker = threading.Thread(target=gpsd.run, args=(control, shutdown), daemon=True, name='screen-gpsd')
        gps_worker.start()
        cleanup.callback(gps_worker.join, 3)
        cleanup.callback(shutdown.set)
        receiver_location = ReceiverLocationFile(config.screen_receiver_location_file)
        logging.info('Screen available at http://127.0.0.1:%s', config.screen_port)
        rotation = ScreenRotation()
        manual_request_id = 0
        while not shutdown.is_set():
            config, revision = control.settings()
            with FlightTrackingSession(config, control=control, revision=revision, shutdown=shutdown) as session:
                while not shutdown.is_set() and not session.needs_restart():
                    session.poll()
                    touched = server.drain_interaction()
                    if touched is not None:
                        rotation.pause(touched)
                    for sequence, mode, direction in server.drain_modes():
                        rotation.choose(time.monotonic(), mode, direction, config.map_duration_seconds,
                                        config.list_duration_seconds, config.map_zoom_levels,
                                        config.map_radius_miles, config.scene)
                        manual_request_id = sequence
                    for hex_id in server.drain_selections():
                        session.refresh_selected(hex_id)
                    fix = gpsd.current() if config.screen_location_source == 'gps' else None
                    receiver_location.publish(fix or Position(config.latitude, config.longitude))
                    snapshot = board_snapshot(session, config, gps_position=fix)
                    scene_now = time.monotonic()
                    snapshot['scene'] = rotation.update(scene_now, config.map_duration_seconds,
                                                        config.list_duration_seconds, config.map_zoom_levels,
                                                        config.map_radius_miles, config.scene)
                    snapshot['scene']['manual_request_id'] = manual_request_id
                    snapshot['scene']['neighbors'] = rotation.neighbors(
                        scene_now, config.map_duration_seconds, config.list_duration_seconds,
                        config.map_zoom_levels, config.map_radius_miles, config.scene)
                    enrich_scene(session, config, snapshot)
                    server.publish(snapshot)
                    if config.once:
                        print(json.dumps(snapshot))
                        return 0
                    shutdown.wait(0.5)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    preliminary = argparse.ArgumentParser(add_help=False)
    preliminary.add_argument('--config', default='feederboard.yaml')
    known, _ = preliminary.parse_known_args(argv)
    try:
        required = any(arg == '--config' or arg.startswith('--config=') for arg in argv)
        values = load_config(known.config, required=required)
        parser = build_parser(values, known.config)
        parser.description = 'Serve the responsive flight board locally, using configured providers and API budgets.'
        config = AppConfig(**vars(parser.parse_args(argv)))
        logging.basicConfig(level=config.log_level)
        if config.diagnose:
            parser.error('--diagnose reads LED status; use the screen HTTP status or kiosk logs for this frontend')
        return run(config)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        preliminary.error(str(error))
