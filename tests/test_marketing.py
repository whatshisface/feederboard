import json
from contextlib import closing
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from feederboard.marketing import (
    CACHE_VERSION, AirportCodeResolver, CacheDatabase, MarketingCarrierResolver,
    marketed_icao_from_response, metadata_from_flightradar_response, metadata_from_response,
)
from feederboard.models import FlightMetadata


class MarketingTests(unittest.TestCase):
    def test_uses_marketing_ident_over_operating_callsign(self):
        payload = {"flights": [{"ident_icao": "UAL1234", "actual_ident_icao": "SKW1234"}]}
        self.assertEqual(marketed_icao_from_response(payload), "UAL")

    def test_uses_a_major_codeshare_when_primary_is_regional(self):
        payload = {"flights": [{"ident_icao": "RPA1234", "codeshares": [{"ident_icao": "DAL4567"}]}]}
        self.assertEqual(marketed_icao_from_response(payload), "DAL")

    def test_keeps_nonregional_primary_carrier_instead_of_its_codeshare(self):
        payload = {"flights": [{"ident_icao": "VIR21K", "codeshares": [{"ident_icao": "DAL5975"}]}]}
        self.assertEqual(metadata_from_response(payload, "VIR").marketing_icao, "VIR")

    def test_accepts_primary_carriers_outside_the_old_major_allowlist(self):
        payload = {"flights": [{"ident_icao": "BAW293"}]}
        self.assertEqual(metadata_from_response(payload, "BAW").marketing_icao, "BAW")

    def test_preserves_fixed_regional_fallback_without_a_codeshare(self):
        mappings = {
            "ENY": "AAL", "PDT": "AAL", "JIA": "AAL",
            "EDV": "DAL", "ASH": "UAL",
        }
        for operating, marketing in mappings.items():
            with self.subTest(operating=operating):
                payload = {"flights": [{"ident_icao": f"{operating}1234"}]}
                metadata = metadata_from_response(payload, marketing, operating)
                self.assertEqual(metadata.marketing_icao, marketing)

    def test_falls_back_without_an_api_key(self):
        resolver = MarketingCarrierResolver(
            None, cache_database_path=":memory:",
            legacy_metadata_path=None, legacy_airport_path=None,
        )
        self.assertEqual(resolver.resolve("SKW123", "SKW").marketing_icao, "SKW")
        resolver.close()

    def test_extracts_flight_summary_light_metadata(self):
        payload = {"data": [{
            "callsign": "RPA4583", "operating_as": "RPA", "painted_as": "AAL",
            "orig_icao": "KDCA", "dest_icao": "KLGA", "type": "E75L",
        }]}
        self.assertEqual(
            metadata_from_flightradar_response(payload, "RPA"),
            FlightMetadata("AAL", "KDCA", "KLGA", "E75L"),
        )

    def test_uses_flightradar_flight_summary_light_as_primary(self):
        payload = {"data": [{
            "callsign": "RPA4583", "operating_as": "RPA", "painted_as": "AAL",
            "orig_icao": "KDCA", "dest_icao": "KLGA", "type": "E75L",
        }]}
        responses = [
            StringIO(json.dumps(payload)),
            StringIO(json.dumps({"icao": "KDCA", "iata": "DCA", "name": "Reagan National"})),
            StringIO(json.dumps({"icao": "KLGA", "iata": "LGA", "name": "LaGuardia"})),
        ]
        with TemporaryDirectory() as directory:
            resolver = MarketingCarrierResolver(
                "fr24-token", "flightaware-key", str(Path(directory) / "cache.sqlite3"),
                legacy_metadata_path=None, legacy_airport_path=None,
            )
            with patch("feederboard.marketing.urlopen", side_effect=responses) as open_url:
                metadata = resolver.resolve("RPA4583", "RPA")
            resolver.close()

        self.assertEqual(metadata, FlightMetadata("AAL", "DCA", "LGA", "E75L"))
        self.assertEqual(open_url.call_count, 3)
        request = open_url.call_args_list[0].args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.path, "/api/flight-summary/light")
        self.assertEqual(parse_qs(parsed.query)["callsigns"], ["RPA4583"])
        self.assertEqual(parse_qs(parsed.query)["limit"], ["1"])
        self.assertEqual(request.get_header("Authorization"), "Bearer fr24-token")
        self.assertEqual(request.get_header("Accept-version"), "v1")
        self.assertEqual(request.get_header("User-agent"), "FR24 API Python SDK/1.0.0")
        self.assertTrue(open_url.call_args_list[1].args[0].full_url.endswith("/api/static/airports/KDCA/light"))
        self.assertTrue(open_url.call_args_list[2].args[0].full_url.endswith("/api/static/airports/KLGA/light"))

    def test_airport_light_result_is_cached_permanently(self):
        payload = {"icao": "KDCA", "iata": "DCA", "name": "Reagan National"}
        with TemporaryDirectory() as directory:
            database = CacheDatabase(
                str(Path(directory) / "cache.sqlite3"), None, None,
            )
            resolver = AirportCodeResolver("fr24-token", database)
            with patch(
                "feederboard.marketing.urlopen",
                return_value=StringIO(json.dumps(payload)),
            ) as open_url:
                self.assertEqual(resolver.resolve("KDCA"), "DCA")
                self.assertEqual(resolver.resolve("KDCA"), "DCA")
            self.assertEqual(open_url.call_count, 1)
            database.close()

            reloaded_database = CacheDatabase(str(Path(directory) / "cache.sqlite3"), None, None)
            reloaded = AirportCodeResolver(None, reloaded_database)
            self.assertEqual(reloaded.resolve("KDCA"), "DCA")
            reloaded_database.close()

    def test_falls_back_to_flightaware_when_flightradar_has_no_match(self):
        flightaware_payload = {"flights": [{
            "ident_icao": "AAL4583", "actual_ident_icao": "RPA4583",
            "origin_iata": "DCA", "destination_iata": "LGA", "aircraft_type": "E75L",
        }]}
        responses = [StringIO('{"data": []}'), StringIO(json.dumps(flightaware_payload))]
        with TemporaryDirectory() as directory:
            resolver = MarketingCarrierResolver(
                "fr24-token", "flightaware-key", str(Path(directory) / "cache.sqlite3"),
                legacy_metadata_path=None, legacy_airport_path=None,
            )
            with patch("feederboard.marketing.urlopen", side_effect=responses) as open_url:
                metadata = resolver.resolve("RPA4583", "RPA")
            resolver.close()

        self.assertEqual(metadata, FlightMetadata("AAL", "DCA", "LGA", "E75L"))
        self.assertEqual(open_url.call_count, 2)
        self.assertIn("fr24api.flightradar24.com", open_url.call_args_list[0].args[0].full_url)
        self.assertIn("aeroapi.flightaware.com", open_url.call_args_list[1].args[0].full_url)

    def test_imports_a_valid_legacy_cache_without_an_api_key(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "marketed.json"
            database_path = Path(directory) / "cache.sqlite3"
            path.write_text(json.dumps({"RPA123": {
                "carrier": "DAL", "expires_at": time.time() + 86400,
                "version": CACHE_VERSION,
            }}))
            resolver = MarketingCarrierResolver(
                cache_database_path=str(database_path), legacy_metadata_path=str(path),
                legacy_airport_path=None,
            )
            self.assertEqual(resolver.resolve("RPA123", "RPA").marketing_icao, "DAL")
            resolver.close()
            with closing(sqlite3.connect(database_path)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT carrier FROM flight_metadata WHERE callsign = 'RPA123'"
                    ).fetchone(),
                    ("DAL",),
                )

    def test_ignores_carriers_saved_by_the_old_resolution_rules(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "marketed.json"
            path.write_text(json.dumps({
                "VIR21K": {"carrier": "DAL", "expires_at": time.time() + 86400},
            }))
            resolver = MarketingCarrierResolver(
                cache_database_path=str(Path(directory) / "cache.sqlite3"),
                legacy_metadata_path=str(path), legacy_airport_path=None,
            )
            self.assertEqual(resolver.resolve("VIR21K", "VIR").marketing_icao, "VIR")
            resolver.close()

    def test_cache_only_lookup_never_requires_an_api_key(self):
        resolver = MarketingCarrierResolver(
            None, cache_database_path=":memory:",
            legacy_metadata_path=None, legacy_airport_path=None,
        )
        self.assertEqual(resolver.cached_or_fallback("RPA123", "RPA").marketing_icao, "RPA")
        resolver.close()

    def test_sqlite_database_has_a_table_for_each_cache_type(self):
        with TemporaryDirectory() as directory:
            database = CacheDatabase(str(Path(directory) / "cache.sqlite3"), None, None)
            database.close()
            with closing(sqlite3.connect(Path(directory) / "cache.sqlite3")) as connection:
                tables = {
                    row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
            self.assertTrue({"flight_metadata", "airport_codes"} <= tables)

    def test_extracts_route_and_aircraft_from_the_same_response(self):
        payload = {"flights": [{
            "ident_icao": "UAL1234", "origin_iata": "IAD", "destination_icao": "KORD",
            "aircraft_type": "B38M",
        }]}
        self.assertEqual(metadata_from_response(payload, "SKW"), FlightMetadata("UAL", "IAD", "KORD", "B38M"))
