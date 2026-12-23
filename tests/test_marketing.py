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

from feederboard.core.marketing import (
    CACHE_VERSION, AirportCodeResolver, CacheDatabase, MarketingCarrierResolver,
    marketed_icao_from_response, metadata_from_flightradar_response, metadata_from_response,
)
from feederboard.core.models import FlightMetadata


class MarketingTests(unittest.TestCase):
    def setUp(self):
        # Free account verification is separate from paid flight endpoint mocks.
        usage = patch('feederboard.core.flightaware_usage.urlopen',
                      side_effect=lambda *_args, **_kwargs: StringIO('{"total_cost": 0}'))
        usage.start()
        self.addCleanup(usage.stop)

    def test_uses_marketing_ident_over_operating_callsign(self):
        payload = {"flights": [{"ident_icao": "UAL1234", "actual_ident_icao": "SKW1234"}]}
        self.assertEqual(marketed_icao_from_response(payload), "UAL")

    def test_provider_routes_ignore_coordinates_and_keep_airport_codes(self):
        location = 'L 40.00000 -120.00000'
        flightaware = metadata_from_response({'flights': [{
            'origin_iata': location, 'origin': {'code': location},
            'destination': {'code_iata': location, 'code_icao': 'kdca'},
        }]}, 'AAL')
        fr24 = metadata_from_flightradar_response({'data': [{
            'orig_icao': location, 'origin_icao': 'KJFK',
            'dest_icao_actual': location, 'dest_icao': 'KPHL',
        }]}, 'AAL')
        self.assertEqual((flightaware.origin, flightaware.destination), (None, 'KDCA'))
        self.assertEqual((fr24.origin, fr24.destination), ('KJFK', 'KPHL'))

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

    def test_disabled_providers_never_make_api_requests(self):
        resolver = MarketingCarrierResolver(
            "fr24-token", "flightaware-key", cache_database_path=":memory:",
            legacy_metadata_path=None, legacy_airport_path=None,
            flightradar_enabled=False, flightaware_enabled=False,
        )
        with patch("feederboard.core.providers.urlopen") as open_url:
            metadata = resolver.resolve("AAL100", "AAL")
        resolver.close()

        self.assertEqual(metadata, FlightMetadata("AAL"))
        open_url.assert_not_called()

    def test_disabling_flightradar_also_disables_airports_light(self):
        flightaware_payload = {"flights": [{
            "ident_icao": "AAL100", "origin_icao": "KDCA",
            "destination_icao": "KLGA", "aircraft_type": "B38M",
        }]}
        resolver = MarketingCarrierResolver(
            "fr24-token", "flightaware-key", cache_database_path=":memory:",
            legacy_metadata_path=None, legacy_airport_path=None,
            flightradar_enabled=False,
        )
        with patch(
            "feederboard.core.providers.urlopen",
            return_value=StringIO(json.dumps(flightaware_payload)),
        ) as open_url:
            metadata = resolver.resolve("AAL100", "AAL")
        resolver.close()

        self.assertEqual(metadata.origin, "DCA")
        self.assertEqual(metadata.destination, "LGA")
        self.assertEqual(open_url.call_count, 1)
        self.assertIn("aeroapi.flightaware.com", open_url.call_args.args[0].full_url)

    def test_extracts_flight_summary_light_metadata(self):
        payload = {"data": [{
            "callsign": "RPA4583", "operating_as": "RPA", "painted_as": "AAL",
            "orig_icao": "KDCA", "dest_icao": "KLGA", "type": "E75L",
            "reg": "N12345",
        }]}
        self.assertEqual(
            metadata_from_flightradar_response(payload, "RPA"),
            FlightMetadata("AAL", "KDCA", "KLGA", "E75L", "N12345", identity_basis='provider_carrier'),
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
            with patch("feederboard.core.providers.urlopen", side_effect=responses) as open_url:
                metadata = resolver.resolve("RPA4583", "RPA")
            resolver.close()

        self.assertEqual(metadata, FlightMetadata("AAL", "DCA", "LGA", "E75L", identity_basis='provider_carrier'))
        self.assertEqual(open_url.call_count, 1)
        request = open_url.call_args_list[0].args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.path, "/api/flight-summary/light")
        self.assertEqual(parse_qs(parsed.query)["callsigns"], ["RPA4583"])
        self.assertEqual(parse_qs(parsed.query)["limit"], ["1"])
        self.assertEqual(request.get_header("Authorization"), "Bearer fr24-token")
        self.assertEqual(request.get_header("Accept-version"), "v1")
        self.assertEqual(request.get_header("User-agent"), "FR24 API Python SDK/1.0.0")

    def test_airport_light_result_is_cached_permanently(self):
        payload = {"icao": "KDCA", "iata": "DCA", "name": "Reagan National"}
        with TemporaryDirectory() as directory:
            database = CacheDatabase(
                str(Path(directory) / "cache.sqlite3"), None, None,
            )
            resolver = AirportCodeResolver("fr24-token", database)
            with patch(
                "feederboard.core.providers.urlopen",
                return_value=StringIO(json.dumps(payload)),
            ) as open_url:
                self.assertEqual(resolver.refresh("KDCA"), "DCA")
                self.assertEqual(resolver.resolve("KDCA"), "DCA")
            self.assertEqual(open_url.call_count, 1)
            self.assertEqual(
                database.get_airport_metadata("KDCA"),
                ("DCA", "Reagan National"),
            )
            database.close()

            reloaded_database = CacheDatabase(str(Path(directory) / "cache.sqlite3"), None, None)
            reloaded = AirportCodeResolver(None, reloaded_database)
            self.assertEqual(reloaded.resolve("KDCA"), "DCA")
            reloaded_database.close()

    def test_cache_only_flight_lookup_reuses_permanent_airport_mapping(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.sqlite3"
            database = CacheDatabase(str(path), None, None)
            database.put_airport("KLNP", "LNP")
            database.put_flight(
                "N152TA", FlightMetadata("", "KLNP", "KIAD"),
                time.time() + 60,
            )
            database.close()
            resolver = MarketingCarrierResolver(
                cache_database_path=str(path),
                legacy_metadata_path=None, legacy_airport_path=None,
            )

            metadata = resolver.cached_or_fallback("N152TA", "")
            resolver.close()

        self.assertEqual(metadata.origin, "LNP")
        self.assertEqual(metadata.destination, "IAD")

    def test_enrichment_repairs_icao_routes_in_cached_flight_metadata(self):
        airport_payload = {
            "icao": "KLNP", "iata": "LNP", "name": "Lonesome Pine Airport",
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.sqlite3"
            database = CacheDatabase(str(path), None, None)
            database.put_flight(
                "N152TA", FlightMetadata("", "KLNP", "IAD"),
                time.time() + 60,
            )
            database.close()
            resolver = MarketingCarrierResolver(
                "fr24-token", cache_database_path=str(path),
                legacy_metadata_path=None, legacy_airport_path=None,
            )
            with patch(
                "feederboard.core.providers.urlopen",
                return_value=StringIO(json.dumps(airport_payload)),
            ) as open_url:
                metadata = resolver.resolve("N152TA", "")
            resolver.close()

            database = CacheDatabase(str(path), None, None)
            saved = database.get_flight("N152TA")
            database.close()

        self.assertEqual(metadata.origin, "LNP")
        self.assertEqual(saved.origin, "LNP")
        self.assertEqual(open_url.call_count, 0)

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
            with patch("feederboard.core.providers.urlopen", side_effect=responses) as open_url:
                metadata = resolver.resolve("RPA4583", "RPA")
            resolver.close()

        self.assertEqual(metadata, FlightMetadata("AAL", "DCA", "LGA", "E75L",
                                                  marketed_ident='AAL4583', identity_basis='provider_ident'))
        self.assertEqual(open_url.call_count, 2)
        self.assertIn("fr24api.flightradar24.com", open_url.call_args_list[0].args[0].full_url)
        self.assertIn("aeroapi.flightaware.com", open_url.call_args_list[1].args[0].full_url)

    def test_converts_flightaware_icao_route_after_fallback(self):
        flightaware_payload = {"flights": [{
            "ident_icao": "N152TA", "origin_icao": "KLNP",
            "destination_iata": "IAD",
        }]}
        responses = [
            StringIO('{"data": []}'),
            StringIO(json.dumps(flightaware_payload)),
            StringIO(json.dumps({"icao": "KLNP", "iata": "LNP"})),
        ]
        with TemporaryDirectory() as directory:
            resolver = MarketingCarrierResolver(
                "fr24-token", "flightaware-key",
                str(Path(directory) / "cache.sqlite3"),
                legacy_metadata_path=None, legacy_airport_path=None,
            )
            with patch("feederboard.core.providers.urlopen", side_effect=responses):
                metadata = resolver.resolve("N152TA", "")
            resolver.close()

        self.assertEqual(metadata.origin, "LNP")
        self.assertEqual(metadata.destination, "IAD")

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
            self.assertTrue({
                "flight_metadata", "airport_metadata", "aircraft_metadata",
            } <= tables)

    def test_migrates_airport_codes_table_to_airport_metadata(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.sqlite3"
            with closing(sqlite3.connect(path)) as connection:
                connection.execute(
                    "CREATE TABLE airport_codes (icao TEXT PRIMARY KEY, iata TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO airport_codes (icao, iata) VALUES ('KDCA', 'DCA')"
                )
                connection.commit()

            database = CacheDatabase(str(path), None, None)
            self.assertEqual(database.get_airport_metadata("KDCA"), ("DCA", None))
            database.close()
            with closing(sqlite3.connect(path)) as connection:
                tables = {
                    row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }

        self.assertIn("airport_metadata", tables)
        self.assertNotIn("airport_codes", tables)

    def test_airport_name_backfill_only_calls_missing_rows(self):
        database = CacheDatabase(":memory:", None, None)
        database.put_airport("KDCA", "DCA")
        database.put_airport("KLGA", "LGA", "LaGuardia")
        resolver = AirportCodeResolver("fr24-token", database)
        with patch(
            "feederboard.core.providers.urlopen",
            return_value=StringIO(json.dumps({
                "icao": "KDCA", "iata": "DCA", "name": "Reagan National",
            })),
        ) as open_url:
            attempted, saved = resolver.backfill_missing_names()

        self.assertEqual((attempted, saved), (1, 1))
        self.assertEqual(open_url.call_count, 1)
        self.assertEqual(
            database.get_airport_metadata("KDCA"),
            ("DCA", "Reagan National"),
        )
        database.close()

    def test_aircraft_metadata_is_cached_permanently_by_icao(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.sqlite3"
            resolver = MarketingCarrierResolver(
                cache_database_path=str(path),
                legacy_metadata_path=None, legacy_airport_path=None,
            )
            learned = resolver.with_aircraft_cache(
                "A1B2C3", FlightMetadata("", aircraft_type="C25A", hex_id="A1B2C3"), "N152TA",
            )
            resolver.close()

            reloaded = MarketingCarrierResolver(
                cache_database_path=str(path),
                legacy_metadata_path=None, legacy_airport_path=None,
            )
            restored = reloaded.with_aircraft_cache(
                "A1B2C3", FlightMetadata(""),
            )
            reloaded.close()

        self.assertEqual(learned.aircraft_type, "C25A")
        self.assertEqual(restored.aircraft_type, "C25A")
        self.assertEqual(restored.registration, "N152TA")

    def test_aircraft_cache_updates_fields_without_erasing_known_values(self):
        resolver = MarketingCarrierResolver(
            cache_database_path=":memory:",
            legacy_metadata_path=None, legacy_airport_path=None,
        )
        resolver.with_aircraft_cache(
            "A1B2C3", FlightMetadata("", registration="N152TA", hex_id="A1B2C3"),
        )
        updated = resolver.with_aircraft_cache(
            "A1B2C3", FlightMetadata("", aircraft_type="C25A", hex_id="A1B2C3"),
        )
        resolver.close()

        self.assertEqual(updated.aircraft_type, "C25A")
        self.assertEqual(updated.registration, "N152TA")

    def test_migrates_existing_cache_without_flight_registration(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.sqlite3"
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("""
                    CREATE TABLE flight_metadata (
                        callsign TEXT PRIMARY KEY, carrier TEXT NOT NULL,
                        origin TEXT, destination TEXT, aircraft_type TEXT,
                        expires_at REAL NOT NULL, version INTEGER NOT NULL
                    )
                """)
            database = CacheDatabase(str(path), None, None)
            database.put_flight(
                "AAL100", FlightMetadata(
                    "AAL", "DCA", "LGA", "B38M", "N12345",
                ), time.time() + 60,
            )
            self.assertIsNone(database.get_flight("AAL100").registration)
            self.assertEqual(database.get_flight("AAL100").aircraft_type, "B38M")
            database.close()

    def test_extracts_route_and_aircraft_from_the_same_response(self):
        payload = {"flights": [{
            "ident_icao": "UAL1234", "origin_iata": "IAD", "destination_icao": "KORD",
            "aircraft_type": "B38M",
        }]}
        self.assertEqual(metadata_from_response(payload, "SKW"), FlightMetadata("UAL", "IAD", "KORD", "B38M",
                                                                              marketed_ident='UAL1234', identity_basis='provider_ident'))
