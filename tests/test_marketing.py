import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from feederboard.marketing import MarketingCarrierResolver, marketed_icao_from_response, metadata_from_response
from feederboard.models import FlightMetadata


class MarketingTests(unittest.TestCase):
    def test_uses_marketing_ident_over_operating_callsign(self):
        payload = {"flights": [{"ident_icao": "UAL1234", "actual_ident_icao": "SKW1234"}]}
        self.assertEqual(marketed_icao_from_response(payload), "UAL")

    def test_uses_a_major_codeshare_when_primary_is_regional(self):
        payload = {"flights": [{"ident_icao": "RPA1234", "codeshares": [{"ident_icao": "DAL4567"}]}]}
        self.assertEqual(marketed_icao_from_response(payload), "DAL")

    def test_falls_back_without_an_api_key(self):
        self.assertEqual(MarketingCarrierResolver(None).resolve("SKW123", "SKW").marketing_icao, "SKW")

    def test_uses_a_valid_disk_cache_without_an_api_key(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "marketed.json"
            path.write_text(json.dumps({"RPA123": {"carrier": "DAL", "expires_at": time.time() + 86400}}))
            resolver = MarketingCarrierResolver(None, str(path))
            self.assertEqual(resolver.resolve("RPA123", "RPA").marketing_icao, "DAL")

    def test_cache_only_lookup_never_requires_an_api_key(self):
        self.assertEqual(MarketingCarrierResolver(None).cached_or_fallback("RPA123", "RPA").marketing_icao, "RPA")

    def test_extracts_route_and_aircraft_from_the_same_response(self):
        payload = {"flights": [{
            "ident_icao": "UAL1234", "origin_iata": "IAD", "destination_icao": "KORD",
            "aircraft_type": "B38M",
        }]}
        self.assertEqual(metadata_from_response(payload, "SKW"), FlightMetadata("UAL", "IAD", "KORD", "B38M"))
