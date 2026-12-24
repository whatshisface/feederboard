"""Passenger identities must stay accurate without extra paid lookups."""
from contextlib import closing
from pathlib import Path
import sqlite3
import threading
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from feederboard.core.cache import CacheDatabase
from feederboard.led.app import _run_session, build_nearby_flights, build_overview_aircraft, map_enrichment_candidates
from feederboard.core.control import ControlState
from feederboard.core.config import AppConfig, build_parser
from feederboard.led.display import (
    BLACK, build_frame, draw_flight_list, draw_matrix, flight_list_color, flight_list_values,
)
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.presentation import airline_ident, display_carrier, flight_summary, normalize_flight, passenger_ident, route_label
from feederboard.core.identity import AIRLINES, airline_display_color
from feederboard.core.providers import AirportCodeResolver, metadata_from_response, metadata_from_flightradar_response
from feederboard.core.selection import FilteredTracker
from feederboard.core.tracker import AircraftTracker
from feederboard.led.presentation import led_route
from test_features import CaptureDisplay


class PassengerBoardTests(unittest.TestCase):
    def setUp(self):
        self.aircraft = Aircraft('ABC123', utcnow(), callsign='RPA1234', latitude=39, longitude=-77)

    def test_codeshare_keeps_its_number_in_both_scenes(self):
        metadata = metadata_from_response({'flights': [{
            'ident_icao': 'RPA1234', 'codeshares': [{'ident_icao': 'DAL4567'}],
        }]}, 'RPA', 'RPA')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident, metadata.identity_basis),
                         ('DAL', 'DAL4567', 'codeshare'))
        self.assertEqual(flight_list_values(self.aircraft, 9, metadata)[0], 'DL4567')
        actual = draw_matrix(build_frame(self.aircraft, 9, marketing_carrier='DAL', marketed_ident=metadata.marketed_ident))
        expected = draw_matrix(build_frame(Aircraft('ABC123', utcnow(), callsign='DAL4567'), 9, marketing_carrier='DAL'))
        self.assertEqual(actual.pixels, expected.pixels)

    def test_fr24_commercial_flight_number_and_alphanumeric_suffix(self):
        metadata = metadata_from_flightradar_response({'data': [{
            'flight': 'VS21K', 'callsign': 'VIR21K', 'painted_as': 'VIR',
        }]}, 'VIR')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident), ('VIR', 'VIR21K'))
        self.assertEqual(passenger_ident(self.aircraft, metadata), 'VS21K')
        self.assertIsNone(airline_ident('N123AB'))
        self.assertEqual(normalize_flight(' b6 123 '), 'JBU123')

    def test_ambiguous_codeshares_do_not_choose_by_airline_order(self):
        for codeshares in [['DAL4567', 'AAL6789'], ['AAL6789', 'DAL4567']]:
            metadata = metadata_from_response({'flights': [{
                'ident_icao': 'RPA1234', 'codeshares': codeshares,
            }]}, 'RPA', 'RPA')
            self.assertEqual(metadata.marketing_icao, 'RPA')
            self.assertIsNone(metadata.marketed_ident)
            self.assertEqual(metadata.identity_basis, 'ambiguous_codeshares')
            self.assertEqual(passenger_ident(self.aircraft, metadata), 'RPA1234')

    def test_single_parent_rule_selects_a_supported_ident(self):
        metadata = metadata_from_response({'flights': [{
            'ident_icao': 'ENY1234', 'codeshares': ['DAL1111', 'AAL5678'],
        }]}, 'AAL', 'ENY')
        self.assertEqual(metadata.marketed_ident, 'AAL5678')
        self.assertEqual(passenger_ident(self.aircraft, metadata), 'AA5678')

    def test_jazz_selects_air_canada_codeshare_without_using_operating_digits(self):
        metadata = metadata_from_response({'flights': [{
            'ident_icao': 'JZA539', 'codeshares': ['UAL8503', 'ACA8539'],
        }]}, 'ACA', 'JZA')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident), ('ACA', 'ACA8539'))
        aircraft = Aircraft('ABC123', utcnow(), callsign='JZA539')
        self.assertEqual(passenger_ident(aircraft, metadata), 'AC8539')
        self.assertEqual(flight_list_values(aircraft, 4, metadata)[0], 'AC8539')
        actual = draw_matrix(build_frame(aircraft, 4, marketing_carrier='ACA', marketed_ident=metadata.marketed_ident))
        expected = draw_matrix(build_frame(Aircraft('ABC123', utcnow(), callsign='ACA8539'), 4, marketing_carrier='ACA'))
        self.assertEqual(actual.pixels, expected.pixels)
        self.assertEqual(passenger_ident(aircraft, FlightMetadata('JZA')), 'AC539')

    def test_jazz_charter_number_remains_jazz_when_provider_identifies_it(self):
        metadata = metadata_from_flightradar_response({'data': [{'flight': 'QK539', 'painted_as': 'JZA'}]}, 'ACA')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident), ('JZA', 'JZA539'))
        self.assertEqual(passenger_ident(Aircraft('ABC123', utcnow(), callsign='JZA539'), metadata), 'QK539')

    def test_multiple_numbers_select_only_the_carrier_and_deduplicate_iata_aliases(self):
        metadata = metadata_from_response({'flights': [{
            'ident_icao': 'RPA1234', 'codeshares': ['DAL4567', 'DAL6789'],
        }]}, 'RPA', 'RPA')
        self.assertEqual((metadata.marketing_icao, metadata.marketed_ident, metadata.identity_basis),
                         ('DAL', None, 'ambiguous_number'))
        self.assertEqual(passenger_ident(self.aircraft, metadata), 'DL1234')
        metadata = metadata_from_response({'flights': [{
            'ident_icao': 'RPA1234', 'codeshares': ['DAL4567'], 'codeshares_iata': ['DL4567'],
        }]}, 'RPA', 'RPA')
        self.assertEqual(metadata.marketed_ident, 'DAL4567')
        self.assertEqual(metadata.codeshares, ('DAL4567',))

    def test_legacy_carrier_translation_is_displayed_without_becoming_verified_metadata(self):
        metadata = FlightMetadata('DAL')
        self.assertEqual(passenger_ident(self.aircraft, metadata), 'DL1234')
        self.assertIsNone(metadata.marketed_ident)
        metadata = metadata_from_response({'flights': [{'ident_icao': 'ENY1234'}]}, 'AAL', 'ENY')
        self.assertEqual(metadata.identity_basis, 'parent_rule')
        self.assertIsNone(metadata.marketed_ident)

    def test_cached_number_with_unknown_source_is_distinct_from_carrier_translation(self):
        metadata = FlightMetadata('DAL', marketed_ident='DAL4567', identity_basis='unknown')
        summary = flight_summary(self.aircraft, metadata)
        self.assertEqual((summary['flight'], summary['identity']), ('DL4567', 'Marketed flight number'))
        self.assertEqual(flight_summary(self.aircraft, FlightMetadata('DAL'))['identity'],
                         'Carrier translation (operating number)')

    def test_carrier_only_regional_cache_is_consistent_across_every_scene_and_selection(self):
        cases = [('RPA', 'AAL', 'AA'), ('RPA', 'DAL', 'DL'), ('RPA', 'UAL', 'UA'),
                 ('SKW', 'UAL', 'UA'), ('ENY', 'AAL', 'AA'), ('EDV', 'DAL', 'DL'),
                 ('ASH', 'UAL', 'UA'), ('JZA', 'ACA', 'AC')]
        for index, (operator, carrier, prefix) in enumerate(cases):
            with self.subTest(operator=operator, carrier=carrier):
                resolver = MarketingCarrierResolver(cache_database_path=':memory:',
                                                    legacy_metadata_path=None, legacy_airport_path=None)
                self.addCleanup(resolver.close)
                number = str(3450 + index)
                aircraft = Aircraft('ABC123', utcnow(), callsign=operator + number, latitude=39, longitude=-77)
                saved = FlightMetadata(carrier, 'DCA', 'LGA', 'E75L')
                expires = time.time() + 86400
                resolver._database.put_flight(aircraft.callsign, saved, expires)
                tracker = AircraftTracker()
                tracker.update(aircraft)
                with patch('feederboard.core.providers.urlopen') as network:
                    rows = build_nearby_flights(tracker, resolver, 39, -77)
                    metadata = rows[0][2]
                    self.assertEqual(flight_list_values(aircraft, 0, metadata)[0], prefix + number)
                    self.assertEqual(flight_summary(aircraft, metadata)['airline'], AIRLINES[carrier].name)
                    self.assertEqual(flight_summary(aircraft, metadata)['flight'], prefix + number)
                    expected = airline_display_color(carrier)
                    self.assertEqual(flight_list_color(aircraft, metadata), expected)
                    self.assertEqual(build_overview_aircraft(tracker, resolver)[0][1], expected)
                    actual = draw_matrix(build_frame(aircraft, 0, marketing_carrier=metadata.marketing_icao))
                    canonical = draw_matrix(build_frame(Aircraft('ABC123', utcnow(), callsign=carrier + number),
                                                       0, marketing_carrier=carrier))
                    self.assertEqual(actual.pixels, canonical.pixels)
                    selected = FilteredTracker(tracker, AppConfig(pin=prefix + number,
                                               priority_flights=(prefix + number,)), lambda _: metadata)
                    self.assertEqual(selected.pinned().hex_id, aircraft.hex_id)
                    self.assertTrue(selected.priority(aircraft))
                    network.assert_not_called()
                self.assertEqual(resolver._database.get_flight(aircraft.callsign), saved)
                self.assertEqual(resolver._database._connection.execute('SELECT expires_at FROM flight_metadata').fetchone()[0], expires)

    def test_local_parent_mapping_overrides_legacy_operator_only_branding(self):
        aircraft = Aircraft('ABC123', utcnow(), callsign='ENY1234')
        metadata = FlightMetadata('ENY')
        self.assertEqual(display_carrier(aircraft, metadata), 'AAL')
        self.assertEqual(passenger_ident(aircraft, metadata), 'AA1234')
        self.assertEqual(flight_list_color(aircraft, metadata), airline_display_color('AAL'))

    def test_complete_marketed_ident_also_controls_logo_map_and_airline_name(self):
        metadata = FlightMetadata('RPA', marketed_ident='DAL4567', identity_basis='codeshare')
        self.assertEqual(display_carrier(self.aircraft, metadata), 'DAL')
        self.assertEqual(passenger_ident(self.aircraft, metadata), 'DL4567')
        self.assertEqual(flight_summary(self.aircraft, metadata)['airline'], 'Delta Air Lines')
        self.assertEqual(flight_list_color(self.aircraft, metadata), airline_display_color('DAL'))
        actual = draw_matrix(build_frame(self.aircraft, 9, marketing_carrier='RPA', marketed_ident='DAL4567'))
        expected = draw_matrix(build_frame(Aircraft('ABC123', utcnow(), callsign='DAL4567'), 9, marketing_carrier='DAL'))
        self.assertEqual(actual.pixels, expected.pixels)

    def test_offline_airport_labels_and_partial_routes(self):
        with patch('feederboard.core.providers.urlopen') as network:
            database = CacheDatabase(':memory:', None, None)
            self.addCleanup(database.close)
            resolver = AirportCodeResolver('token', database)
            self.assertEqual(resolver.resolve('EGLL'), 'LHR')
            self.assertEqual(resolver.cached('KJFK'), 'JFK')
            self.assertEqual(resolver.resolve('KDCA'), 'DCA')
            network.assert_not_called()
        self.assertEqual(route_label('EGLL', 'KJFK'), 'LHR-JFK')
        self.assertEqual(route_label('KDCA', None), 'DCA-???')
        self.assertEqual(route_label(None, 'KJFK'), '???-JFK')
        self.assertEqual(route_label('ZZZZ', 'YYYY'), 'ZZZZ-YYYY')
        self.assertEqual(route_label('L 40.00000 -120.00000', 'KJFK'), '???-JFK')
        self.assertEqual(route_label('L 40.00000 -120.00000', None), '---')

    def test_airport_overrides_win_over_cache_and_reference(self):
        database = CacheDatabase(':memory:', None, None)
        self.addCleanup(database.close)
        database.put_airport('KDCA', 'OLD')
        resolver = AirportCodeResolver('token', database, overrides={'KDCA': 'DCA'})
        self.assertEqual(resolver.cached('KDCA'), 'DCA')
        self.assertEqual(resolver.resolve('KDCA'), 'DCA')
        self.assertEqual(resolver.resolve('DCA'), 'DCA')
        self.assertEqual(AirportCodeResolver(None, database).cached('KDCA'), 'OLD')

    def test_airport_override_is_reversible_and_literal(self):
        resolver = MarketingCarrierResolver(cache_database_path=':memory:',
                                            legacy_metadata_path=None, legacy_airport_path=None,
                                            airport_overrides={'KDCA': 'EGLL'})
        self.addCleanup(resolver.close)
        resolver._database.put_flight('RPA1234', FlightMetadata('DAL', 'DCA', 'LGA'), time.time() + 86400)
        metadata = resolver.resolve('RPA1234', 'RPA')
        self.assertEqual((metadata.origin, metadata.destination), ('DCA', 'LGA'))
        self.assertEqual(route_label(metadata.origin, metadata.destination, {'KDCA': 'EGLL'}), 'EGLL-LGA')
        self.assertEqual(resolver._database.get_flight('RPA1234').origin, 'DCA')
        resolver._airport_overrides.clear()
        self.assertEqual(resolver.resolve('RPA1234', 'RPA').origin, 'DCA')
        self.assertEqual(route_label(metadata.origin, metadata.destination), 'DCA-LGA')

    def test_unknown_airport_with_local_label_needs_no_paid_conversion(self):
        resolver = MarketingCarrierResolver('token', cache_database_path=':memory:',
                                            legacy_metadata_path=None, legacy_airport_path=None,
                                            airport_overrides={'ZZZZ': 'ABC'})
        self.addCleanup(resolver.close)
        result = FlightMetadata('DAL', 'ZZZZ', 'EGLL')
        with patch.object(resolver._providers, 'flightradar', return_value=result), \
             patch('feederboard.core.providers.urlopen') as network:
            metadata = resolver.resolve('RPA1234', 'RPA')
            network.assert_not_called()
        self.assertEqual(metadata.origin, 'ZZZZ')
        self.assertEqual(route_label(metadata.origin, metadata.destination, resolver._airport_overrides), 'ABC-LHR')

    def test_map_enrichment_is_bounded_and_respects_viewport_and_filters(self):
        tracker = AircraftTracker()
        for index, (lat, lon, ground) in enumerate([(0, 179.9, False), (0, -179.9, False),
                                                   (.8, 179.9, False), (0, 178, False),
                                                   (0, 179.9, True)]):
            tracker.update(Aircraft(f'ABC{index:03}', utcnow(), latitude=lat, longitude=lon, on_ground=ground))
        selected = FilteredTracker(tracker, AppConfig(airborne_only=True))
        candidates = map_enrichment_candidates(selected, 0, 179.9, 60, 5)
        self.assertEqual([a.hex_id for a in candidates], ['ABC000', 'ABC001'])
        self.assertEqual(len(map_enrichment_candidates(selected, 0, 179.9, 60, 1)), 1)

    def test_map_runtime_uses_opt_in_only_and_reuses_cache_for_status(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            database = CacheDatabase(path, None, None)
            database.put_flight('RPA1234', FlightMetadata('DAL', 'DCA', 'LGA',
                                marketed_ident='DAL4567', identity_basis='codeshare'), time.time() + 86400)
            database.close()
            for lookups in (False, True):
                config = AppConfig(scene='map', once=True, map_api_lookups=lookups,
                                   cache_database_file=path, status_file='')
                tracker = AircraftTracker()
                tracker.update(self.aircraft)
                control, display = ControlState(config), CaptureDisplay()
                worker = Mock()
                worker.snapshot.return_value = {'last_error': None, 'alive': False}
                worker.drain.return_value = False
                with patch('feederboard.core.runtime.AircraftTracker', return_value=tracker), \
                     patch('feederboard.core.runtime.MetadataLoader', return_value=worker), \
                     patch('feederboard.core.runtime.receive_forever'), \
                     patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(_run_session(config, control, 0, threading.Event(), display), 0)
                    network.assert_not_called()
                if lookups:
                    worker.submit.assert_called_once_with('RPA1234', 'RPA', 'ABC123')
                else:
                    worker.submit.assert_not_called()
                summary = control.snapshot()['status']['flights'][0]
                self.assertEqual((summary['flight'], summary['route'], summary['identity']),
                                 ('DL4567', 'DCA-LGA', 'Codeshare'))
                self.assertEqual((summary['latitude'], summary['longitude']), (39, -77))
                self.assertIsInstance(summary['distance_nm'], float)
                self.assertIsInstance(summary['bearing_deg'], float)
                self.assertEqual(summary['airline_icao'], 'DAL')
                self.assertEqual(control.snapshot()['status']['trail_api_version'], 1)
                self.assertNotIn('trail', summary)
                self.assertTrue(control.flight_trail('ABC123')['reset'])

    def test_unmapped_route_and_long_ident_fit_without_column_overlap(self):
        self.aircraft.callsign = 'RPA12345'
        metadata = FlightMetadata('RPA', 'ZZZZ', 'YYYY')
        self.assertEqual(flight_list_values(self.aircraft, 999, metadata)[1], '')
        matrix = draw_flight_list([(self.aircraft, 999, metadata)])
        self.assertTrue(all(pixel == BLACK for row in matrix.pixels[12:19] for pixel in row[43:84]))
        for column in (41, 42, 84, 85, 103, 104):
            self.assertTrue(all(matrix.pixels[y][column] == BLACK for y in range(12, 19)))

    def test_routes_use_whole_endpoints_and_direction(self):
        for origin, destination, expected in [
            (None, None, ''), ('DCA', None, 'DCA→'), (None, 'JFK', '→JFK'),
            ('KDCA', 'DCA', 'DCA↩'), ('KFIT', 'JFK', '→JFK'),
            ('DCA', 'KFIT', 'DCA→'), ('KFIT', None, 'KFIT→'),
            ('KFIT', 'KBAZ', ''), ('DCA', 'JFK', 'DCA-JFK'),
        ]:
            with self.subTest(origin=origin, destination=destination):
                self.assertEqual(led_route(origin, destination, list_mode=True), expected)
        self.assertEqual(led_route('KFIT', 'KBAZ'), 'KFIT-KBAZ')

    def test_readable_colors_and_override_consistency(self):
        for carrier in ('DAL', 'NKS', 'BAW', 'AFR', 'DLH'):
            self.assertGreaterEqual(max(flight_list_color(self.aircraft, FlightMetadata(carrier))), 150)
        colors = {flight_list_color(self.aircraft, FlightMetadata(code)) for code in ('BAW', 'AFR', 'DLH')}
        self.assertEqual(len(colors), 3)
        overrides = {'DAL': (1, 230, 120)}
        self.assertEqual(flight_list_color(self.aircraft, FlightMetadata('DAL'), overrides), (1, 230, 120))
        matrix = draw_matrix(build_frame(self.aircraft, 1, marketing_carrier='DAL'), overrides)
        self.assertEqual(matrix.pixels[0][0], (1, 230, 120))

    def test_marketed_priority_and_pin_use_cached_aliases(self):
        tracker = AircraftTracker()
        tracker.update(self.aircraft)
        metadata = FlightMetadata('DAL', marketed_ident='DAL4567', codeshares=('AAL6789',))
        selected = FilteredTracker(tracker, AppConfig(pin='DL4567', priority_flights=('AA6789',)), lambda _: metadata)
        self.assertTrue(selected.priority(self.aircraft))
        self.assertEqual(selected.pinned().hex_id, self.aircraft.hex_id)
        selected = FilteredTracker(tracker, AppConfig(pin='DL1234'), lambda _: metadata)
        self.assertIsNone(selected.pinned())

    def test_new_metadata_roundtrips_without_new_calls_inside_30_days(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            metadata = FlightMetadata('DAL', 'DCA', 'LGA', 'E75L', marketed_ident='DAL4567',
                                      identity_basis='codeshare', codeshares=('DAL4567',))
            resolver = MarketingCarrierResolver('token', cache_database_path=path,
                                                legacy_metadata_path=None, legacy_airport_path=None)
            with patch.object(resolver._providers, 'flightradar', return_value=metadata) as query:
                resolver.resolve('RPA1234', 'RPA', 'ABC123')
                self.assertEqual(resolver.resolve('RPA1234', 'RPA', 'DEF456'), metadata)
                query.assert_called_once()
            resolver.close()
            resolver = MarketingCarrierResolver('token', cache_database_path=path,
                                                legacy_metadata_path=None, legacy_airport_path=None)
            try:
                with patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(resolver.resolve('RPA1234', 'RPA'), metadata)
                    network.assert_not_called()
            finally:
                resolver.close()

    def test_existing_cache_migration_keeps_expiry_and_does_not_refetch(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'cache.db')
            expires = time.time() + 86400
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('''CREATE TABLE flight_metadata (callsign TEXT PRIMARY KEY, flight_id TEXT,
                    source TEXT, carrier TEXT NOT NULL, origin TEXT, destination TEXT, aircraft_type TEXT,
                    expires_at REAL NOT NULL, version INTEGER NOT NULL)''')
                db.execute('INSERT INTO flight_metadata VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                           ('RPA1234', 'old-leg', 'flightaware', 'DAL', 'KDCA', 'KLGA', 'E75L', expires, 5))
            resolver = MarketingCarrierResolver('token', cache_database_path=path,
                                                legacy_metadata_path=None, legacy_airport_path=None)
            try:
                with patch('feederboard.core.providers.urlopen') as network:
                    metadata = resolver.resolve('RPA1234', 'RPA')
                    self.assertEqual((metadata.origin, metadata.destination), ('DCA', 'LGA'))
                    self.assertIsNone(metadata.marketed_ident)
                    network.assert_not_called()
                saved = resolver._database._connection.execute('SELECT expires_at FROM flight_metadata').fetchone()[0]
                self.assertEqual(saved, expires)
            finally:
                resolver.close()

    def test_override_validation_and_cli(self):
        config = AppConfig(**vars(build_parser().parse_args([
            '--map-api-lookups', '--airport-overrides', '{" kdca ": "dca"}',
            '--airline-color-overrides', '{"DAL": [10, 200, 255]}',
        ])))
        self.assertTrue(config.map_api_lookups)
        self.assertEqual(config.airport_overrides, {'KDCA': 'DCA'})
        self.assertEqual(config.airline_color_overrides, {'DAL': (10, 200, 255)})
        self.assertFalse(AppConfig().map_api_lookups)
        for overrides in ({'DAL': [0, True, 1]}, {'DAL': [0, 256, 1]}, {'DL': [0, 1, 2]}):
            with self.assertRaises(ValueError):
                AppConfig(airline_color_overrides=overrides)
