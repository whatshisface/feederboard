import unittest

from feederboard.display import BLACK
from feederboard.panel_color_test import SWATCHES, build_color_test_pattern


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


if __name__ == "__main__":
    unittest.main()
