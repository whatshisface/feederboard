from feederboard.core.receiver import EmptyFeedReconnect
from feederboard.core.enrichment import MetadataLoader
import unittest
import time
from unittest.mock import Mock

from feederboard.led.app import (
    FlightListSnapshot, FlightRotation,
    OverviewZoomRotation, SceneRotation, build_nearby_flights,
    build_overview_aircraft, build_parser, cache_aircraft_metadata,
)
from feederboard.led.display import AIRLINES
from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.core.tracker import AircraftTracker
from feederboard.core.config import AppConfig
from feederboard.core.selection import FilteredTracker


class FlightRotationTests(unittest.TestCase):
    def test_local_details_only_outweigh_small_distances_and_prefetch_is_stable(self):
        tracker = AircraftTracker()
        for i, (call, lat) in enumerate([(None, .01), ('N1DS', .1), ('AAL123', .11), ('DAL123', .25)]):
            tracker.update(Aircraft(f'ABC00{i}', utcnow(), callsign=call, latitude=lat, longitude=0))
        selected = FilteredTracker(tracker, AppConfig())
        def cached(aircraft):
            if aircraft.callsign in ('AAL123', 'DAL123'):
                return FlightMetadata(aircraft.callsign[:3], 'DCA', 'JFK', 'B738')
            return FlightMetadata('')
        metadata = Mock(side_effect=cached)
        rotation = FlightRotation(metadata_for=metadata)
        chosen, distance = rotation.choose(selected, 0, 0, 2, 10, now=0)
        self.assertEqual(chosen.callsign, 'AAL123')
        self.assertAlmostEqual(distance, 6.6, delta=.05)
        self.assertEqual(rotation.next_aircraft(selected).callsign, 'N1DS')
        self.assertEqual(rotation.choose(selected, 0, 0, 2, 10, now=1)[0], chosen)
        self.assertEqual(metadata.call_count, 3)
        self.assertEqual(rotation.choose(selected, 0, 0, 2, 10, now=10)[0].callsign, 'N1DS')

    def test_single_rotation_uses_cached_registration_or_falls_back_to_hex(self):
        tracker = AircraftTracker()
        for i in range(2):
            tracker.update(Aircraft(f'ABC00{i}', utcnow(), latitude=.01 + i, longitude=0))
        selected = FilteredTracker(tracker, AppConfig())
        rotation = FlightRotation(metadata_for=lambda a: FlightMetadata(''))
        self.assertEqual(rotation.choose(selected, 0, 0, 1, 10, 0)[0].hex_id, 'ABC000')
        rotation.metadata_for = lambda a: FlightMetadata('', registration='N1DS' if a.hex_id == 'ABC001' else None)
        self.assertEqual(rotation.choose(selected, 0, 0, 2, 10, 10)[0].hex_id, 'ABC001')
        self.assertEqual(rotation.choose(selected, 0, 0, 2, 10, 20)[0].hex_id, 'ABC001')

    def test_priority_hex_flights_can_exceed_the_single_rotation_limit(self):
        tracker = AircraftTracker()
        for i, call in enumerate(['AAL123', None, None]):
            tracker.update(Aircraft(f'ABC00{i}', utcnow(), callsign=call, latitude=.01+i, longitude=0))
        selected = FilteredTracker(tracker, AppConfig(priority_flights=('ABC001', 'ABC002')))
        rotation = FlightRotation(metadata_for=lambda a: FlightMetadata(''))
        self.assertEqual(rotation.choose(selected, 0, 0, 1, 10, 0)[0].hex_id, 'ABC001')
        self.assertEqual(rotation.choose(selected, 0, 0, 1, 10, 10)[0].hex_id, 'ABC002')

    def test_keeps_current_flight_for_full_dwell_and_refreshes_its_data(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft("FIRST", utcnow(), latitude=0.1, longitude=0.1, altitude_ft=1000))
        rotation = FlightRotation()

        first, _ = rotation.choose(tracker, 0, 0, 1, 10, now=0)
        self.assertEqual(first.hex_id, "FIRST")

        tracker.update(Aircraft("CLOSER", utcnow(), latitude=0.01, longitude=0.01))
        tracker.update(Aircraft("FIRST", utcnow(), altitude_ft=2000))
        during_dwell, _ = rotation.choose(tracker, 0, 0, 1, 10, now=5)
        self.assertEqual(during_dwell.hex_id, "FIRST")
        self.assertEqual(during_dwell.altitude_ft, 2000)
        self.assertTrue(rotation.is_dwelling(now=5))

        after_dwell, _ = rotation.choose(tracker, 0, 0, 1, 10, now=10)
        self.assertEqual(after_dwell.hex_id, "CLOSER")

    def test_peeks_at_next_flight_without_advancing_rotation(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft(
            "FIRST", utcnow(), callsign="AAL100",
            latitude=0.01, longitude=0.01,
        ))
        tracker.update(Aircraft(
            "SECOND", utcnow(), callsign="DAL200",
            latitude=0.02, longitude=0.02,
        ))
        rotation = FlightRotation()

        current, _ = rotation.choose(tracker, 0, 0, 2, 10, now=0)
        next_aircraft = rotation.next_aircraft(tracker)
        after_dwell, _ = rotation.choose(tracker, 0, 0, 2, 10, now=10)

        self.assertEqual(current.hex_id, "FIRST")
        self.assertEqual(next_aircraft.hex_id, "SECOND")
        self.assertEqual(after_dwell.hex_id, "SECOND")


