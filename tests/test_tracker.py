import unittest

from feederboard.models import Aircraft, utcnow
from feederboard.tracker import AircraftTracker, bearing_deg, distance_nm


class TrackerTests(unittest.TestCase):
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
