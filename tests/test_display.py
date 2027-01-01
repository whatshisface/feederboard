import math
from dataclasses import replace
import unittest
from unittest.mock import patch

from feederboard.led.compass import draw_bearing_glyph, draw_track_compass
from feederboard.led.display import (
    AIRPORT_MARKER, AIRPORT_RUNWAY, BLACK, DIM, MAP_CENTER, MAP_OUTLINE,
    Matrix, WHITE,
    airline_name_scroll, build_frame, draw_flight_list, draw_major_airports,
    draw_matrix, draw_overview, flight_list_color, flight_list_values, flight_route_scroll,
    intense_map_color,
    state_boundary_polylines,
)
from feederboard.core.identity import (
    AIRLINES, MILITARY_SERVICES, airline_for_callsign,
    manufacturer_for_aircraft_type, manufacturer_logo, marketing_icao,
    military_logo, military_service_for_flight, operator_logo,
)
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.presentation import aircraft_type_label, aircraft_type_labels
from feederboard.led.presentation import single_flight_route


DCA = (38.8512, -77.0402)


class DisplayTests(unittest.TestCase):
    def test_resolves_icao_prefix_case_insensitively(self):
        self.assertEqual(airline_for_callsign("dal123").name, "Delta Air Lines")
        self.assertEqual(airline_for_callsign("ZZZ123").wordmark, "FLIGHT")

    def test_single_view_uses_large_number_without_prefix_when_logo_is_shown(self):
        cases = [('AAL100', 'AAL', None, '100'),
                 ('JZA539', 'ACA', 'ACA8539', '8539'),
                 ('RPA1234', 'DAL', 'DAL4567', '4567'),
                 ('RPA1234', 'DAL', None, '1234'),
                 ('VIR21K', 'VIR', 'VIR21K', '21K'),
                 ('JBU123', 'JBU', 'B6123', '123')]
        for callsign, carrier, marketed, expected in cases:
            with self.subTest(callsign=callsign, marketed_ident=marketed):
                self.assertIsNotNone(operator_logo(carrier))
                aircraft = Aircraft('ABC123', utcnow(), callsign=callsign)
                matrix = draw_matrix(build_frame(aircraft, 1, marketing_carrier=carrier, marketed_ident=marketed))
                number = Matrix()
                number.text(46, 13, expected, WHITE, scale=2)
                self.assertEqual([row[46:100] for row in matrix.pixels[13:27]],
                                 [row[46:100] for row in number.pixels[13:27]])

    def test_single_view_retains_prefix_without_an_airline_logo(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='JZA539')
        with patch('feederboard.led.display.operator_logo', return_value=None):
            matrix = draw_matrix(build_frame(aircraft, 1, marketing_carrier='ACA', marketed_ident='ACA8539'))
        number = Matrix()
        number.text(15, 24, 'AC8539', WHITE, scale=2)
        self.assertEqual([row[:99] for row in matrix.pixels[12:48]],
                         [row[:99] for row in number.pixels[12:48]])

    def test_sparse_registration_is_centered_without_placeholders(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='N1DS')
        matrix = draw_matrix(build_frame(aircraft, 8, 75))
        expected = Matrix()
        expected.text(27, 15, 'N1DS', WHITE, scale=2)
        self.assertEqual([row[:99] for row in matrix.pixels[3:41]],
                         [row[:99] for row in expected.pixels[3:41]])
        self.assertFalse(any(pixel != BLACK for row in matrix.pixels[49:57] for pixel in row))
        self.assertFalse(any(pixel != BLACK for row in matrix.pixels[57:] for pixel in row[64:]))

    def test_manufacturer_registration_and_zero_telemetry(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='N414DH', altitude_ft=0,
                            groundspeed_kts=0, track_deg=0, vertical_rate_fpm=0)
        matrix = draw_matrix(build_frame(aircraft, 0, aircraft_type='C25A'))
        expected = Matrix()
        expected.text(46, 8, 'N414DH', WHITE)
        self.assertEqual([row[46:99] for row in matrix.pixels[3:22]],
                         [row[46:99] for row in expected.pixels[3:22]])
        for y in (49, 57):
            for x in (4, 68):
                self.assertTrue(any(pixel != BLACK for row in matrix.pixels[y:y+7]
                                    for pixel in row[x+54:x+59]))

    def test_registration_uses_large_flight_number_font_when_space_allows(self):
        aircraft = Aircraft('ABC123', utcnow())
        for registration, aircraft_type, x, y in [('N1DS', 'C25A', 46, 4),
                                                  ('N414DH', None, 15, 15)]:
            with self.subTest(registration=registration):
                frame = build_frame(aircraft, 4, registration=registration, aircraft_type=aircraft_type)
                expected = Matrix()
                expected.text(x, y, registration, WHITE, scale=2)
                self.assertEqual([row[x:99] for row in draw_matrix(frame).pixels[y:y+14]],
                                 [row[x:99] for row in expected.pixels[y:y+14]])

    def test_long_callsigns_and_flight_numbers_use_regular_single_pixel_strokes(self):
        for callsign, model, label, y in [('SKQ53', 'PC12', 'SKQ53', 8), ('AAL1234A', 'B738', '1234A', 17)]:
            with self.subTest(callsign=callsign):
                aircraft = Aircraft('ABC123', utcnow(), callsign=callsign)
                matrix = draw_matrix(build_frame(aircraft, 4, registration='N414DH', aircraft_type=model))
                expected = Matrix()
                expected.text(46, y, label, WHITE)
                self.assertEqual([row[46:99] for row in matrix.pixels[y:y+7]],
                                 [row[46:99] for row in expected.pixels[y:y+7]])

    def test_single_flight_frame_keeps_cached_registration_as_identifier(self):
        aircraft = Aircraft("ABC123", utcnow())

        frame = build_frame(
            aircraft, 12.5, aircraft_type="C25A", registration="N12345",
        )
        cached_registration = draw_matrix(frame)
        transmitted_registration = draw_matrix(build_frame(
            Aircraft("ABC123", utcnow(), callsign="N12345"),
            12.5, aircraft_type="C25A",
        ))

        self.assertEqual(frame.registration, "N12345")
        self.assertEqual(cached_registration.pixels, transmitted_registration.pixels)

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
        self.assertEqual(matrix.pixels[1][0], (217, 40, 52))
        # The flight number is rendered to the right of the left-side logo.
        self.assertTrue(any(pixel != BLACK for pixel in matrix.pixels[14][46:]))
        self.assertTrue(any(pixel != BLACK for pixel in matrix.pixels[31][46:100]))
        self.assertNotEqual(matrix.pixels[25][113], BLACK)
        # The lower row is populated for distance and vertical rate.
        self.assertTrue(any(pixel != BLACK for pixel in matrix.pixels[57]))

    def test_named_flight_preserves_details_and_telemetry_below_header(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='RPA5705', altitude_ft=11250,
                            groundspeed_kts=255, track_deg=215, vertical_rate_fpm=-1250)
        frame = build_frame(aircraft, 42, 62, 'DAL', 'MCO', 'DCA', 'E75L', marketed_ident='DAL5705')
        matrix = draw_matrix(frame)
        expected = Matrix()
        expected.text(19, 4, 'DELTA AIR LINES', (230, 230, 230))
        self.assertEqual(matrix.pixels[3:12], expected.pixels[3:12])
        original = draw_matrix(replace(frame, airline_name=''))
        # The flight data and compass shift together. The artwork fits the
        # slightly shorter box, and the telemetry glyphs are the same size.
        self.assertEqual([row[42:] for row in matrix.pixels[12:47]],
                         [row[42:] for row in original.pixels[3:38]])
        self.assertTrue(any(pixel != BLACK for row in matrix.pixels[12:48] for pixel in row[3:39]))
        self.assertEqual(matrix.pixels[48:], original.pixels[48:])
        sparse = draw_matrix(build_frame(replace(aircraft, callsign='N123AA'), 42, 62))
        self.assertTrue(all(pixel != BLACK for pixel in sparse.pixels[48]))
        self.assertEqual(matrix.pixels[49:], sparse.pixels[49:])
        fallback = build_frame(aircraft, 42)
        self.assertEqual(fallback.airline_name, 'REPUBLIC AIRWAYS')

    def test_long_airline_name_scrolls_continuously_on_its_own_row(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='AAL100')
        name = 'EXAMPLE INTERNATIONAL AIRLINES'
        frame = replace(build_frame(aircraft, 42, 62), airline_name=name)
        cycle = len(name) * 6 - 1 + 12
        self.assertEqual(airline_name_scroll('AMERICAN AIRLINES', 2), (0, None))
        self.assertEqual(airline_name_scroll(name, 0), (0, 1 / 16))
        self.assertEqual(airline_name_scroll(name, 3 / 32), (1, 1 / 32))
        self.assertEqual(airline_name_scroll(name, (cycle - 1) / 16), (cycle - 1, 1 / 16))
        self.assertEqual(airline_name_scroll(name, cycle / 16), (0, 1 / 16))
        start = draw_matrix(frame)
        middle = draw_matrix(replace(frame, airline_name_offset=cycle - 64))
        expected = Matrix()
        expected.text(64 - cycle, 4, name, (230, 230, 230))
        expected.text(64, 4, name, (230, 230, 230))
        self.assertEqual(middle.pixels[3:12], expected.pixels[3:12])
        self.assertEqual(middle.pixels[12:], start.pixels[12:])
        before_wrap = draw_matrix(replace(frame, airline_name_offset=cycle - 1))
        self.assertEqual([row[1:] for row in before_wrap.pixels[4:11]],
                         [row[:-1] for row in start.pixels[4:11]])

    def test_single_flight_route_uses_offline_place_names_and_code_fallbacks(self):
        for origin, destination, expected in (
            ('KMCO', 'DCA', 'ORLANDO → WASHINGTON NATIONAL'),
            ('YUL', None, 'MONTREAL →'),
            (None, 'KFIT', '→ FITCHBURG'),
            ('KDCA', 'DCA', 'WASHINGTON NATIONAL↩'),
            ('KJFK', 'LGA', 'JOHN F. KENNEDY → LAGUARDIA'),
            ('KJRB', None, 'KJRB →'),
            (None, None, ''),
        ):
            with self.subTest(origin=origin, destination=destination):
                self.assertEqual(single_flight_route(origin, destination), expected)
        self.assertEqual(single_flight_route('DCA', 'JFK', {'KDCA': 'WAS'}), 'WAS → JOHN F. KENNEDY')

    def test_shared_city_airports_use_distinct_names_on_any_route(self):
        for origin, destination, expected in (
            ('ORD', 'BOS', 'CHICAGO OHARE → BOSTON'),
            ('BOS', 'KMDW', 'BOSTON → CHICAGO MIDWAY'),
            ('MDW', None, 'CHICAGO MIDWAY →'),
            ('ORD', 'KORD', 'CHICAGO OHARE↩'),
            ('IAD', 'DCA', 'WASHINGTON DULLES → WASHINGTON NATIONAL'),
            ('LAX', 'BOS', 'LOS ANGELES → BOSTON'),
            ('SCGE', 'LAX', 'MARIA DOLORES → LOS ANGELES'),
            ('MIA', 'MIO', 'MIAMI → MIAMI MUNICIPAL'),
            ('MOP', 'MPZ', 'MOUNT PLEASANT MUNICIPAL MOP → MOUNT PLEASANT MUNICIPAL MPZ'),
        ):
            with self.subTest(origin=origin, destination=destination):
                self.assertEqual(single_flight_route(origin, destination), expected)

    def test_only_large_scheduled_airport_can_use_the_shared_city_label(self):
        for code, label in (
            ('ATL', 'ATLANTA'), ('KATL', 'ATLANTA'),
            ('PDK', 'DEKALB PEACHTREE'), ('FTY', 'FULTON COUNTY AIRPORT BROWN FIELD'),
        ):
            with self.subTest(code=code):
                self.assertEqual(single_flight_route(code, 'BOS'), f'{label} → BOSTON')

    def test_named_metros_keep_airport_names(self):
        for origin, destination, expected in (
            ('JFK', 'LGA', 'JOHN F. KENNEDY → LAGUARDIA'),
            ('LHR', 'LGW', 'LONDON HEATHROW → LONDON GATWICK'),
            ('LTN', 'STN', 'LONDON LUTON → LONDON STANSTED'),
            ('CDG', 'ORY', 'CHARLES DE GAULLE → PARIS-ORLY'),
            ('HND', 'NRT', 'TOKYO HANEDA → NARITA'),
            ('LIMC', 'LIN', 'MALPENSA → LINATE'),
            ('BGY', None, 'BERGAMO →'),
            ('ZSPD', 'SHA', 'PUDONG → HONGQIAO'),
            ('EZE', 'SABE', 'EZEIZA → AEROPARQUE'),
            ('LTFM', 'SAW', 'ISTANBUL → SABIHA GOKCEN'),
            ('KDFW', 'KDAL', 'DALLAS-FORT WORTH → LOVE FIELD'),
        ):
            with self.subTest(origin=origin, destination=destination):
                self.assertEqual(single_flight_route(origin, destination), expected)
        self.assertEqual(single_flight_route('LIN', 'MXP', {'LIML': 'MLN'}), 'MLN → MALPENSA')

    def test_route_scroll_extends_under_the_compass(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='AAL100', track_deg=215)
        frame = build_frame(aircraft, 42, origin='BOS', destination='EDDM')
        route = 'BOSTON → MUNICH'
        offset = 51
        self.assertEqual(flight_route_scroll(frame, 'BOSTON → OSLO', 2), (0, None))
        self.assertEqual(flight_route_scroll(frame, route, offset / 16), (offset, 1 / 16))
        narrow = draw_matrix(replace(frame, route_offset=offset))
        expected = Matrix()
        expected.text(46 - offset, 40, route, WHITE)
        expected.text(96, 40, route, WHITE)
        self.assertEqual([row[46:] for row in narrow.pixels[40:47]],
                         [row[46:] for row in expected.pixels[40:47]])
        self.assertTrue(any(WHITE in row[100:] for row in narrow.pixels[40:47]))
        initial = draw_matrix(frame)
        for y, (before, after) in enumerate(zip(initial.pixels, narrow.pixels)):
            if 40 <= y < 47:
                self.assertEqual(before[:46], after[:46])
            else:
                self.assertEqual(before, after)
        with patch('feederboard.led.display.operator_logo', return_value=None):
            self.assertEqual(flight_route_scroll(frame, route, 2), (0, None))
            wide = draw_matrix(frame)
        expected = Matrix()
        expected.text(20, 40, route, WHITE)
        self.assertEqual(wide.pixels[40:47], expected.pixels[40:47])

    def test_unknown_airline_uses_manufacturer_logo_and_keeps_compass_on_right(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="N414DH", track_deg=90)
        matrix = draw_matrix(build_frame(aircraft, 12.5, 90, aircraft_type="C25A"))
        self.assertTrue(any(
            pixel != BLACK for row in matrix.pixels[3:41] for pixel in row[2:40]
        ))
        self.assertNotEqual(matrix.pixels[16][113], BLACK)

    def test_maps_common_aircraft_types_to_manufacturers(self):
        expected = {
            "B38M": "Boeing", "A321": "Airbus", "E75L": "Embraer",
            "CL35": "Bombardier", "C25C": "Cessna", "PC12": "Pilatus",
            "GLF6": "Gulfstream", "F900": "Dassault", "H25B": "Hawker",
            "C17": "Boeing", "C172": "Cessna", "C177": "Cessna", "C30J": "Lockheed Martin",
            "GA7C": "Gulfstream", "GL7T": "Bombardier",
            "LJ35": "Learjet", "TBM9": "Daher",
        }
        for aircraft_type, name in expected.items():
            with self.subTest(aircraft_type=aircraft_type):
                manufacturer = manufacturer_for_aircraft_type(aircraft_type)
                self.assertIsNotNone(manufacturer)
                assert manufacturer is not None
                self.assertEqual(manufacturer.name, name)

    def test_manufacturers_use_square_icao_logos(self):
        for aircraft_type, size, operator in (("B38M", 90, "BOE"), ("A321", 54, None)):
            with self.subTest(aircraft_type=aircraft_type):
                logo = manufacturer_logo(manufacturer_for_aircraft_type(aircraft_type))
                self.assertIsNotNone(logo)
                assert logo is not None
                self.assertEqual(logo[:2], (size, size))
                if operator:
                    self.assertEqual(logo, operator_logo(operator))

    def test_identifies_military_service_from_distinctive_identifiers(self):
        expected = {
            ("BANNR58", "RCH"): "United States Air Force",
            ("PAT07", "PAT"): "United States Army",
            ("CNV123", "CNV"): "United States Navy",
            ("MARINE1", None): "United States Marine Corps",
            ("C2009", None): "United States Coast Guard",
            ("USSF1", None): "United States Space Force",
        }
        for identifiers, service_name in expected.items():
            with self.subTest(identifiers=identifiers):
                service = military_service_for_flight(*identifiers)
                self.assertIsNotNone(service)
                assert service is not None
                self.assertEqual(service.name, service_name)
                callsign, carrier = identifiers
                aircraft = Aircraft('ABC123', utcnow(), callsign=callsign)
                self.assertEqual(build_frame(aircraft, 42, marketing_carrier=carrier).airline_name,
                                 service_name.upper())
        self.assertIsNone(military_service_for_flight("AAL100", "AAL"))

    def test_loads_bundled_air_force_logo(self):
        self.assertIsNotNone(military_logo(MILITARY_SERVICES["AIR_FORCE"]))

    def test_military_service_mark_takes_precedence_over_manufacturer(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="PAT07", track_deg=90)
        matrix = draw_matrix(build_frame(
            aircraft, 12.5, 90, marketing_carrier="PAT", aircraft_type="H60",
        ))
        army = MILITARY_SERVICES["ARMY"]
        self.assertEqual(matrix.pixels[1][0], army.accent)
        self.assertTrue(any(
            pixel == army.primary
            for row in matrix.pixels[12:48] for pixel in row[3:39]
        ))
        self.assertNotEqual(matrix.pixels[25][113], BLACK)

    def test_distance_bearing_occupies_the_character_before_the_digits(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='AAL100', track_deg=215)
        frame = build_frame(aircraft, 42, 62)
        matrix = draw_matrix(frame)
        expected = Matrix()
        expected.text(4, 57, 'DIST  42NM', DIM)
        without_bearing = draw_matrix(replace(frame, bearing_deg=None))
        self.assertEqual(without_bearing.pixels[57:], expected.pixels[57:])
        self.assertEqual(matrix.pixels[:57], without_bearing.pixels[:57])
        glyph = ('..###', '...##', '..#.#', '.#...', '#....')
        for row, line in enumerate(glyph, 58):
            expected.pixels[row][34:39] = [DIM if pixel == '#' else BLACK for pixel in line]
        self.assertEqual(matrix.pixels[57:], expected.pixels[57:])

        no_track = draw_matrix(replace(frame, aircraft=replace(aircraft, track_deg=None)))
        self.assertEqual(no_track.pixels[48:], matrix.pixels[48:])
        self.assertFalse(any(pixel != BLACK for row in no_track.pixels[12:39] for pixel in row[100:]))

    def test_type_labels_keep_recognizable_codes_and_distinguish_models(self):
        for code, label in [
            ('B738', '737-800'), (' b38m ', '737 MAX8'), ('BCS3', 'A220-300'),
            ('C172', 'C172'), ('A321', 'A321'), ('G700', 'G700'), ('G7', 'G7'),
            ('CRJ2', 'CRJ-200'), ('CRJ7', 'CRJ-700'), ('CRJ9', 'CRJ-900'),
            ('GA7C', 'G700'), ('GL7T', 'GL7T'), ('GLF5', 'G-V'),
            ('C25B', 'CJ3'), ('C68A', 'LATITUDE'), ('C700', 'LONGITUDE'),
            ('C56X', '560XL'), ('C650', 'C650'), ('ZZZZ', 'ZZZZ'), (None, ''),
        ]:
            with self.subTest(code=code):
                self.assertEqual(aircraft_type_label(code), label)

    def test_every_local_type_label_fits_above_three_digit_distance(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='AAL123')
        for code, label in aircraft_type_labels().items():
            with self.subTest(code=code, label=label):
                self.assertRegex(code, r'^[A-Z0-9]{2,4}$')
                self.assertRegex(label, r'^[A-Z0-9][A-Z0-9 -]{0,8}$')
                frame = build_frame(aircraft, 999, aircraft_type=code)
                matrix = draw_matrix(frame)
                self.assertEqual(frame.aircraft_type, code)
                expected = Matrix()
                expected.text(43 if len(label) == 9 else 46, 31, label, WHITE)
                self.assertEqual([row[40:] for row in matrix.pixels[31:38]],
                                 [row[40:] for row in expected.pixels[31:38]])

    def test_wide_distance_preserves_full_aircraft_type_label(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='AAL123')
        matrix = draw_matrix(build_frame(aircraft, 1000, aircraft_type='A35K'))
        expected = Matrix()
        expected.text(43, 31, 'A350-1000', WHITE)
        expected.text(4, 57, 'DIST', DIM)
        expected.compact_text(40, 58, '1000NM', DIM)
        self.assertEqual([row[40:] for row in matrix.pixels[31:38]],
                         [row[40:] for row in expected.pixels[31:38]])
        self.assertEqual(matrix.pixels[57:], expected.pixels[57:])

    def test_formats_flight_list_columns_and_identifier_preference(self):
        aircraft = Aircraft(
            "ABC123", utcnow(), callsign="AAL100", altitude_ft=12_500,
        )
        metadata = FlightMetadata("AAL", "DCA", "LGA", "B38M", "N12345")
        self.assertEqual(
            flight_list_values(aircraft, 8.6, metadata),
            ("AA100", "DCA→LGA", "9", "12.5"),
        )
        aircraft.callsign = None
        self.assertEqual(flight_list_values(aircraft, 8.6, metadata)[0], "N12345")
        self.assertEqual(
            flight_list_values(aircraft, 8.6, FlightMetadata(""))[0],
            "ABC123",
        )

    def test_known_parent_brand_translates_list_identifier(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="RPA4583")
        metadata = FlightMetadata("AAL")

        self.assertEqual(flight_list_values(aircraft, 9, metadata)[0], "AA4583")
        self.assertEqual(flight_list_color(aircraft, metadata), AIRLINES["AAL"].accent)

    def test_does_not_rewrite_tactical_military_callsign(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="BANNR58")
        self.assertEqual(
            flight_list_values(aircraft, 9, FlightMetadata("RCH"))[0],
            "BANNR58",
        )

    def test_draws_five_row_flight_list_with_column_header(self):
        flights = [(
            Aircraft(
                f"ABC12{index}", utcnow(), callsign=f"TST{index:04d}",
                altitude_ft=35000 + index * 1000,
            ),
            float(100 + index),
            FlightMetadata("", "DCA", "IAD"),
        ) for index in range(6)]
        matrix = draw_flight_list(flights)
        self.assertTrue(any(
            pixel != BLACK for row in matrix.pixels[1:8] for pixel in row
        ))
        header_route_left = min(
            x for y in range(1, 8) for x in range(43, 84)
            if matrix.pixels[y][x] != BLACK
        )
        first_route_left = min(
            x for y in range(12, 19) for x in range(43, 84)
            if matrix.pixels[y][x] != BLACK
        )
        self.assertEqual(header_route_left, first_route_left + 6)
        self.assertTrue(all(
            matrix.pixels[y][x] == BLACK
            for y in range(12, 59) for x in (41, 42, 84, 85, 103, 104)
        ))
        self.assertTrue(any(pixel != BLACK for pixel in matrix.pixels[52]))
        self.assertFalse(any(
            pixel != BLACK for row in matrix.pixels[60:] for pixel in row
        ))

    def test_palette_brightens_dim_accents_in_both_views_and_keeps_text_contrast(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="AAL100", altitude_ft=12000)
        for source, expected in [((100, 50, 25), (217, 108, 54)),
                                 ((20, 240, 50), (20, 240, 50)), (BLACK, BLACK)]:
            with self.subTest(source=source):
                overrides = {"AAL": source}
                single = draw_matrix(build_frame(aircraft, 4), overrides)
                table = draw_flight_list([(aircraft, 4, FlightMetadata("AAL"))], overrides)
                self.assertEqual(single.pixels[1][0], expected)
                self.assertEqual(set(table.pixels[12]), {BLACK, expected})
                self.assertIn(WHITE, single.pixels[13])
                self.assertIn((150, 180, 204), single.pixels[49])
                self.assertIn((201, 216, 230), table.pixels[1])

    def test_colors_list_rows_by_cached_marketed_airline(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="RPA100")
        aal_color = flight_list_color(aircraft, FlightMetadata("AAL"))
        dal_color = flight_list_color(aircraft, FlightMetadata("DAL"))

        self.assertEqual(aal_color, AIRLINES["AAL"].accent)
        self.assertEqual(dal_color, AIRLINES["DAL"].display_color)
        self.assertNotEqual(aal_color, dal_color)

    def test_missing_fields_are_blank_and_zeroes_align_right(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='N1DS')
        metadata = FlightMetadata('')
        self.assertEqual(flight_list_values(aircraft, 0, metadata), ('N1DS', '', '0', ''))
        aircraft.altitude_ft = 0
        matrix = draw_flight_list([(aircraft, 0, metadata)])
        expected = Matrix()
        color = flight_list_color(aircraft, metadata)
        expected.text(98, 12, '0', color)
        expected.text(111, 12, '0.0', color)
        self.assertEqual([row[43:] for row in matrix.pixels[12:19]],
                         [row[43:] for row in expected.pixels[12:19]])

    def test_centers_short_routes_between_ident_and_distance(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="AAL100", altitude_ft=1000)
        matrix = draw_flight_list([(
            aircraft, 9, FlightMetadata("AAL", "DCA"),
        )])
        route_pixels = [
            x for y in range(12, 19) for x in range(43, 84)
            if matrix.pixels[y][x] != BLACK
        ]

        self.assertTrue(route_pixels)
        self.assertAlmostEqual(
            (min(route_pixels) + max(route_pixels)) / 2, 63, delta=1,
        )

    def test_track_compass_rotates_plane_and_keeps_a_fixed_north_marker(self):
        north = Matrix()
        east = Matrix()
        color = (255, 0, 0)
        draw_track_compass(north, 20, 20, 0, color)
        draw_track_compass(east, 20, 20, 90, color)
        self.assertGreater(north.pixels[12][20][0], east.pixels[12][20][0])
        self.assertGreater(east.pixels[20][28][0], north.pixels[20][28][0])
        self.assertEqual(north.pixels[8][20], east.pixels[8][20])
        self.assertGreater(north.pixels[8][20][0], north.pixels[32][20][0])
        for x, y in ((11, 11), (29, 11), (29, 29), (11, 29)):
            self.assertNotEqual(north.pixels[y][x], BLACK)
            self.assertEqual(north.pixels[y][x], east.pixels[y][x])

    def test_track_compass_antialiases_diagonal_plane_edges(self):
        matrix = Matrix()
        color = (200, 120, 40)
        draw_track_compass(matrix, 20, 20, 45, color)
        interior_pixels = [
            matrix.pixels[y][x] for y in range(12, 29) for x in range(12, 29)
            if (x - 20)**2 + (y - 20)**2 < 81 and matrix.pixels[y][x] != BLACK
        ]
        self.assertIn(color, interior_pixels)
        self.assertTrue(any(pixel != color for pixel in interior_pixels))
        self.assertTrue(all(
            0 <= pixel[channel] <= color[channel]
            for pixel in interior_pixels for channel in range(3)
        ))

    def test_bearing_arrow_quantizes_to_eight_one_character_glyphs(self):
        glyphs = []
        for bearing in (0, 45, 90, 135, 180, 225, 270, 315, 359):
            matrix = Matrix()
            draw_bearing_glyph(matrix, 4, 5, bearing, WHITE)
            lit_pixels = tuple((x, y) for y, row in enumerate(matrix.pixels)
                               for x, pixel in enumerate(row) if pixel != BLACK)
            self.assertTrue(all(4 <= x < 9 and 5 <= y < 10 for x, y in lit_pixels))
            glyphs.append(lit_pixels)
        self.assertEqual(len(set(glyphs)), 8)
        self.assertEqual(glyphs[-1], glyphs[0])

    def test_overview_draws_aircraft_dot_inside_radius(self):
        aircraft = Aircraft("ABC123", utcnow(), latitude=DCA[0], longitude=DCA[1])
        color = AIRLINES["AAL"].accent
        intense_color = intense_map_color(color)
        matrix = draw_overview([(aircraft, color)], *DCA, 200)
        self.assertEqual(matrix.pixels[32][64], intense_color)
        self.assertEqual(max(intense_color), 255)
        self.assertEqual(sum(pixel == intense_color for row in matrix.pixels for pixel in row), 1)

    def test_overview_uses_equal_miles_per_pixel_on_both_axes(self):
        latitude, longitude = DCA
        miles_per_degree = 60 * 1.15078
        longitude_scale = miles_per_degree * math.cos(math.radians(latitude))
        north = Aircraft(
            "NORTH1", utcnow(), latitude=latitude + 50 / miles_per_degree,
            longitude=longitude,
        )
        east = Aircraft(
            "EAST01", utcnow(), latitude=latitude,
            longitude=longitude + 50 / longitude_scale,
        )

        matrix = draw_overview([
            (north, (255, 0, 0)), (east, (0, 255, 0)),
        ], latitude, longitude, 200)

        self.assertEqual(matrix.pixels[16][64], (255, 0, 0))
        self.assertEqual(matrix.pixels[32][80], (0, 255, 0))

    def test_overview_center_marker_is_four_pixels(self):
        matrix = draw_overview([], *DCA, 200)
        self.assertEqual(sum(pixel == MAP_CENTER for row in matrix.pixels for pixel in row), 4)
        self.assertEqual(matrix.pixels[31][63:65], [MAP_CENTER, MAP_CENTER])
        self.assertEqual(matrix.pixels[32][63:65], [MAP_CENTER, MAP_CENTER])

    def test_overview_switches_major_airports_between_runways_and_pixels(self):
        close_map = draw_overview([], *DCA, 60)
        wide_map = draw_overview([], *DCA, 61)

        def runway_pixels(matrix):
            return [
                pixel for row in matrix.pixels for pixel in row
                if pixel not in {BLACK, MAP_CENTER, AIRPORT_MARKER}
                and max(pixel) > max(MAP_OUTLINE)
            ]

        self.assertTrue(runway_pixels(close_map))
        self.assertFalse(runway_pixels(wide_map))
        self.assertNotIn(
            AIRPORT_MARKER, (pixel for row in close_map.pixels for pixel in row),
        )
        self.assertIn(
            AIRPORT_MARKER, (pixel for row in wide_map.pixels for pixel in row),
        )

    def test_wide_overview_airport_marker_is_one_full_intensity_pixel(self):
        matrix = draw_overview([], 33.6407, -84.6, 61)
        self.assertEqual(
            sum(pixel == AIRPORT_MARKER for row in matrix.pixels for pixel in row),
            1,
        )

    def test_airport_runways_are_not_antialiased(self):
        matrix = Matrix()
        latitude, longitude = DCA
        radius = 60
        miles_per_degree = 60 * 1.15078
        draw_major_airports(
            matrix, latitude, longitude, radius, radius / 2,
            miles_per_degree,
            miles_per_degree * math.cos(math.radians(latitude)),
        )

        runway_pixels = {
            pixel for row in matrix.pixels for pixel in row if pixel != BLACK
        }
        self.assertEqual(runway_pixels, {AIRPORT_RUNWAY})

    def test_map_background_brightness_changes_only_outlines(self):
        normal = draw_overview([], *DCA, 200)
        brighter = draw_overview([], *DCA, 200,
                                 background_brightness=200)
        hidden = draw_overview([], *DCA, 200,
                               background_brightness=0)
        changed = 0
        for original_row, bright_row, hidden_row in zip(normal.pixels, brighter.pixels, hidden.pixels):
            for original, bright, dark in zip(original_row, bright_row, hidden_row):
                if original not in {MAP_CENTER, AIRPORT_MARKER}:
                    changed += 1
                    for before, after in zip(original, bright):
                        self.assertLessEqual(abs(after - before * 2), 1)
                    self.assertEqual(dark, BLACK)
                else:
                    self.assertEqual(bright, original)
                    self.assertEqual(dark, original)
        self.assertGreater(changed, 0)

    def test_overview_draws_coastline_beneath_markers(self):
        matrix = draw_overview([], *DCA, 200)
        coast_pixels = [
            pixel for row in matrix.pixels for pixel in row
            if pixel not in {BLACK, MAP_CENTER, AIRPORT_MARKER}
        ]
        self.assertTrue(coast_pixels)
        self.assertTrue(any(pixel != MAP_OUTLINE for pixel in coast_pixels))
        self.assertTrue(all(pixel[0] <= MAP_OUTLINE[0] for pixel in coast_pixels))
        self.assertEqual(matrix.pixels[31][63:65], [MAP_CENTER, MAP_CENTER])

    def test_overview_draws_us_state_boundaries_away_from_coast(self):
        self.assertTrue(state_boundary_polylines())
        matrix = draw_overview([], 38.5, -98.0, 200)
        outline_pixels = [
            pixel for row in matrix.pixels for pixel in row
            if pixel not in {BLACK, MAP_CENTER, AIRPORT_MARKER}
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


class FriendsArtworkTests(unittest.TestCase):
    def test_logo_replaces_airline_art_and_list_colors_differ(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from PIL import Image

        from feederboard.core.identity import FRIEND_COLOR, PRIORITY_COLOR

        aircraft = Aircraft('ABC123', utcnow(), callsign='DAL456')
        ordinary = draw_matrix(build_frame(aircraft, 1))
        with TemporaryDirectory() as directory:
            logo = Path(directory) / 'custom.png'
            missing = Path(directory) / 'missing.png'
            self.assertEqual(draw_matrix(build_frame(aircraft, 1, friend_logo=missing)).pixels, ordinary.pixels)
            Image.new('RGBA', (2, 2), (*FRIEND_COLOR, 255)).save(logo)
            friend = draw_matrix(build_frame(aircraft, 1, friend_logo=logo))
        self.assertNotEqual([row[3:39] for row in ordinary.pixels[12:48]],
                            [row[3:39] for row in friend.pixels[12:48]])
        self.assertTrue(any(all(abs(a - b) <= 2 for a, b in zip(pixel, FRIEND_COLOR))
                            for row in friend.pixels[12:48] for pixel in row[3:39]))
        rows = [(aircraft, 1, FlightMetadata('DAL'))]
        self.assertEqual(draw_flight_list(rows, highlights={'ABC123': 'priority'}).pixels[20][0], PRIORITY_COLOR)

    def test_overlong_identifier_uses_whole_registration_or_hex(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='LONGCALLSIGN')
        metadata = FlightMetadata('', registration='N123AB')
        self.assertEqual(flight_list_values(aircraft, 1, metadata)[0], 'N123AB')
        self.assertEqual(flight_list_values(aircraft, 1, FlightMetadata(''))[0], 'ABC123')

    def test_friends_underline_matches_regular_and_compact_ident_glyphs(self):
        from feederboard.core.identity import FRIEND_COLOR
        from feederboard.core.models import FlightMetadata

        for ident in ('AF1', 'AB12345678'):
            with self.subTest(ident=ident):
                aircraft = Aircraft('ABC123', utcnow(), callsign=ident)
                rows = [(aircraft, 1, FlightMetadata(''))]
                with patch('feederboard.led.presentation.list_flight_ident', return_value=ident):
                    matrix = draw_flight_list(rows, highlights={'ABC123': 'friend'})
                glyphs = [x for x in range(41) if any(row[x] == FRIEND_COLOR for row in matrix.pixels[12:20])]
                underline = [x for x in range(41) if matrix.pixels[20][x] == FRIEND_COLOR]
                self.assertTrue(glyphs)
                self.assertEqual(underline, list(range(glyphs[0], glyphs[-1] + 1)))
                self.assertLess(glyphs[-1], 40)
