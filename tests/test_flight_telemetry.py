"""Cached remote-flight data must preserve display identity without network work."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from feederboard.core.models import Aircraft, FlightMetadata
from feederboard.core.presentation import flight_summary


class FlightTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 22, 12, 30, tzinfo=timezone.utc)
        self.aircraft = Aircraft('ABC123', self.now, callsign='RPA1234',
                                 altitude_ft=12500, groundspeed_kts=242.5,
                                 track_deg=123.5, latitude=39.1, longitude=-77.2,
                                 vertical_rate_fpm=-640, on_ground=False,
                                 position_seen=self.now)
        self.metadata = FlightMetadata('DAL', 'KDCA', 'KLGA', aircraft_type='E175',
                                       registration='N123EX', marketed_ident='DAL4567',
                                       identity_basis='codeshare')

    def test_identity_telemetry_geometry_and_local_branding(self):
        with patch('feederboard.core.providers.urlopen') as network:
            row = flight_summary(self.aircraft, self.metadata, distance=8.25,
                                 bearing=214.5, color_overrides={'DAL': (1, 2, 3)})
            network.assert_not_called()
        self.assertEqual((row['flight'], row['list_flight'], row['hex_id']),
                         ('DL4567', 'DL4567', 'ABC123'))
        self.assertEqual((row['route'], row['identity']), ('DCA-LGA', 'Codeshare'))
        self.assertEqual((row['airline_icao'], row['logo_key']), ('DAL', 'DAL'))
        self.assertEqual(row['manufacturer_key'], 'EMBRAER')
        self.assertIsNone(row['service_key'])
        self.assertEqual(row['color'], (1, 2, 3))
        expected = dict(aircraft_type='E175', registration='N123EX', origin='KDCA',
                        destination='KLGA', latitude=39.1, longitude=-77.2,
                        altitude_ft=12500, speed_kts=242.5, track_deg=123.5,
                        vertical_rate_fpm=-640, on_ground=False, distance_nm=8.25,
                        bearing_deg=214.5, last_seen=self.now.isoformat(),
                        position_seen=self.now.isoformat())
        for key, value in expected.items():
            self.assertEqual(row[key], value, key)
        json.dumps(row, allow_nan=False)

    def test_unknown_nonfinite_fields_and_missing_geometry_are_null(self):
        aircraft = Aircraft('ABC123', self.now, latitude=float('nan'),
                            groundspeed_kts=float('inf'))
        row = flight_summary(aircraft, FlightMetadata(''))
        for key in ('latitude', 'longitude', 'altitude_ft', 'speed_kts', 'track_deg',
                    'vertical_rate_fpm', 'distance_nm', 'bearing_deg', 'position_seen',
                    'logo_key', 'manufacturer_key', 'service_key'):
            self.assertIsNone(row[key], key)
        self.assertEqual(row['flight'], 'ABC123')
        json.dumps(row, allow_nan=False)

    def test_service_ident_overrides_airline_artwork(self):
        self.aircraft.callsign = 'RCH123'
        row = flight_summary(self.aircraft, FlightMetadata('RCH', aircraft_type='C17'))
        self.assertEqual(row['service_key'], 'AIR_FORCE')
        self.assertIsNone(row['logo_key'])
        self.assertEqual(row['flight'], 'RCH123')
