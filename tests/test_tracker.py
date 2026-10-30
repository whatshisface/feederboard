import unittest
from datetime import timedelta
from unittest.mock import patch

from feederboard.core.models import Aircraft, utcnow
from feederboard.core.tracker import AircraftTracker, bearing_deg, distance_nm


class TrackerTests(unittest.TestCase):
    def test_trail_preserves_two_minutes_despite_frequent_updates(self):
        tracker = AircraftTracker(trail_points=64, trail_duration_seconds=120)
        started = utcnow()
        with patch('feederboard.core.tracker.utcnow') as clock:
            for index in range(1801):
                clock.return_value = started + timedelta(seconds=index / 10)
                tracker.update(Aircraft('ABC123', clock.return_value,
                                        latitude=index / 10000, longitude=0))
            aircraft = tracker.aircraft('ABC123')
            self.assertLessEqual(len(aircraft.trail), 64)
            self.assertAlmostEqual(aircraft.trail[-1][0], 0.18)
            self.assertAlmostEqual(aircraft.trail[0][0], 0.06)
            # Old samples expire even without another position message.
            clock.return_value = started + timedelta(seconds=190)
            self.assertGreaterEqual(tracker.aircraft('ABC123').trail[0][0], 0.07)
            clock.return_value = started + timedelta(seconds=241)
            self.assertEqual(tracker.aircraft('ABC123').trail, ())

    def test_zero_trail_points_disables_history(self):
        tracker = AircraftTracker(trail_points=0)
        tracker.update(Aircraft('ABC123', utcnow(), latitude=1, longitude=1))
        self.assertEqual(tracker.aircraft('ABC123').trail, ())

    def test_distance_at_equator(self):
        self.assertTrue(59.9 < distance_nm(0, 0, 0, 1) < 60.2)

    def test_bearing_at_equator(self):
        self.assertAlmostEqual(bearing_deg(0, 0, 0, 1), 90)
        self.assertAlmostEqual(bearing_deg(0, 0, 1, 0), 0)


    def test_orders_closest_and_merges_sparse_updates(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft("FAR", utcnow(), latitude=1, longitude=1))
        tracker.update(Aircraft("NEAR", utcnow(), callsign="N123", latitude=0.1, longitude=0.1))
        tracker.update(Aircraft("NEAR", utcnow(), altitude_ft=2000))
        items = tracker.closest(0, 0, 5)
        self.assertEqual([item[0].hex_id for item in items], ["NEAR", "FAR"])
        self.assertEqual(items[0][0].callsign, "N123")

    def test_generation_changes_when_adsb_data_arrives(self):
        tracker = AircraftTracker()
        generation = tracker.generation()
        tracker.update(Aircraft("ABC123", utcnow()))
        self.assertGreater(tracker.wait_for_change(generation, 0), generation)

    def test_identical_adsb_update_does_not_change_generation(self):
        tracker = AircraftTracker()
        tracker.update(Aircraft("ABC123", utcnow(), altitude_ft=1000, latitude=1, longitude=1))
        generation = tracker.generation()
        tracker.update(Aircraft("ABC123", utcnow(), altitude_ft=1000, latitude=1, longitude=1))
        self.assertEqual(tracker.generation(), generation)
