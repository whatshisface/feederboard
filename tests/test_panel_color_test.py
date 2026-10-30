import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from feederboard.led.display import BLACK
from feederboard.led.panel_color_test import (
    FULL_SCREEN_COLORS, SCENE_DURATION_SECONDS, SWATCHES,
    build_color_test_pattern, color_test_scenes, run_color_test,
    main,
)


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

        self.assertEqual(
            [name for name, _ in scenes],
            ["LABELED RGB", "FULL RED", "FULL BLUE", "FULL GREEN", "FULL WHITE"],
        )
        self.assertEqual(
            FULL_SCREEN_COLORS,
            (
                ("FULL RED", (255, 0, 0)),
                ("FULL BLUE", (0, 0, 255)),
                ("FULL GREEN", (0, 255, 0)),
                ("FULL WHITE", (255, 255, 255)),
            ),
        )
        for (_, pattern), (_, expected_color) in zip(scenes[1:], FULL_SCREEN_COLORS):
            self.assertTrue(all(
                pixel == expected_color for row in pattern.pixels for pixel in row
            ))

    def test_displays_every_scene_for_five_seconds(self):
        display = Mock()
        scenes = color_test_scenes()

        with (
            patch("feederboard.led.panel_color_test.color_test_scenes", return_value=scenes),
            patch("feederboard.led.panel_color_test.time.sleep") as sleep,
            patch("builtins.print"),
        ):
            run_color_test(display)

        self.assertEqual(SCENE_DURATION_SECONDS, 5)
        self.assertEqual(
            display.render_matrix.call_args_list,
            [call(pattern) for _, pattern in scenes],
        )
        self.assertEqual(sleep.call_args_list, [call(5)] * len(scenes))

    def test_diagnostics_share_config_and_cli_driver_settings_without_network(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'panel.json'
            path.write_text('{"led_rgb_sequence":"RGB","led_gpio_slowdown":3}', encoding='utf-8')
            with patch('feederboard.led.panel_color_test.PanelDisplay') as display, \
                 patch('feederboard.led.panel_color_test.run_color_test') as run, \
                 patch('feederboard.core.providers.urlopen') as network:
                main(['--config', str(path), '--led-gpio-slowdown', '4', '--led-show-refresh-rate'])
                config = display.call_args.args[0]
                self.assertEqual(config.led_rgb_sequence, 'RGB')
                self.assertEqual(config.led_gpio_slowdown, 4)
                self.assertTrue(config.led_show_refresh_rate)
                run.assert_called_once_with(display.return_value)
                display.return_value.close.assert_called_once()
                network.assert_not_called()

    def test_interrupt_still_clears_panel(self):
        with patch('feederboard.led.panel_color_test.PanelDisplay') as display, \
             patch('feederboard.led.panel_color_test.load_config', return_value={}), \
             patch('feederboard.led.panel_color_test.run_color_test', side_effect=KeyboardInterrupt):
            main([])
            display.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