class EmptyFeedReconnectTests(unittest.TestCase):
    def test_does_not_reconnect_before_first_aircraft_is_seen(self):
        policy = EmptyFeedReconnect()

        self.assertFalse(policy.update(False, now=0))
        self.assertFalse(policy.update(False, now=600))
        self.assertIsNone(policy.next_retry)

    def test_reconnects_immediately_then_every_sixty_seconds_while_empty(self):
        policy = EmptyFeedReconnect()

        self.assertFalse(policy.update(True, now=10))
        self.assertTrue(policy.update(False, now=20))
        self.assertEqual(policy.next_retry, 80)
        self.assertFalse(policy.update(False, now=79.9))
        self.assertTrue(policy.update(False, now=80))
        self.assertEqual(policy.next_retry, 140)

    def test_aircraft_return_resets_empty_retry_schedule(self):
        policy = EmptyFeedReconnect()
        policy.update(True, now=0)
        policy.update(False, now=10)

        self.assertFalse(policy.update(True, now=20))
        self.assertIsNone(policy.next_retry)
        self.assertTrue(policy.update(False, now=21))
        self.assertEqual(policy.next_retry, 81)

    def test_limits_wait_to_the_next_retry(self):
        policy = EmptyFeedReconnect()
        policy.update(True, now=0)
        policy.update(False, now=10)

        self.assertEqual(policy.limit_deadline(100), 70)
        self.assertEqual(policy.limit_deadline(50), 50)


class ConfigurationTests(unittest.TestCase):
    def test_cli_applies_defaults_config_and_overrides(self):
        cases = (
            ("defaults", {}, [], dict(flightradar_enabled=True, flightaware_enabled=True,
                                      list_api_lookups=False, map_zoom_levels=(1.0, 2.0, 3.0))),
            ("enable one provider", dict(flightradar_enabled=False, flightaware_enabled=False),
             ["--flightaware-enabled"], dict(flightradar_enabled=False, flightaware_enabled=True)),
            ("configured list lookups", dict(list_api_lookups=True), [], dict(list_api_lookups=True)),
            ("disable list lookups", dict(list_api_lookups=True), ["--no-list-api-lookups"],
             dict(list_api_lookups=False)),
            ("custom zoom levels", {}, ["--map-zoom-levels", "1,2.5,4"], dict(map_zoom_levels=(1.0, 2.5, 4.0))),
        )
        for case, config, argv, expected in cases:
            with self.subTest(case=case):
                options = vars(build_parser(config).parse_args(argv))
                self.assertEqual({key: options[key] for key in expected}, expected)


class OverviewZoomTests(unittest.TestCase):
    def test_cycles_zoom_levels_and_scales_radius(self):
        zooms = OverviewZoomRotation((1, 2, 3))

        self.assertEqual(zooms.next(240), (1, 240))
        self.assertEqual(zooms.next(240), (2, 120))
        self.assertEqual(zooms.next(240), (3, 80))
        self.assertEqual(zooms.next(240), (1, 240))


