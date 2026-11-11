import unittest
from feederboard.screen.scenes import ScreenRotation


class ScreenRotationTests(unittest.TestCase):
    def test_map_list_then_next_zoom_and_wrap(self):
        rotation = ScreenRotation()
        args = (30, 20, (5, 3, 1), 250)
        snapshots = [rotation.update(t, *args) for t in (100, 129, 130, 149, 150, 200, 250)]
        self.assertEqual([s['mode'] for s in snapshots], ['map', 'map', 'list', 'list', 'map', 'map', 'map'])
        self.assertEqual([snapshots[n]['radius_miles'] for n in (0, 4, 5, 6)], [50, 250/3, 250, 50])
        self.assertEqual(rotation.update(800, *args)['zoom'], 1)
        phase=rotation.update(835, *args)
        self.assertEqual(phase['mode'], 'list')
        self.assertEqual(phase['duration_seconds'], 20)
        self.assertEqual(phase['elapsed_seconds'], 5)

    def test_zero_duration_and_fixed_modes(self):
        for map_seconds, list_seconds, expected in ((0, 20, 'list'), (20, 0, 'map'), (0, 0, 'off')):
            with self.subTest(expected=expected):
                self.assertEqual(ScreenRotation().update(0, map_seconds, list_seconds, (1, 2), 100)['mode'], expected)
        rotation = ScreenRotation()
        self.assertEqual(rotation.update(0, 20, 20, (2, 3), 100, 'map')['radius_miles'], 50)
        self.assertEqual(rotation.update(100, 20, 20, (2, 3), 100, 'map')['radius_miles'], 50)
        self.assertEqual(rotation.update(120, 20, 20, (2, 3), 100, 'list')['mode'], 'list')
