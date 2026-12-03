import unittest
from dataclasses import asdict
from feederboard.screen.scenes import ScreenRotation


class ScreenRotationTests(unittest.TestCase):
    def test_mode_previews_match_navigation_without_mutating_rotation(self):
        rotation = ScreenRotation()
        args = (20, 20, (1, 2, 4), 200)
        rotation.update(100, *args)
        rotation.choose(110, 'list', 1, *args)
        rotation.update(111, *args)
        before = asdict(rotation)
        neighbors = rotation.neighbors(111, *args)
        self.assertEqual(asdict(rotation), before)
        self.assertEqual(neighbors['next']['radius_miles'], 100)
        self.assertEqual(neighbors['previous']['radius_miles'], 200)
        for name, direction in (('next', 1), ('previous', -1)):
            copy = ScreenRotation(**before)
            copy.choose(111, 'map', direction, *args)
            self.assertEqual(neighbors[name], copy.update(111, *args))

    def test_manual_modes_advance_and_reverse_zoom_cycle(self):
        rotation = ScreenRotation()
        args = (20, 20, (1, 2, 4), 200)
        rotation.update(100, *args)
        rotation.choose(105, 'list', 1, *args)
        self.assertEqual(rotation.update(106, *args)['mode'], 'list')
        rotation.choose(110, 'map', 1, *args)
        self.assertEqual(rotation.update(111, *args)['radius_miles'], 100)
        rotation.choose(115, 'list', -1, *args)
        previous = rotation.update(116, *args)
        self.assertEqual((previous['mode'], previous['visit']), ('list', 0))
        rotation.choose(120, 'map', -1, *args)
        self.assertEqual(rotation.update(121, *args)['radius_miles'], 200)

    def test_previous_from_first_mode_wraps_and_manual_phase_resumes_after_hold(self):
        rotation = ScreenRotation()
        args = (20, 20, (1, 2, 4), 200)
        rotation.update(100, *args)
        rotation.choose(105, 'list', -1, *args)
        self.assertEqual(rotation.update(164, *args)['visit'], 2)
        self.assertEqual(rotation.update(184, *args)['mode'], 'list')
        self.assertEqual(rotation.update(185, *args)['radius_miles'], 200)

    def test_manual_mode_temporarily_overrides_fixed_view_and_skips_disabled_views(self):
        rotation = ScreenRotation()
        args = (20, 20, (1, 2), 200, 'map')
        rotation.update(100, *args)
        rotation.choose(110, 'list', 1, *args)
        self.assertEqual(rotation.update(169, *args)['mode'], 'list')
        self.assertEqual(rotation.update(170, *args)['mode'], 'map')
        rotation.choose(180, 'list', 1, 20, 0, (1, 2), 200)
        self.assertEqual(rotation.update(181, 20, 0, (1, 2), 200)['mode'], 'map')

    def test_touch_pauses_elapsed_time_then_resumes_without_skipping_visits(self):
        rotation = ScreenRotation()
        args = (30, 20, (5, 3, 1), 250)
        rotation.update(100, *args)
        rotation.pause(125)
        self.assertEqual(rotation.update(180, *args)['radius_miles'], 50)
        self.assertEqual(rotation.update(185, *args)['pause_remaining_seconds'], 0)
        self.assertEqual(rotation.update(189, *args)['mode'], 'map')
        self.assertEqual(rotation.update(190, *args)['mode'], 'list')
        self.assertEqual(rotation.update(210, *args)['radius_miles'], 250/3)

    def test_repeated_touch_extends_pause_and_large_clock_steps_preserve_phase(self):
        rotation = ScreenRotation()
        args = (20, 20, (1, 2), 100)
        rotation.update(100, *args)
        rotation.pause(130)
        rotation.update(140, *args)
        rotation.pause(175)
        frozen = rotation.update(234, *args)
        self.assertEqual((frozen['mode'], frozen['elapsed_seconds']), ('list', 10))
        self.assertEqual(frozen['pause_remaining_seconds'], 1)
        self.assertEqual(rotation.update(244, *args)['mode'], 'list')
        self.assertEqual(rotation.update(245, *args)['radius_miles'], 50)

    def test_input_received_just_before_snapshot_does_not_rewind_clock(self):
        rotation = ScreenRotation()
        args = (20, 20, (1, 2), 100)
        rotation.update(100, *args)
        rotation.update(110, *args)
        rotation.pause(109)
        self.assertEqual(rotation.last_update, 110)
        self.assertEqual(rotation.update(178, *args)['mode'], 'map')
        self.assertEqual(rotation.update(179, *args)['mode'], 'list')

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
