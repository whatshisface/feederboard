"""The shared package can run without any rendering frontend."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from feederboard.core import (AppConfig, Aircraft, ControlState,
                              FlightTrackingSession, load_config, utcnow)
from feederboard.core.cache import CacheDatabase
from feederboard.core.presentation import passenger_ident
from test_reliability import message


class CoreRuntimeTests(unittest.TestCase):
    def config(self, folder, **values):
        return AppConfig(cache_database_file=str(Path(folder) / 'cache.db'),
                         status_file='', gathering_enabled=False,
                         flightradar_enabled=False, flightaware_enabled=False,
                         latitude=0, longitude=0, **values)

    def test_core_import_has_no_frontend_dependency(self):
        result = subprocess.run([sys.executable, '-c', '''
import sys
from feederboard.core import FlightTrackingSession, AppConfig
from feederboard.core.identity import operator_logo
assert operator_logo('AAL')
assert not any(name.startswith('feederboard.led') for name in sys.modules)
assert 'rgbmatrix' not in sys.modules
'''], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cached_flights_share_identity_geometry_filters_and_priorities(self):
        with TemporaryDirectory() as folder:
            config = self.config(folder, priority_flights=('DL123',), pin='DL123',
                                 min_altitude_ft=1000)
            with patch('feederboard.core.providers.urlopen') as network, \
                 patch('feederboard.core.flightaware_usage.urlopen') as usage, \
                 FlightTrackingSession(config) as session:
                for ident, callsign, lat, altitude in [('ABC001', 'DAL123', 1, 2000),
                                                       ('ABC002', 'UAL456', .5, 3000),
                                                       ('ABC003', 'AAL789', .1, 500)]:
                    session.tracker.update(Aircraft(ident, utcnow(), callsign=callsign,
                        latitude=lat, longitude=0, altitude_ft=altitude))
                flights = session.flights()
                self.assertEqual([f.aircraft.hex_id for f in flights], ['ABC001', 'ABC002'])
                self.assertAlmostEqual(flights[0].distance_nm, 60.04, places=1)
                self.assertEqual(flights[0].bearing_deg, 0)
                self.assertTrue(flights[0].priority)
                self.assertEqual(passenger_ident(flights[0].aircraft, flights[0].metadata), 'DL123')
                self.assertEqual(session.selected.pinned().hex_id, 'ABC001')
                session.enrich([flights[0].aircraft])
                self.assertFalse(session.loader.has_pending())
                network.assert_not_called()
                usage.assert_not_called()

    def test_nearest_flights_use_cached_aircraft_without_provider_calls(self):
        with TemporaryDirectory() as folder, patch('feederboard.core.providers.urlopen') as network:
            with FlightTrackingSession(self.config(folder)) as session:
                session.resolver._database.put_aircraft('ABC002', 'B738', 'N123AA')
                for ident, lat in [('ABC001', .2), ('ABC002', .01)]:
                    session.tracker.update(Aircraft(ident, utcnow(), latitude=lat, longitude=0))
                flights = session.flights()
                self.assertEqual([f.aircraft.hex_id for f in flights], ['ABC002', 'ABC001'])
                self.assertEqual(flights[0].metadata.registration, 'N123AA')
                network.assert_not_called()

    def test_independent_sessions_read_same_config_and_cache(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'config.yaml'
            path.write_text('gathering_enabled: false\nmap_background_brightness: 250\n'
                            f'cache_database_file: {Path(folder) / "cache.db"}\n')
            config = AppConfig(**load_config(str(path)), config=str(path))
            self.assertEqual(config.map_background_brightness, 250)
            with FlightTrackingSession(config) as first, FlightTrackingSession(config) as second:
                database = CacheDatabase(config.cache_database_file)
                try:
                    database.put_aircraft('ABC001', 'A320', 'N123AB')
                finally:
                    database.close()
                aircraft = Aircraft('ABC001', utcnow(), callsign='DAL123', latitude=1, longitude=0)
                first.tracker.update(aircraft)
                second.tracker.update(aircraft)
                self.assertEqual(first.metadata(aircraft), second.metadata(aircraft))
                self.assertEqual(second.metadata(aircraft).aircraft_type, 'A320')
                self.assertIsNot(first.tracker, second.tracker)

    def test_restart_controls_and_shutdown_gate_enrichment(self):
        with TemporaryDirectory() as folder:
            config = self.config(folder, config=str(Path(folder) / 'config.yaml'))
            control = ControlState(config)
            with FlightTrackingSession(config, control) as session:
                self.assertFalse(session.needs_restart())
                control.set_overrides({'screen': False})
                self.assertFalse(session.needs_restart())
                control.update_config({'brightness': 42}, control.revision)
                self.assertTrue(session.needs_restart())
                self.assertFalse(session.requests_allowed())
                self.assertEqual(load_config(config.config)['brightness'], 42)
                saved = load_config(config.config)
                self.assertNotIn('map_background_brightness', saved)
                self.assertEqual(AppConfig(**saved).map_background_brightness, 100)

    def test_receiver_stops_before_context_exit_on_exception(self):
        with TemporaryDirectory() as folder:
            config = replace(self.config(folder), gathering_enabled=True)
            started, stopped = threading.Event(), threading.Event()
            def receive(tracker, host, port, stop, reconnect, health):
                started.set()
                stop.wait(2)
                if stop.is_set():
                    stopped.set()
            with patch('feederboard.core.runtime.receive_forever', side_effect=receive), \
                 self.assertRaisesRegex(RuntimeError, 'renderer failed'):
                with FlightTrackingSession(config) as session:
                    self.assertTrue(started.wait(1))
                    raise RuntimeError('renderer failed')
            self.assertTrue(stopped.is_set())
            self.assertFalse(session.loader.snapshot()['alive'])
            self.assertFalse(session.receiver.is_alive())
            self.assertFalse(session.snapshot()['metadata']['alive'])
            session.close()  # Repeated cleanup is safe.

    def test_final_usage_includes_request_finishing_during_shutdown(self):
        with TemporaryDirectory() as folder:
            with patch('feederboard.core.runtime.MetadataLoader') as factory:
                worker = factory.return_value
                usage = []
                worker.close.side_effect = lambda: usage.append({'requests': 1, 'reserved': 0})
                with FlightTrackingSession(self.config(folder)) as tracking:
                    with patch.object(tracking.resolver, 'usage', side_effect=lambda: list(usage)):
                        tracking.close()
                self.assertEqual(tracking.snapshot()['api_usage_today_utc'],
                                 [{'requests': 1, 'reserved': 0}])

    def test_failed_worker_start_closes_resolver(self):
        with TemporaryDirectory() as folder:
            with patch('feederboard.core.runtime.MetadataLoader', side_effect=RuntimeError('worker failed')), \
                 patch('feederboard.core.runtime.MarketingCarrierResolver') as resolver:
                with self.assertRaisesRegex(RuntimeError, 'worker failed'):
                    with FlightTrackingSession(self.config(folder)):
                        pass
                resolver.return_value.close.assert_called_once()

    def test_replay_with_keys_never_calls_external_apis(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'replay.sbs'
            path.write_text(message() + '\n')
            config = replace(self.config(folder), gathering_enabled=True, replay=str(path),
                             flightradar_enabled=True, flightaware_enabled=True,
                             flightradar_api_key='example', flightaware_api_key='example')
            with patch('feederboard.core.providers.urlopen') as network, \
                 patch('feederboard.core.flightaware_usage.urlopen') as usage, \
                 FlightTrackingSession(config) as session:
                session.receiver.join(timeout=2)
                self.assertTrue(session.health.snapshot()['finished'])
                self.assertEqual(len(session.flights()), 1)
                session.enrich([session.flights()[0].aircraft])
            network.assert_not_called()
            usage.assert_not_called()
