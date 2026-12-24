"""Shared friendly display labels must not replace official flight identities."""
from dataclasses import asdict
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from feederboard.core.config import AppConfig
from feederboard.led.display import draw_flight_list, flight_list_color, flight_list_values, Matrix
from feederboard.core.identity import AIRLINES
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.presentation import (
    airline_list_codes, flight_aliases, flight_summary, known_iata_codes, list_flight_ident, normalize_flight,
    passenger_ident,
)
from feederboard.led.presentation import single_flight_ident
from feederboard.core.selection import FilteredTracker
from feederboard.core.tracker import AircraftTracker
from feederboard.screen.app import flight_snapshot


class AirlineListCodeTests(unittest.TestCase):
    def aircraft(self, callsign):
        return Aircraft('ABC123', utcnow(), callsign=callsign, latitude=39, longitude=-77)

    def test_asset_translations_are_intuitive_and_collision_free_including_unchanged_codes(self):
        self.assertEqual(airline_list_codes(), {
            'WN': 'SW', 'B6': 'JB', 'F9': 'FR', 'NK': 'SP',
            'LH': 'LU', 'VS': 'VA', 'QK': 'JZ'})
        effective = {}
        for brand in AIRLINES.values():
            if brand.iata:
                label = airline_list_codes().get(brand.iata, brand.iata)
                self.assertNotIn(label, effective, (label, brand.name, effective.get(label)))
                effective[label] = brand.name

    def test_every_known_iata_carrier_uses_its_list_code_and_preserves_number_suffix(self):
        for icao, brand in AIRLINES.items():
            if not brand.iata:
                continue
            with self.subTest(carrier=icao):
                # The explicit commercial number also preserves Jazz charter identity.
                metadata = FlightMetadata(icao, marketed_ident=icao + '0034A')
                aircraft = self.aircraft(icao + '0034A')
                expected = airline_list_codes().get(brand.iata, brand.iata) + '0034A'
                self.assertEqual(flight_list_values(aircraft, 1, metadata)[0], expected)
                self.assertEqual(flight_snapshot(aircraft, metadata, 1, 90, False, AppConfig())['flight'], expected)
                self.assertEqual(passenger_ident(aircraft, metadata), brand.iata + '0034A')
                self.assertEqual(single_flight_ident(aircraft, metadata, icao), '0034A')

    def test_verified_marketed_identity_is_selected_before_list_translation(self):
        aircraft = self.aircraft('RPA1234')
        metadata = FlightMetadata('RPA', marketed_ident='B6567')
        self.assertEqual(list_flight_ident(aircraft, metadata), 'JB567')
        self.assertEqual(flight_snapshot(aircraft, metadata, 1, 90, False, AppConfig())['flight'], 'JB567')
        self.assertEqual(passenger_ident(aircraft, metadata), 'B6567')
        aircraft = self.aircraft('JZA539')
        self.assertEqual(list_flight_ident(aircraft, FlightMetadata('ACA', marketed_ident='ACA8539')), 'AC8539')
        self.assertEqual(list_flight_ident(aircraft, FlightMetadata('JZA', marketed_ident='QK539')), 'JZ539')

    def test_bundled_reference_maps_carriers_without_a_built_in_brand(self):
        for carrier, prefix in [('AAY', 'G4'), ('RPA', 'YX'), ('UCA', 'C5'), ('BMA', '2T'), ('VOS', 'N3')]:
            with self.subTest(carrier=carrier):
                aircraft = self.aircraft(carrier + '0034A')
                metadata = FlightMetadata(carrier)
                expected = prefix + '0034A'
                self.assertEqual(flight_list_values(aircraft, 1, metadata)[0], expected)
                self.assertEqual(flight_snapshot(aircraft, metadata, 1, 90, False, AppConfig())['flight'], expected)
                self.assertEqual(passenger_ident(aircraft, metadata), carrier + '0034A')
        self.assertEqual(list_flight_ident(self.aircraft('RPA1234'),
                                           FlightMetadata('RPA', marketed_ident='G4567')), 'G4567')

    def test_display_aliases_support_icao_only_operators_and_keep_official_pin_labels(self):
        with patch('feederboard.core.presentation.airline_list_codes', return_value={'EJA': 'NJ', 'G4': 'AG'}):
            aircraft = self.aircraft('EJA782')
            self.assertEqual(list_flight_ident(aircraft, FlightMetadata('EJA')), 'NJ782')
            aircraft = self.aircraft('AAY123')
            self.assertEqual(flight_aliases(aircraft, FlightMetadata('AAY')),
                             {'ABC123', 'AAY123', 'G4123', 'AG123'})
        self.assertEqual(list_flight_ident(self.aircraft('EJA782'),
                                           FlightMetadata('EJA', registration='N782QS')), 'N782QS')

    def test_only_list_text_changes_not_colors_summaries_or_metadata(self):
        aircraft = self.aircraft('SWA123')
        metadata = FlightMetadata('SWA', 'DCA', 'IAD', 'B738', marketed_ident='SWA456',
                                  identity_basis='commercial_number', codeshares=('UAL567',))
        before = asdict(metadata)
        with patch('feederboard.core.providers.urlopen') as network:
            self.assertEqual(list_flight_ident(aircraft, metadata), 'SW456')
            self.assertEqual(flight_summary(aircraft, metadata)['flight'], 'WN456')
            self.assertEqual(single_flight_ident(aircraft, metadata), 'WN456')
            color = flight_list_color(aircraft, metadata)
            image = draw_flight_list([(aircraft, 1, metadata)])
            expected = Matrix()
            expected.text(0, 12, 'SW456', color)
            self.assertEqual([row[:41] for row in image.pixels[12:19]],
                             [row[:41] for row in expected.pixels[12:19]])
            network.assert_not_called()
        self.assertEqual(asdict(metadata), before)
        self.assertEqual(color, AIRLINES['SWA'].accent)

    def test_unmapped_airlines_fall_back_without_rewriting_non_airline_idents(self):
        for callsign, carrier, expected in [('N123AB', 'SWA', 'N123AB'),
                                             ('N3123', 'VOS', 'N3123'),
                                             ('ZZZ123', 'ZZZ', 'ABC123'),
                                             ('B6123', 'RCH', 'B6123'),
                                             ('AF123', 'RCH', 'AF123'),
                                             ('BANNR58', 'RCH', 'BANNR58'),
                                             (None, '', 'ABC123')]:
            with self.subTest(callsign=callsign):
                self.assertEqual(list_flight_ident(self.aircraft(callsign), FlightMetadata(carrier)), expected)

    def test_pins_and_priorities_accept_list_codes_and_official_codes(self):
        aircraft = self.aircraft('JBU1234')
        metadata = FlightMetadata('JBU', marketed_ident='B6567')
        tracker = AircraftTracker()
        tracker.update(aircraft)
        for alias in ['JB567', 'B6567', 'JBU567', 'JBU1234']:
            with self.subTest(alias=alias):
                selected = FilteredTracker(tracker, AppConfig(pin=alias, priority_flights=(alias,)), lambda _: metadata)
                self.assertEqual(selected.pinned().hex_id, aircraft.hex_id)
                self.assertTrue(selected.priority(aircraft))
        self.assertNotIn(normalize_flight('JB1234'), flight_aliases(aircraft, metadata))

    def test_invalid_or_colliding_asset_is_rejected(self):
        known_iata_codes()
        for aliases in [{'WN': 'AA'}, {'WN': 'SW', 'B6': 'SW'}, {'WN': 'SWA'},
                        {'WN': 'sw'}, {'ZZ': 'ZZ'}, {'WN': 12}, []]:
            with self.subTest(aliases=aliases):
                airline_list_codes.cache_clear()
                try:
                    with patch.object(Path, 'read_text', return_value=json.dumps(aliases)):
                        with self.assertRaises(ValueError):
                            airline_list_codes()
                finally:
                    airline_list_codes.cache_clear()
