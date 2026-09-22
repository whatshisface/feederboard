import unittest

from feederboard.display import AIRLINES, BLACK, Matrix, WHITE, airline_for_callsign, build_frame, draw_matrix, draw_overview, flight_number, marketing_icao, operator_logo
from feederboard.models import Aircraft, utcnow


class DisplayTests(unittest.TestCase):
    def test_resolves_icao_prefix_case_insensitively(self):
        self.assertEqual(airline_for_callsign("dal123").name, "Delta Air Lines")
        self.assertEqual(airline_for_callsign("ZZZ123").wordmark, "FLIGHT")

    def test_hides_icao_prefix_from_flight_number(self):
        self.assertEqual(flight_number("AAL123", "ABC123"), "123")
        self.assertEqual(flight_number("ZZZ123", "ABC123"), "ZZZ123")
        self.assertEqual(flight_number("N123AB", "ABC123"), "N123AB")

    def test_uses_marketed_brand_for_single_parent_regionals(self):
        self.assertEqual(marketing_icao("ENY"), "AAL")
        self.assertEqual(marketing_icao("EDV"), "DAL")
        self.assertEqual(marketing_icao("RPA"), "RPA")

    def test_draws_at_native_matrix_resolution(self):
        aircraft = Aircraft(
            "ABC123", utcnow(), callsign="AAL100", altitude_ft=30000,
            groundspeed_kts=450, track_deg=270, vertical_rate_fpm=-1500,
        )
        matrix = draw_matrix(build_frame(aircraft, 12.5, 90, origin="IAD", destination="ORD", aircraft_type="B38M"))
        self.assertEqual((matrix.width, matrix.height), (128, 64))
        self.assertEqual(matrix.pixels[0][0], AIRLINES["AAL"].accent)
        # The flight number is rendered to the right of the left-side logo.
        self.assertTrue(any(pixel != (0, 0, 0) for pixel in matrix.pixels[5][46:]))
        self.assertTrue(any(pixel != (0, 0, 0) for pixel in matrix.pixels[22][46:100]))
        self.assertNotEqual(matrix.pixels[22][113], (0, 0, 0))
        # The lower row is populated for heading and vertical rate.
        self.assertTrue(any(pixel != (0, 0, 0) for pixel in matrix.pixels[55]))

    def test_unknown_airline_uses_logo_panel_for_direction_arrow(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="ZZZ123")
        matrix = draw_matrix(build_frame(aircraft, 12.5, 90))
        self.assertNotEqual(matrix.pixels[21][21], (0, 0, 0))

    def test_overview_draws_aircraft_dot_inside_radius(self):
        aircraft = Aircraft("ABC123", utcnow(), latitude=38.85644, longitude=-77.18697)
        matrix = draw_overview([(aircraft, AIRLINES["AAL"].primary)], 38.85644, -77.18697, 200, 100)
        self.assertEqual(matrix.pixels[32][64], AIRLINES["AAL"].primary)

    def test_loads_vendored_operator_logo(self):
        logo = operator_logo("AAL")
        self.assertIsNotNone(logo)
        assert logo is not None
        self.assertEqual(logo[:2], (90, 90))

    def test_loads_logo_outside_local_airline_registry(self):
        # The entire FlightAware set is available, not only AIRLINES entries.
        self.assertIsNotNone(operator_logo("AIC"))

    def test_font_has_crisp_led_pixels(self):
        matrix = Matrix()
        matrix.text(2, 2, "A", WHITE, scale=2)
        self.assertEqual(matrix.pixels[2][6], WHITE)
        self.assertEqual(matrix.pixels[2][3], BLACK)
