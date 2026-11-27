import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from feederboard.led.app import build_parser, run
from feederboard.core.config import AppConfig, PANEL_CONFIG_KEYS, load_config
from feederboard.core.control import ControlState
from feederboard.led.display import (
    Matrix, PanelDisplay, TerminalDisplay, build_frame, draw_flight_list, draw_matrix, draw_overview,
)
from feederboard.core.models import Aircraft, FlightMetadata, utcnow


class FakeCanvas:
    def __init__(self):
        self.pixels = bytes(128 * 64 * 3)

    def SetImage(self, image):
        assert image.mode == 'RGB' and image.size == (128, 64)
        self.pixels = image.tobytes()

    def Clear(self):
        self.pixels = bytes(128 * 64 * 3)


class FakeMatrix:
    def __init__(self):
        self.active = FakeCanvas()
        self.spare = FakeCanvas()
        self.swaps = 0
        self.clears = 0

    def CreateFrameCanvas(self):
        return self.spare

    def SwapOnVSync(self, canvas):
        self.active, previous = canvas, self.active
        self.swaps += 1
        return previous

    def Clear(self):
        self.active.Clear()
        self.clears += 1


class ModeTests(unittest.TestCase):
    def test_terminal_default_and_cli_override(self):
        self.assertEqual(build_parser().parse_args([]).display, 'terminal')
        self.assertEqual(build_parser({'display': 'panel'}).parse_args([]).display, 'panel')
        self.assertEqual(build_parser({'display': 'panel'}).parse_args(
            ['--display', 'terminal']).display, 'terminal')

    def test_missing_dependencies_have_install_instructions(self):
        for package in ['rgbmatrix', 'PIL']:
            with self.subTest(package=package), patch.dict(sys.modules, {package: None}):
                with self.assertRaisesRegex(RuntimeError, 'requirements-panel.txt'):
                    PanelDisplay()

    def test_terminal_does_not_need_either_hardware_dependency(self):
        with patch.dict(sys.modules, {'rgbmatrix': None, 'PIL': None}), patch('sys.stdout'):
            display = TerminalDisplay()
            display.render_waiting()
            display.close()

    def test_panel_settings_validate_and_round_trip_json_cli(self):
        self.assertTrue(AppConfig().led_rp1_pio)
        self.assertTrue(build_parser().parse_args([]).led_rp1_pio)
        self.assertFalse(build_parser().parse_args(['--no-led-rp1-pio']).led_rp1_pio)
        config = AppConfig(**vars(build_parser({'led_gpio_slowdown': 3}).parse_args([
            '--led-pwm-bits', '8', '--led-pwm-dither-bits', '1', '--led-rp1-pio',
            '--led-show-refresh-rate', '--led-rgb-sequence', 'RGB'])))
        self.assertEqual(config.led_gpio_slowdown, 3)
        self.assertEqual((config.led_pwm_bits, config.led_pwm_dither_bits), (8, 1))
        self.assertTrue(config.led_rp1_pio and config.led_show_refresh_rate)
        with TemporaryDirectory() as folder:
            control = ControlState(AppConfig(config=str(Path(folder) / 'config.yaml')))
            values = {name: getattr(config, name) for name in PANEL_CONFIG_KEYS}
            control.update_config(values, 0)
            self.assertEqual({key: value for key, value in load_config(control.config.config).items()
                              if key in PANEL_CONFIG_KEYS}, values)
        for values in [dict(led_pwm_bits=0), dict(led_pwm_bits=12), dict(led_pwm_bits=True),
                       dict(led_pwm_dither_bits=4), dict(led_gpio_slowdown=-1), dict(led_gpio_slowdown=61),
                       dict(led_rgb_sequence='RBB'), dict(led_rgb_sequence='rgb'),
                       dict(led_hardware_mapping='unknown'), dict(led_rp1_pio=1),
                       dict(led_show_refresh_rate='false')]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                AppConfig(**values)


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.matrix = FakeMatrix()
        self.driver = SimpleNamespace(RGBMatrix=Mock(return_value=self.matrix),
                                      RGBMatrixOptions=SimpleNamespace)
        self.modules = patch.dict(sys.modules, {'rgbmatrix': self.driver})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def display(self, config=None):
        display = PanelDisplay(config)
        self.addCleanup(display.close)
        return display

    def assert_pixels(self, matrix):
        expected = bytes(channel for row in matrix.pixels for color in row for channel in color)
        self.assertEqual(self.matrix.active.pixels, expected)

    def test_configuration_shared_rendering_and_cleanup(self):
        display = self.display()
        options = self.driver.RGBMatrix.call_args.kwargs['options']
        self.assertEqual((options.rows, options.cols, options.chain_length, options.parallel), (64, 64, 2, 1))
        self.assertEqual(options.hardware_mapping, 'regular')
        self.assertEqual(options.led_rgb_sequence, 'RGB')
        self.assertEqual((options.pwm_bits, options.pwm_dither_bits, options.gpio_slowdown), (10, 2, 2))
        self.assertEqual(options.rp1_pio, 1)
        self.assertEqual(options.brightness, 100)
        self.assertFalse(options.drop_privileges)
        aircraft = Aircraft('ABC123', utcnow(), callsign='AAL100', latitude=38, longitude=-77)
        frame = build_frame(aircraft, 12, 90)
        display.render(frame)
        self.assert_pixels(draw_matrix(frame))
        points = [(aircraft, (12, 34, 56))]
        display.render_overview(points, 38, -77, 200)
        self.assert_pixels(draw_overview(points, 38, -77, 200))
        flights = [(aircraft, 12, FlightMetadata('AAL', 'DCA', 'LGA'))]
        display.render_flight_list(flights)
        self.assert_pixels(draw_flight_list(flights))
        display.render_waiting()
        self.assertTrue(any(self.matrix.active.pixels))
        self.assertEqual(display.render_count, 4)
        display.close()
        self.assertFalse(any(self.matrix.active.pixels))
        self.assertFalse(any(self.matrix.spare.pixels))
        self.assertEqual(self.matrix.swaps, 4)
        self.assertIsNone(display.canvas)
        self.assertIsNone(display.matrix)
        display.close()
        self.assertEqual(self.matrix.clears, 1)
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            display.render_waiting()

    def test_uses_returned_canvas_for_every_swap_and_preserves_rgb_order(self):
        display = self.display()
        image = display.image
        first, second = self.matrix.active, self.matrix.spare
        for index, color in enumerate([(255, 0, 0), (0, 0, 255), (0, 255, 0), (12, 34, 56)]):
            frame = Matrix()
            frame.pixels[0][0] = color
            frame.pixels[63][127] = color
            display.render_matrix(frame)
            self.assert_pixels(frame)
            self.assertIs(self.matrix.active, second if index % 2 == 0 else first)
            self.assertIs(display.canvas, first if index % 2 == 0 else second)
            self.assertIs(display.image, image)

    def test_brightness_applies_once_in_shared_renderer_and_allows_blackout(self):
        display = self.display()
        pattern = Matrix()
        pattern.pixels[0][0] = (200, 100, 50)
        display.brightness = 50
        display.render_matrix(pattern)
        self.assertEqual(self.matrix.active.pixels[:3], bytes((100, 50, 25)))
        display.brightness = 0
        display.render_matrix(pattern)
        self.assertFalse(any(self.matrix.active.pixels))

    def test_configured_tuning_reaches_driver(self):
        self.display(AppConfig(led_hardware_mapping='adafruit-hat', led_rgb_sequence='BGR',
                              led_gpio_slowdown=4, led_pwm_bits=8, led_pwm_dither_bits=1,
                              led_rp1_pio=False, led_show_refresh_rate=True))
        options = self.driver.RGBMatrix.call_args.kwargs['options']
        self.assertEqual((options.hardware_mapping, options.led_rgb_sequence), ('adafruit-hat', 'BGR'))
        self.assertEqual((options.gpio_slowdown, options.pwm_bits, options.pwm_dither_bits), (4, 8, 1))
        self.assertEqual(options.rp1_pio, 0)
        self.assertTrue(options.show_refresh_rate)


