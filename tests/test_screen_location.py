from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from feederboard.core import AppConfig
from feederboard.screen.app import board_snapshot
from feederboard.screen.location import Gpsd, Position, ReceiverLocationFile


class ScreenLocationTests(unittest.TestCase):
    def test_gpsd_requires_a_valid_position_fix(self):
        for invalid in ({'mode': 1}, {'lat': True}, {'lon': float('nan')}, {'lat': 91}, {'class': 'SKY'}):
            message = {'class': 'TPV', 'mode': 2, 'lat': 0, 'lon': -81} | invalid
            self.assertIsNone(Position.from_tpv(message))
        self.assertEqual(Position.from_tpv({'class': 'TPV', 'mode': 3, 'lat': 0, 'lon': -81}),
                         Position(0, -81))

    def test_stale_fix_expires(self):
        gpsd = Gpsd()
        gpsd._fix = Position(30, -81), 1
        with patch('feederboard.screen.location.time.monotonic', side_effect=[12, 14]):
            self.assertEqual(gpsd.current(), Position(30, -81))
            self.assertIsNone(gpsd.current())

    def test_watch_ignores_other_reports_and_accepts_a_fix(self):
        gpsd = Gpsd()
        control = Mock()
        control.settings.return_value = AppConfig(screen_location_source='gps'), 0
        with patch('feederboard.screen.location.socket.create_connection') as connect:
            client = connect.return_value.__enter__.return_value
            client.makefile.return_value = BytesIO(b'{"class":"SKY"}\r\n'
                                                   b'{"class":"TPV","mode":2,"lat":30,"lon":-81}\r\n')
            gpsd._watch(control, Event())
            connect.assert_called_once_with(('127.0.0.1', 2947), timeout=2)
            client.sendall.assert_called_once_with(b'?WATCH={"enable":true,"json":true};\n')
        self.assertEqual(gpsd.current(), Position(30, -81))

    def test_effective_location_sets_map_and_flight_ranking_origin(self):
        session = Mock()
        session.flights.return_value = ()
        session.tracker.all_aircraft.return_value = ()
        session.health.snapshot.return_value = dict(connected=True, message_age_seconds=0, mode='live', finished=False)
        session.control.effective.return_value = dict(screen=True, gathering=True)
        manual = (38, -77)
        gps = Position(30, -81)
        for source, fix, expected in (('manual', gps, manual), ('gps', None, manual), ('gps', gps, (30, -81))):
            with self.subTest(source=source, fix=fix):
                config = AppConfig(latitude=manual[0], longitude=manual[1], screen_location_source=source)
                snapshot = board_snapshot(session, config, gps_position=fix)
                self.assertEqual((snapshot['map']['latitude'], snapshot['map']['longitude']), expected)
                session.flights.assert_called_with(origin=expected)

    def test_shared_file_contains_only_the_effective_coordinates(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'location.json'
            receiver = ReceiverLocationFile(path)
            with patch('feederboard.screen.location.time.monotonic', side_effect=[1, 4]):
                receiver.publish(Position(30, -81))
                receiver.publish(Position(30, -81))
                receiver.publish(Position(31, -82))
            self.assertEqual(json.loads(path.read_text()), {'class': 'TPV', 'mode': 2, 'lat': 31, 'lon': -82})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
