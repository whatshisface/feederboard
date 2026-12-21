import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from feederboard.led.display import BLACK
from feederboard.led.panel_color_test import (
    SWATCHES, build_color_test_pattern, color_test_scenes, main,
)
from test_panel import FakeMatrix


class PanelColorTestPatternTests(unittest.TestCase):
    def test_uses_one_pure_channel_for_each_labeled_swatch(self):
        pattern = build_color_test_pattern()

        self.assertEqual([item[0] for item in SWATCHES], ["RED", "BLUE", "GREEN"])
        self.assertEqual(pattern.pixels[0][10], (255, 0, 0))
        self.assertEqual(pattern.pixels[0][60], (0, 0, 255))
        self.assertEqual(pattern.pixels[0][100], (0, 255, 0))
        self.assertEqual(pattern.pixels[23][10], BLACK)
        self.assertTrue(any(pixel != BLACK for pixel in pattern.pixels[28][0:42]))
        self.assertTrue(any(pixel != BLACK for pixel in pattern.pixels[28][42:84]))
        self.assertTrue(any(pixel != BLACK for pixel in pattern.pixels[28][84:128]))

    def test_adds_full_screen_full_intensity_color_scenes(self):
        scenes = color_test_scenes()

        expected = (
            ("FULL RED", (255, 0, 0)), ("FULL BLUE", (0, 0, 255)),
            ("FULL GREEN", (0, 255, 0)), ("FULL WHITE", (255, 255, 255)),
        )
        self.assertEqual([name for name, _ in scenes], ["LABELED RGB", *(name for name, _ in expected)])
        for (name, pattern), (_, color) in zip(scenes[1:], expected):
            with self.subTest(scene=name):
                self.assertTrue(all(pixel == color for row in pattern.pixels for pixel in row))

    def test_diagnostics_render_configured_scenes_and_clear_panel(self):
        scenes = color_test_scenes()
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'panel.json'
            path.write_text('{"led_rgb_sequence":"RGB","led_gpio_slowdown":3}', encoding='utf-8')
            for case, interrupt, displayed in (('completed', None, scenes),
                                               ('interrupted during first scene', KeyboardInterrupt, scenes[:1])):
                with self.subTest(case=case):
                    matrix = FakeMatrix()
                    driver = SimpleNamespace(RGBMatrix=Mock(return_value=matrix), RGBMatrixOptions=SimpleNamespace)
                    frames = []

                    def pause(_):
                        frames.append(matrix.active.pixels)
                        if interrupt:
                            raise interrupt

                    with patch.dict(sys.modules, {'rgbmatrix': driver}), \
                         patch('feederboard.led.panel_color_test.time.sleep', side_effect=pause) as sleep, \
                         patch('feederboard.core.providers.urlopen') as network:
                        main(['--config', str(path), '--led-gpio-slowdown', '4', '--led-show-refresh-rate'])
                    options = driver.RGBMatrix.call_args.kwargs['options']
                    self.assertEqual((options.led_rgb_sequence, options.gpio_slowdown, options.show_refresh_rate),
                                     ('RGB', 4, True))
                    self.assertEqual(frames, [bytes(channel for row in pattern.pixels for pixel in row for channel in pixel)
                                              for _, pattern in displayed])
                    self.assertEqual(sleep.call_args_list, [call(5)] * len(displayed))
                    self.assertFalse(any(matrix.active.pixels) or any(matrix.spare.pixels))
                    network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