class DisplayLifecycleTests(unittest.TestCase):
    def test_failed_reconfiguration_can_restore_previous_settings(self):
        control = ControlState(AppConfig(display='panel', web_enabled=True))
        first, replacement = Mock(), Mock()
        sessions = 0
        def session(config, *_):
            nonlocal sessions
            sessions += 1
            if sessions == 1:
                control.config = AppConfig(display='panel', web_enabled=True, led_gpio_slowdown=4)
                control.revision += 1
                return -1
            return 0
        def restore(status):
            if status.get('error'):
                control.config = AppConfig(display='panel', web_enabled=True)
                control.revision += 1
        with patch('feederboard.led.app.ControlState', return_value=control), \
             patch('feederboard.led.app.ControlServer'), \
             patch('feederboard.led.app.PanelDisplay', side_effect=[first, RuntimeError('init failed'), replacement]) as panels, \
             patch('feederboard.led.app._run_session', side_effect=session), \
             patch.object(control, 'publish', side_effect=restore), \
             self.assertLogs('feederboard.led.app', 'ERROR'):
            self.assertEqual(run(control.config), 0)
        self.assertEqual(sessions, 2)
        self.assertEqual(panels.call_count, 3)
        first.close.assert_called_once()
        replacement.close.assert_called_once()

    def test_switching_modes_releases_and_recreates_native_panel(self):
        control = ControlState(AppConfig(display='panel'))
        first, second, terminal = Mock(), Mock(), Mock()
        def session(config, *_):
            if config.display == 'panel' and control.revision == 0:
                control.config = AppConfig(display='terminal')
            elif config.display == 'terminal':
                first.close.assert_called_once()
                control.config = AppConfig(display='panel')
            else:
                terminal.close.assert_called_once()
                return 0
            control.revision += 1
            return -1
        with patch('feederboard.led.app.ControlState', return_value=control), \
             patch('feederboard.led.app.PanelDisplay', side_effect=[first, second]) as panels, \
             patch('feederboard.led.app.TerminalDisplay', return_value=terminal), \
             patch('feederboard.led.app._run_session', side_effect=session):
            self.assertEqual(run(control.config), 0)
        self.assertEqual(panels.call_count, 2)
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_only_hardware_changes_recreate_panel(self):
        control = ControlState(AppConfig(display='panel'))
        first, second = Mock(), Mock()
        def session(config, *_):
            if control.revision == 0:
                control.config = AppConfig(display='panel', brightness=42)
            elif control.revision == 1:
                self.assertEqual(config.brightness, 42)
                first.close.assert_not_called()
                control.config = AppConfig(display='panel', led_gpio_slowdown=4)
            else:
                first.close.assert_called_once()
                return 0
            control.revision += 1
            return -1
        with patch('feederboard.led.app.ControlState', return_value=control), \
             patch('feederboard.led.app.PanelDisplay', side_effect=[first, second]) as panels, \
             patch('feederboard.led.app._run_session', side_effect=session):
            self.assertEqual(run(control.config), 0)
        self.assertEqual(panels.call_count, 2)
        self.assertEqual(panels.call_args.args[0].led_gpio_slowdown, 4)
        second.close.assert_called_once()