class OverviewAircraftTests(unittest.TestCase):
    def test_overview_color_uses_cached_marketing_or_operating_carrier(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft("ABC123", utcnow(), callsign="ENY1234"))
        resolver = MarketingCarrierResolver(cache_database_path=":memory:",
                                            legacy_metadata_path=None, legacy_airport_path=None)
        self.addCleanup(resolver.close)
        for case, metadata, expected_carrier in (
            ("cache miss", None, "ENY"),
            ("cached marketing carrier", FlightMetadata("UAL"), "UAL"),
        ):
            with self.subTest(case=case):
                if metadata is not None:
                    resolver._database.put_flight("ENY1234", metadata, time.time() + 60)
                overview = build_overview_aircraft(tracker, resolver)
                self.assertEqual(overview[0][1], AIRLINES[expected_carrier].accent)
                self.assertEqual(resolver.usage(), [])


class SceneTimingTests(unittest.TestCase):
    def test_full_single_map_list_cycle_with_exact_boundaries(self):
        scenes = SceneRotation()
        for now, expected in [(100, 'single'), (159, 'single'), (160, 'map'),
                              (179, 'map'), (180, 'list'), (194, 'list'),
                              (195, 'single'), (255, 'map')]:
            self.assertEqual(scenes.update(now, 60, 20, 15), expected)
        self.assertEqual(scenes.deadline, 275)

    def test_zero_durations_skip_phases_immediately(self):
        cases = [(0, 20, 15, 'map', 20, 'list'), (60, 0, 15, 'single', 60, 'list'),
                 (60, 20, 0, 'single', 60, 'map'), (0, 0, 15, 'list', 15, 'list'),
                 (60, 0, 0, 'single', 60, 'single'), (0, 20, 0, 'map', 20, 'map')]
        for single, map_time, listing, first, boundary, second in cases:
            with self.subTest(durations=(single, map_time, listing)):
                scenes = SceneRotation()
                self.assertEqual(scenes.update(0, single, map_time, listing), first)
                self.assertEqual(scenes.update(boundary, single, map_time, listing), second)
                self.assertEqual(scenes.started_at, boundary)

    def test_delayed_frames_do_not_extend_cycle(self):
        scenes = SceneRotation()
        scenes.update(0, 60, 20, 20)
        self.assertEqual(scenes.update(1081, 60, 20, 20), 'list')
        self.assertEqual(scenes.deadline, 1100)

    def test_fixed_scene_cannot_enable_zero_duration_phase(self):
        self.assertEqual(SceneRotation().update(0, 60, 20, 20, 'map'), 'map')
        self.assertEqual(SceneRotation().update(0, 0, 20, 20, 'single'), 'map')


