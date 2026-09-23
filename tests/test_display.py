import unittest

from feederboard.display import AIRLINES, BLACK, MAP_OUTLINE, Matrix, WHITE, airline_for_callsign, build_frame, draw_bearing_arrow, draw_matrix, draw_overview, flight_number, intense_map_color, marketing_icao, operator_logo, state_boundary_polylines
from feederboard.models import Aircraft, utcnow


class DisplayTests(unittest.TestCase):
    def test_resolves_icao_prefix_case_insensitively(self):
        self.assertEqual(airline_for_callsign("dal123").name, "Delta Air Lines")
        self.assertEqual(airline_for_callsign("ZZZ123").wordmark, "FLIGHT")

    def test_hides_icao_prefix_from_flight_number(self):
        self.assertEqual(flight_number("AAL123", "ABC123"), "123")
        self.assertEqual(flight_number("VIR21K", "ABC123"), "21K")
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

    def test_bearing_arrow_antialiases_diagonal_edges(self):
        matrix = Matrix()
        color = (200, 120, 40)
        draw_bearing_arrow(matrix, 20, 20, 45, color, radius=14)
        arrow_pixels = [
            pixel for row in matrix.pixels for pixel in row if pixel != BLACK
        ]
        self.assertIn(color, arrow_pixels)
        self.assertTrue(any(pixel != color for pixel in arrow_pixels))
        self.assertTrue(all(
            0 <= pixel[channel] <= color[channel]
            for pixel in arrow_pixels for channel in range(3)
        ))

    def test_bearing_arrow_has_a_filled_head_and_thicker_shaft(self):
        matrix = Matrix()
        draw_bearing_arrow(matrix, 20, 20, 0, WHITE, radius=14)
        self.assertEqual(matrix.pixels[20][20], WHITE)
        self.assertEqual(matrix.pixels[19][20], WHITE)
        self.assertGreaterEqual(sum(
            pixel != BLACK for pixel in matrix.pixels[9]
        ), 5)

    def test_overview_draws_aircraft_dot_inside_radius(self):
        aircraft = Aircraft("ABC123", utcnow(), latitude=38.85644, longitude=-77.18697)
        color = AIRLINES["AAL"].primary
        intense_color = intense_map_color(color)
        matrix = draw_overview([(aircraft, color)], 38.85644, -77.18697, 200, 100)
        self.assertEqual(matrix.pixels[32][64], intense_color)
        self.assertEqual(max(intense_color), 255)
        self.assertEqual(sum(pixel == intense_color for row in matrix.pixels for pixel in row), 1)

    def test_overview_center_marker_is_four_pixels(self):
        matrix = draw_overview([], 38.85644, -77.18697, 200, 100)
        self.assertEqual(sum(pixel == WHITE for row in matrix.pixels for pixel in row), 4)
        self.assertEqual(matrix.pixels[31][63:65], [WHITE, WHITE])
        self.assertEqual(matrix.pixels[32][63:65], [WHITE, WHITE])

    def test_overview_draws_coastline_beneath_markers(self):
        matrix = draw_overview([], 38.85644, -77.18697, 200, 100)
        coast_pixels = [
            pixel for row in matrix.pixels for pixel in row
            if pixel not in {BLACK, WHITE}
        ]
        self.assertTrue(coast_pixels)
        self.assertTrue(any(pixel != MAP_OUTLINE for pixel in coast_pixels))
        self.assertTrue(all(pixel[0] <= MAP_OUTLINE[0] for pixel in coast_pixels))
        self.assertEqual(matrix.pixels[31][63:65], [WHITE, WHITE])

    def test_overview_draws_us_state_boundaries_away_from_coast(self):
        self.assertTrue(state_boundary_polylines())
        matrix = draw_overview([], 38.5, -98.0, 200, 100)
        outline_pixels = [
            pixel for row in matrix.pixels for pixel in row
            if pixel not in {BLACK, WHITE}
        ]
        self.assertTrue(outline_pixels)
        self.assertTrue(all(pixel[0] <= MAP_OUTLINE[0] for pixel in outline_pixels))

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
