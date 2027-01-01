from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from feederboard.core.aircraft_reference import reference_aircraft
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.runtime import cache_aircraft_metadata


class AircraftReferenceTests(unittest.TestCase):
    def test_offline_lookup_fills_display_gaps_and_respects_cached_aircraft_identity(self):
        aircraft = Aircraft('A0BCDE', utcnow(), callsign='RPA1234')
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'aircraft_db.zip'
            with ZipFile(path, 'w') as archive:
                archive.writestr('A.json', json.dumps({'children': ['A0']}))
                archive.writestr('A0.json', json.dumps({'BCDE': {'r': 'N123AB', 't': 'E75L'}}))

            with patch('feederboard.core.aircraft_reference.AIRCRAFT_DATABASE', path), \
                    closing(MarketingCarrierResolver(cache_database_path=':memory:')) as resolver:
                metadata = FlightMetadata('RPA', aircraft_type='C172')
                display = cache_aircraft_metadata(aircraft, metadata, resolver)
                self.assertEqual((display.aircraft_type, display.registration), ('E75L', 'N123AB'))
                self.assertIsNone(resolver._database.get_aircraft(aircraft.hex_id))

                resolver._database.put_aircraft(aircraft.hex_id, None, 'N456CD')
                display = cache_aircraft_metadata(aircraft, metadata, resolver)
                self.assertEqual((display.aircraft_type, display.registration), ('C172', 'N456CD'))

                resolver._database.put_aircraft(aircraft.hex_id, 'B738', 'N456CD')
                display = cache_aircraft_metadata(aircraft, metadata, resolver)
                self.assertEqual((display.aircraft_type, display.registration), ('B738', 'N456CD'))

    def test_missing_archive_and_non_icao_addresses_have_no_reference(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'missing.zip'
            with patch('feederboard.core.aircraft_reference.AIRCRAFT_DATABASE', path):
                self.assertIsNone(reference_aircraft('A0BCDE'))
                self.assertIsNone(reference_aircraft('~A0BCDE'))
