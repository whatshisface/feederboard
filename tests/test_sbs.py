from datetime import datetime, timezone
import unittest

from feederboard.core.sbs import parse_message


class SbsTests(unittest.TestCase):
    def test_parse_position_message(self):
        line = "MSG,3,1,1,ABC123,1,2026/09/21,12:00:00.000,2026/09/21,12:00:00.000,TEST123,35000,450,270,40.0,-74.0,0,1234,0,0,0,0"
        aircraft = parse_message(line, datetime(2026, 9, 21, tzinfo=timezone.utc))
        self.assertIsNotNone(aircraft)
        assert aircraft is not None
        self.assertEqual(aircraft.hex_id, "ABC123")
        self.assertEqual(aircraft.callsign, "TEST123")
        self.assertEqual(aircraft.altitude_ft, 35000)
        self.assertEqual(aircraft.latitude, 40.0)
        self.assertIs(aircraft.on_ground, False)


    def test_rejects_non_message(self):
        self.assertIsNone(parse_message("SEL,1,2,3"))
