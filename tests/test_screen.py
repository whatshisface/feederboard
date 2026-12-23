"""Shared-core projection and local screen server integration checks."""
import json
import io
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen
from unittest.mock import Mock, patch

from feederboard.core import Aircraft, AppConfig, FlightMetadata, TrackedFlight, utcnow
from feederboard.core.airports import airport_city
from feederboard.core.tracker import AircraftTracker
from feederboard.core.control import ControlState
from feederboard.screen.app import BoardServer, airline_logo_path, board_snapshot, enrich_scene, flight_snapshot, run


class ScreenTests(unittest.TestCase):
    def test_board_payload_shows_unknown_for_a_coordinate_endpoint(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='DAL456')
        metadata = FlightMetadata('DAL', 'L 40.00000 -120.00000', 'KPHL')
        row = flight_snapshot(aircraft, metadata, 1, 90, False, AppConfig())
        self.assertEqual(row['origin'], 'Unknown origin')
        self.assertEqual(row['destination_city'], 'Philadelphia')

    def test_enrichment_uses_scene_switches_and_live_eligible_aircraft(self):
        session = Mock()
        live = object()
        session.selected.aircraft.side_effect = lambda ident: live if ident == 'near' else None
        snapshot = dict(screen=True, gathering=True, scene=dict(mode='list'),
                        flights=[dict(hex_id='near', distance_nm=2), dict(hex_id='gone', distance_nm=3)])
        config = AppConfig(list_api_lookups=True)
        enrich_scene(session, config, snapshot)
        session.enrich.assert_called_once_with([live])
        session.enrich.reset_mock()
        for override in (dict(list_api_lookups=False), dict(replay='demo.sbs')):
            enrich_scene(session, replace(config, **override), snapshot)
        for key in ('screen', 'gathering'):
            enrich_scene(session, config, dict(snapshot, **{key: False}))
        enrich_scene(session, config, dict(snapshot, scene=dict(mode='off')))
        session.enrich.assert_not_called()

    def test_map_enrichment_respects_radius_count_and_switch(self):
        session = Mock()
        session.selected.aircraft.side_effect = lambda ident: ident
        snapshot = dict(screen=True, gathering=True, scene=dict(mode='map', radius_miles=10),
                        flights=[dict(hex_id='outside', distance_nm=20),
                                 dict(hex_id='priority', distance_nm=5),
                                 dict(hex_id='near', distance_nm=2)])
        config = AppConfig(map_api_lookups=True, closest_count=1)
        enrich_scene(session, config, snapshot)
        session.enrich.assert_called_once_with(['priority'])
        session.enrich.reset_mock()
        enrich_scene(session, replace(config, map_api_lookups=False), snapshot)
        session.enrich.assert_not_called()

    def test_run_preserves_provider_enable_flags_and_quota_configuration(self):
        for enabled in (True, False):
            config = AppConfig(once=True, flightradar_enabled=enabled, flightaware_enabled=True,
                               api_hourly_limit=400, api_daily_limit=3000,
                               flightaware_daily_limit_usd=2, flightaware_monthly_limit_usd=10)
            snapshot = dict(screen=True, gathering=True, flights=[])
            with self.subTest(fr24=enabled), patch('feederboard.screen.app.FlightTrackingSession') as tracking, \
                    patch('feederboard.screen.app.BoardServer') as server, patch('feederboard.screen.app.TileCache') as tiles, \
                    patch('feederboard.screen.app.board_snapshot', return_value=snapshot), redirect_stdout(io.StringIO()):
                tracking.return_value.__enter__.return_value.needs_restart.return_value = False
                server.return_value.__enter__.return_value.drain_interaction.return_value = None
                self.assertEqual(run(config), 0)
                self.assertEqual(tracking.call_args.args[0], config)
                tiles.assert_called_once_with(config.screen_map_cache_file, config.screen_map_tile_url,
                                              cache_seconds=31536000, max_tiles=16384)

    def test_cached_projection_preserves_priority_order_identity_and_missing_values(self):
        session = Mock()
        priority = TrackedFlight(Aircraft('abc123', utcnow(), callsign='RPA1234', altitude_ft=0,
                                         groundspeed_kts=0, vertical_rate_fpm=-500),
                                 FlightMetadata('DAL', 'KDCA', 'LHR', aircraft_type='E75L',
                                                registration='N123XY', marketed_ident='DAL4567'),
                                 20, 90, True)
        unknown = TrackedFlight(Aircraft('def456', utcnow(), callsign='N123AB'),
                                FlightMetadata(''), 1, 0, False)
        session.flights.return_value = [priority, unknown]
        session.health.snapshot.return_value = dict(connected=True, message_age_seconds=1,
                                                    mode='live', finished=False)
        session.control.effective.return_value = dict(screen=True, gathering=True)
        session.tracker.all_aircraft.return_value = [priority.aircraft, unknown.aircraft]
        with patch('feederboard.screen.app.airline_logo_path',
                   side_effect=lambda icao: Path('DAL.png') if icao == 'DAL' else None):
            snapshot = board_snapshot(session, AppConfig())
        first, second = snapshot['flights']
        self.assertEqual(first['flight'], 'DL4567')
        self.assertEqual(first['origin_city'], 'Washington')
        self.assertEqual(first['destination_city'], 'London')
        self.assertIn('Heathrow', first['destination'])
        self.assertEqual((first['altitude_ft'], first['speed_kts']), (0, 0))
        self.assertEqual((first['aircraft_type'], first['registration']), ('E75L', 'N123XY'))
        self.assertEqual((first['bearing_deg'], first['vertical_rate_fpm']), (90, -500))
        self.assertEqual(first['logo'], '/logos/DAL.png')
        self.assertTrue(first['priority'])
        self.assertEqual(first['icon'], 'plane')
        self.assertEqual(len(first['color']), 3)
        self.assertEqual(snapshot['map']['latitude'], AppConfig().latitude)
        self.assertIsNone(second['altitude_ft'])
        self.assertIsNone(second['logo'])
        self.assertEqual(second['origin'], 'Unknown origin')
        session.enrich.assert_not_called()
        self.assertNotIn('api_key', json.dumps(snapshot))

    def test_detail_rows_keep_fresh_filtered_aircraft_without_enrichment(self):
        now = utcnow()
        config = AppConfig(max_distance_nm=1)
        tracker = AircraftTracker(config.stale_seconds, config.position_stale_seconds)
        visible = Aircraft('visible', now, callsign='AAL1', latitude=config.latitude, longitude=config.longitude)
        outside = Aircraft('outside', now, callsign='UAL2', latitude=config.latitude + 1,
                           longitude=config.longitude, trail=((38, -77), (39, -77)))
        stale = Aircraft('stale', now - timedelta(seconds=61), callsign='DAL3',
                         latitude=config.latitude + 2, longitude=config.longitude)
        no_position = Aircraft('no-position', now, callsign='SWA4')
        for aircraft in (visible, outside, stale, no_position):
            tracker.update(aircraft)
        session = Mock()
        session.tracker = tracker
        session.flights.return_value = [TrackedFlight(tracker.aircraft('visible'), FlightMetadata('AAL'), 0, 0, True)]
        session.metadata.return_value = FlightMetadata('UAL', aircraft_type='B738', registration='N123UA')
        session.health.snapshot.return_value = dict(connected=True, message_age_seconds=1, mode='live', finished=False)
        session.control.effective.return_value = dict(screen=True, gathering=True)
        snapshot = board_snapshot(session, config)
        self.assertEqual([row['hex_id'] for row in snapshot['flights']], ['visible'])
        self.assertEqual([row['hex_id'] for row in snapshot['detail_flights']], ['outside'])
        detail = snapshot['detail_flights'][0]
        self.assertGreater(detail['distance_nm'], config.max_distance_nm)
        self.assertEqual(detail['bearing_deg'], 0)
        self.assertEqual(detail['registration'], 'N123UA')
        self.assertFalse(detail['priority'])
        self.assertEqual(detail['trail'], ())
        session.metadata.assert_called_once_with(tracker.aircraft('outside'))
        session.enrich.assert_not_called()

    def test_logo_paths_and_military_identity_are_safe(self):
        from feederboard.screen.app import flight_logo
        with TemporaryDirectory() as directory, patch('feederboard.screen.app.ASSET_DIRECTORY', Path(directory)):
            root = Path(directory).resolve()
            (root / 'DAL.png').write_bytes(b'\x89PNG\r\n\x1a\n')
            self.assertEqual(airline_logo_path('DAL'), root / 'DAL.png')
            for value in ('ZZZ', 'dal', '../DAL', 'DAL/../../README', None):
                self.assertIsNone(airline_logo_path(value))
            (root / 'AAL.png').symlink_to(Path(__file__).resolve())
            self.assertIsNone(airline_logo_path('AAL'))
            with patch('feederboard.screen.app.airline_logo_path', return_value=root / 'DAL.png'):
                self.assertIsNone(flight_logo(Aircraft('abc123', utcnow(), callsign='RCH123'), FlightMetadata('RCH')))

    def test_logo_http_only_serves_bundled_icao_assets(self):
        with TemporaryDirectory() as directory, patch('feederboard.screen.app.ASSET_DIRECTORY', Path(directory)):
            png = b'\x89PNG\r\n\x1a\n'
            (Path(directory) / 'DAL.png').write_bytes(png)
            with BoardServer(0) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}'
                    with urlopen(base + '/logos/DAL.png') as response:
                        self.assertEqual(response.read(), png)
                        self.assertEqual(response.headers['Content-Type'], 'image/png')
                    for path in ('/logos/ZZZ.png', '/logos/friends.png', '/logos/../README.md', '/logos/%2e%2e/README.md',
                                 '/logos/DAL.png?file=feederboard.yaml'):
                        with self.subTest(path=path), self.assertRaises(HTTPError) as error:
                            urlopen(base + path)
                        self.assertEqual(error.exception.code, 404)
                finally:
                    server.shutdown()
                    thread.join()

    def test_friends_snapshot_and_endpoint_use_only_the_configured_local_art(self):
        from PIL import Image

        aircraft = Aircraft('ABC123', utcnow(), callsign='DAL456')
        metadata = FlightMetadata('DAL')
        with TemporaryDirectory() as directory, patch('feederboard.screen.app.airline_logo_path', return_value=Path('DAL.png')):
            config = AppConfig(config=str(Path(directory) / 'board.yaml'), friends_logo='custom.png')
            def logo_url():
                return flight_snapshot(aircraft, metadata, 1, 90, True, config, priority_kind='friend')['logo']

            self.assertEqual(logo_url(), '/logos/DAL.png')
            logo = Path(directory) / config.friends_logo
            Image.new('RGBA', (2, 2), (0, 128, 255, 255)).save(logo)
            self.assertEqual(logo_url(), '/logos/friends.png')
            with BoardServer(0, control=ControlState(config)) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    with urlopen(f'http://127.0.0.1:{server.server_port}' + logo_url()) as response:
                        self.assertEqual(response.read(), logo.read_bytes())
                finally:
                    server.shutdown()
                    thread.join()

    def test_city_lookup_accepts_icao_iata_and_unknown(self):
        self.assertEqual(airport_city('EGLL'), airport_city('lhr'))
        self.assertIsNone(airport_city('ZZZZ'))
        self.assertIsNone(airport_city(None))

    def test_screen_configuration_validation(self):
        for values in [dict(screen_port=0), dict(screen_port=65536), dict(screen_port=True),
                       dict(screen_page_seconds=0), dict(screen_page_seconds=float('nan')),
                       dict(screen_map_brightness=101), dict(screen_map_cache_file=''),
                       dict(screen_map_cache_seconds=-1), dict(screen_map_cache_seconds=float('inf')),
                       dict(screen_map_cache_max_tiles=0), dict(screen_map_cache_max_tiles=True),
                       dict(screen_map_cache_max_tiles=1.5),
                       dict(screen_map_tile_url='http://example.com/{z}/{x}/{y}.png'),
                       dict(screen_map_tile_url='https://example.com/{z}/{x}.png'),
                       dict(screen_map_tile_url='https://example.com/{z}/{x}/{y.__class__}.png')]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                AppConfig(**values)

    def test_http_serves_only_board_and_snapshot(self):
        with BoardServer(0) as server:
            server.publish(dict(flights=[], screen=True))
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                with urlopen(base + '/api/board') as response:
                    self.assertEqual(json.load(response), dict(flights=[], screen=True))
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                with urlopen(base + '/') as response:
                    self.assertIn(b'Nearby flights', response.read())
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + '/feederboard.yaml')
                self.assertEqual(error.exception.code, 404)
            finally:
                server.shutdown()
                thread.join()

    def test_map_resources_and_invalid_tiles_do_not_fetch(self):
        tiles = Mock()
        tiles.get.return_value = (b'\x89PNG\r\n\x1a\n', 60)
        with BoardServer(0, tiles) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                with urlopen(base + '/map.js') as response:
                    self.assertIn(b'Web Mercator', response.read())
                for path, kind in (('/detail.js', 'text/javascript'), ('/detail.css', 'text/css')):
                    with urlopen(base + path) as response:
                        self.assertTrue(response.read())
                        self.assertTrue(response.headers['Content-Type'].startswith(kind))
                        self.assertIn("style-src 'self'", response.headers['Content-Security-Policy'])
                with urlopen(base + '/tiles/1/0/1.png') as response:
                    self.assertEqual(response.headers['Cache-Control'], 'public, max-age=60')
                tiles.get.assert_called_once_with(1, 0, 1)
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + '/tiles/1/2/1.png')
                self.assertEqual(error.exception.code, 404)
                tiles.get.assert_called_once()
                tiles.get.side_effect = OSError('offline')
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + '/tiles/2/0/1.png')
                self.assertEqual(error.exception.code, 503)
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    unittest.main()
