import unittest
from unittest.mock import Mock

from feederboard.app import FlightRotation, build_overview_aircraft
from feederboard.display import AIRLINES
from feederboard.models import Aircraft, FlightMetadata, utcnow
from feederboard.tracker import AircraftTracker


class FlightRotationTests(unittest.TestCase):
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


class OverviewAircraftTests(unittest.TestCase):
    def test_cache_miss_uses_operating_carrier_without_resolving_marketing(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft("ABC123", utcnow(), callsign="ENY1234"))
        marketing = Mock()
        marketing.cached_or_fallback.side_effect = (
            lambda callsign, fallback: FlightMetadata(fallback)
        )

        overview = build_overview_aircraft(tracker, marketing)

        marketing.cached_or_fallback.assert_called_once_with("ENY1234", "ENY")
        marketing.resolve.assert_not_called()
        self.assertEqual(overview[0][1], AIRLINES["ENY"].primary)

    def test_cached_marketing_carrier_controls_map_color(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft("ABC123", utcnow(), callsign="ENY1234"))
        marketing = Mock()
        marketing.cached_or_fallback.return_value = FlightMetadata("AAL")

        overview = build_overview_aircraft(tracker, marketing)

        self.assertEqual(overview[0][1], AIRLINES["AAL"].primary)
        marketing.resolve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
