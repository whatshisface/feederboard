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

    def test_helicopters_use_known_cached_types(self):
        for aircraft_type in ['R22', 'R44', 'R66', 'B06', 'B407', 'EC35', 'H60', 'S76',
                              ' a139 ', 'A149', 'A169', 'A189']:
            with self.subTest(aircraft_type=aircraft_type):
                self.assertEqual(aircraft_icon(aircraft_type), 'helicopter')

    def test_missing_unknown_and_similar_prefixes_are_generic_planes(self):
        for aircraft_type in [None, '', 'UNKNOWN', 'B738', 'B350', 'EC99', 'H25B', 'R44X', 'V22']:
            with self.subTest(aircraft_type=aircraft_type):
                self.assertEqual(aircraft_icon(aircraft_type), 'plane')

    def test_astra_is_a_fixed_wing_aircraft_not_an_astar_helicopter(self):
        self.assertEqual(aircraft_icon('ASTR'), 'plane')
        self.assertEqual(aircraft_icon('AS50'), 'helicopter')


if __name__ == '__main__':
    unittest.main()
