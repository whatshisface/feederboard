"""Browser map colors retain the existing LED identity and hue contracts."""
import unittest

from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.led.display import flight_list_color, intense_map_color
from feederboard.screen.presentation import aircraft_icon, map_aircraft_color


class ScreenMapPresentationTests(unittest.TestCase):
    def test_colors_match_led_map_for_carriers_translations_military_and_unknown(self):
        for callsign, metadata, overrides in [
                ('AAL123', FlightMetadata('AAL'), None),
                ('RPA1234', FlightMetadata('DAL', marketed_ident='DAL4567'), None),
                ('SKW1234', FlightMetadata('UAL'), {'UAL': (30, 60, 120)}),
                ('UAL1234', FlightMetadata('UAL'), {'UAL': (0, 0, 0)}),
                ('RCH123', FlightMetadata('RCH'), {'RCH': (255, 0, 0)}),
                ('PAT123', FlightMetadata('PAT'), None),
                ('NAVY123', FlightMetadata(''), None),
                ('N123AB', FlightMetadata(''), None)]:
            with self.subTest(callsign=callsign, overrides=overrides):
                aircraft = Aircraft('abc123', utcnow(), callsign=callsign)
                self.assertEqual(map_aircraft_color(aircraft, metadata, overrides),
                                 intense_map_color(flight_list_color(aircraft, metadata, overrides)))

    def test_aircraft_icon_by_cached_type(self):
        cases = {
            'helicopter': ('R22', 'R44', 'R66', 'B06', 'B407', 'EC35', 'H60', 'S76',
                           ' a139 ', 'A149', 'A169', 'A189', 'AS50'),
            'plane': (None, '', 'UNKNOWN', 'B738', 'B350', 'EC99', 'H25B', 'R44X', 'V22', 'ASTR'),
        }
        for expected, aircraft_types in cases.items():
            for aircraft_type in aircraft_types:
                with self.subTest(aircraft_type=aircraft_type, expected_icon=expected):
                    self.assertEqual(aircraft_icon(aircraft_type), expected)


if __name__ == '__main__':
    unittest.main()
