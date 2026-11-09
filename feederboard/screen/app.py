"""Local kiosk server; the main thread exclusively owns the core session."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from functools import lru_cache
import logging
import re
from pathlib import Path
import signal
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..core import AppConfig, FlightTrackingSession, load_config
from ..core.config import build_parser
from ..core.airports import airport_city
from ..core.presentation import flight_summary
from .presentation import map_aircraft_color, aircraft_icon
from .scenes import ScreenRotation
from .tiles import TileCache


@lru_cache(maxsize=1)
def major_airport_runways():
    path = Path(__file__).resolve().parents[1] / 'core/assets/major_airport_runways.json'
    return json.loads(path.read_text(encoding='utf-8'))['airports']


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


def board_snapshot(session, config):
    """Project cached core data into a credential-free display contract."""
    flights = []
    for flight in session.flights():
        aircraft = flight.aircraft
        summary = flight_summary(aircraft, flight.metadata, config.airport_overrides)
        flights.append(dict(
            hex_id=aircraft.hex_id, flight=summary['flight'], airline=summary['airline'],
            origin=summary['origin_name'] or flight.metadata.origin or 'Unknown origin',
            destination=summary['destination_name'] or flight.metadata.destination or 'Unknown destination',
            origin_city=airport_city(flight.metadata.origin),
            destination_city=airport_city(flight.metadata.destination),
            altitude_ft=aircraft.altitude_ft, speed_kts=aircraft.groundspeed_kts,
            distance_nm=round(flight.distance_nm, 1), priority=flight.priority,
            latitude=aircraft.latitude, longitude=aircraft.longitude,
            track_deg=aircraft.track_deg,
            color=map_aircraft_color(aircraft, flight.metadata, config.airline_color_overrides),
            icon=aircraft_icon(flight.metadata.aircraft_type),
            trail=aircraft.trail if config.map_details else (),
            position_age_seconds=max(0, (time.time() - aircraft.position_seen.timestamp())) if aircraft.position_seen else 0,
        ))
    health = session.health.snapshot()
    effective = session.control.effective()
    return dict(updated_at=time.time(), flights=flights, tracked=len(session.tracker.all_aircraft()),
                feed={key: health[key] for key in ('connected', 'message_age_seconds', 'mode', 'finished')},
                screen=effective['screen'], gathering=effective['gathering'],
                page_seconds=config.screen_page_seconds,
                map=dict(latitude=config.latitude, longitude=config.longitude,
                         brightness=config.screen_map_brightness, details=config.map_details,
                         position_stale_seconds=config.position_stale_seconds,
                         attribution=config.screen_map_attribution, runways=major_airport_runways()))


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, tiles=None):
        self._lock = threading.Lock()
        self._payload = b'{}'
        self._html = Path(__file__).with_name('board.html').read_bytes()
        self._map_js = Path(__file__).with_name('map.js').read_bytes()
        self.tiles = tiles
        super().__init__(('127.0.0.1', port), BoardHandler)

    def publish(self, snapshot):
        payload = json.dumps(snapshot, allow_nan=False).encode('utf-8')
        with self._lock:
            self._payload = payload

    def payload(self):
        with self._lock:
            return self._payload


class BoardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        cache_control = 'no-store'
        if self.path == '/':
            payload, kind = self.server._html, 'text/html; charset=utf-8'
        elif self.path == '/api/board':
            payload, kind = self.server.payload(), 'application/json'
        elif self.path == '/map.js':
            payload, kind = self.server._map_js, 'text/javascript; charset=utf-8'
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
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass


def run(config):
    shutdown = threading.Event()
    with ExitStack() as cleanup:
        for name in (signal.SIGTERM, signal.SIGINT):
            previous = signal.signal(name, lambda *_: shutdown.set())
            cleanup.callback(signal.signal, name, previous)
        tiles = TileCache(config.screen_map_cache_file, config.screen_map_tile_url)
        cleanup.callback(tiles.close)
        server = cleanup.enter_context(BoardServer(config.screen_port, tiles))
        worker = threading.Thread(target=server.serve_forever, daemon=True, name='screen-http')
        worker.start()
        cleanup.callback(worker.join, 3)
        cleanup.callback(server.shutdown)
        logging.info('Screen available at http://127.0.0.1:%s', config.screen_port)
        rotation = ScreenRotation()
        while not shutdown.is_set():
            with FlightTrackingSession(config, shutdown=shutdown) as session:
                while not shutdown.is_set() and not session.needs_restart():
                    session.poll()
                    snapshot = board_snapshot(session, config)
                    snapshot['scene'] = rotation.update(time.monotonic(), config.map_duration_seconds,
                                                        config.list_duration_seconds, config.map_zoom_levels,
                                                        config.map_radius_miles, config.scene)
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