class NearbyFlightTests(unittest.TestCase):
    def test_aircraft_cache_learns_transmitted_n_number_without_lookup(self):
        aircraft = Aircraft("ABC123", utcnow(), callsign="N152TA")
        marketing = Mock()
        marketing.with_aircraft_cache.return_value = FlightMetadata(
            "", aircraft_type="C25A", registration="N152TA",
        )

        result = cache_aircraft_metadata(
            aircraft, FlightMetadata("", aircraft_type="C25A"), marketing,
        )

        marketing.with_aircraft_cache.assert_called_once_with(
            "ABC123", FlightMetadata("", aircraft_type="C25A"), "N152TA",
        )
        marketing.resolve.assert_not_called()
        self.assertEqual(result.registration, "N152TA")

    def test_uses_closest_order_and_cached_metadata_without_api_calls(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft(
            "FAR123", utcnow(), callsign="AAL200",
            latitude=0.2, longitude=0.2,
        ))
        tracker.update(Aircraft(
            "NEAR12", utcnow(), callsign="AAL100",
            latitude=0.01, longitude=0.01,
        ))
        marketing = Mock()
        marketing.cached_or_fallback.side_effect = lambda callsign, fallback, icao: (
            FlightMetadata(fallback, "DCA", "LGA", "B38M", "N12345")
        )

        flights = build_nearby_flights(tracker, marketing, 0, 0)

        self.assertEqual([flight[0].hex_id for flight in flights], ["NEAR12", "FAR123"])
        self.assertEqual(flights[0][2].registration, "N12345")
        marketing.resolve.assert_not_called()

    def test_uses_local_marketing_mapping_as_cache_fallback(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft(
            "ABC123", utcnow(), callsign="ENY1234",
            latitude=0.01, longitude=0.01,
        ))
        marketing = Mock()
        marketing.cached_or_fallback.side_effect = (
            lambda callsign, fallback, icao: FlightMetadata(fallback)
        )

        flights = build_nearby_flights(tracker, marketing, 0, 0)

        marketing.cached_or_fallback.assert_called_once_with("ENY1234", "AAL", "ABC123")
        self.assertEqual(flights[0][2].marketing_icao, "AAL")
        marketing.resolve.assert_not_called()

    def test_background_loader_resolves_without_blocking_submitter(self):
        resolver = Mock()
        resolved = FlightMetadata("AAL", "DCA", "LGA", "E75L", "N12345")
        resolver.resolve.return_value = resolved
        resolver.with_aircraft_cache.return_value = resolved
        loader = MetadataLoader(lambda: resolver)
        try:
            loader.submit("RPA4583", "RPA", "A1B2C3")
            deadline = time.monotonic() + 1
            results = []
            while not results and time.monotonic() < deadline:
                results = loader.drain()
                if not results:
                    time.sleep(0.01)
        finally:
            loader.close()

        self.assertEqual(results, [(("RPA4583", "A1B2C3"), resolved)])
        resolver.resolve.assert_called_once_with("RPA4583", "RPA", "A1B2C3")
        resolver.with_aircraft_cache.assert_called_once_with(
            "A1B2C3", resolved, None,
        )

    def test_live_page_updates_values_without_changing_snapshot_order(self):
        tracker = AircraftTracker()
        first = Aircraft(
            "FIRST1", utcnow(), callsign="AAL100", altitude_ft=1000,
            latitude=0.01, longitude=0.01,
        )
        second = Aircraft(
            "SECOND", utcnow(), callsign="DAL200", altitude_ft=2000,
            latitude=0.02, longitude=0.02,
        )
        tracker.update(first)
        tracker.update(second)
        snapshot = FlightListSnapshot((
            (first, 1, FlightMetadata("AAL")),
            (second, 2, FlightMetadata("DAL")),
        ), started_at=0, page_seconds=5)

        tracker.update(Aircraft(
            "FIRST1", utcnow(), altitude_ft=3000,
            latitude=0.05, longitude=0.05,
        ))
        tracker.update(Aircraft(
            "SECOND", utcnow(), altitude_ft=4000,
            latitude=0.001, longitude=0.001,
        ))
        rows = snapshot.live_page(
            0, tracker, 0, 0,
            {"AAL100": FlightMetadata("AAL", "DCA", "LGA")},
        )

        self.assertEqual([row[0].hex_id for row in rows], ["FIRST1", "SECOND"])
        self.assertEqual([row[0].altitude_ft for row in rows], [3000, 4000])
        self.assertGreater(rows[0][1], rows[1][1])
        self.assertEqual(rows[0][2].origin, "DCA")

    def test_snapshot_keeps_order_and_pages_five_flights_at_a_time(self):
        flights = tuple((
            Aircraft(f"HEX{index:03d}", utcnow(), callsign=f"FLT{index}"),
            float(index), FlightMetadata("AAL"),
        ) for index in range(12))
        snapshot = FlightListSnapshot(flights, started_at=100, page_seconds=4)

        self.assertEqual([row[0].callsign for row in snapshot.page(100)], [
            "FLT0", "FLT1", "FLT2", "FLT3", "FLT4",
        ])
        self.assertEqual(snapshot.next_page_at(100), 104)
        self.assertEqual([row[0].callsign for row in snapshot.page(104)], [
            "FLT5", "FLT6", "FLT7", "FLT8", "FLT9",
        ])
        self.assertEqual([row[0].callsign for row in snapshot.page(108)], [
            "FLT7", "FLT8", "FLT9", "FLT10", "FLT11",
        ])
        self.assertIsNone(snapshot.next_page_at(108))
        self.assertEqual(snapshot.page(120), snapshot.page(108))


if __name__ == "__main__":
    unittest.main()
