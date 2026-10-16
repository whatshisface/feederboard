import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from feederboard.app import build_parser
from feederboard.display import (
    PanelDisplay, build_frame, draw_flight_list, draw_matrix, draw_overview,
)
from feederboard.models import Aircraft, FlightMetadata, utcnow

try:
    import numpy as np
except ImportError:
    np = None


class ModeTests(unittest.TestCase):
    def test_terminal_default_and_cli_override(self):
        self.assertEqual(build_parser().parse_args([]).display, "terminal")
        self.assertEqual(build_parser({"display": "panel"}).parse_args([]).display, "panel")
        self.assertEqual(build_parser({"display": "panel"}).parse_args(
            ["--display", "terminal"]).display, "terminal")

    def test_missing_driver_has_install_instructions(self):
        with patch.dict(sys.modules, {"adafruit_blinka_raspberry_pi5_piomatter": None}):
            with self.assertRaisesRegex(RuntimeError, "requirements-panel.txt"):
                PanelDisplay()


@unittest.skipIf(np is None, "Optional panel tests require numpy")
class PanelTests(unittest.TestCase):
    def test_configuration_shared_rendering_and_cleanup(self):
        driver = SimpleNamespace(
            Geometry=Mock(), PioMatter=Mock(),
            Orientation=SimpleNamespace(Normal="normal"),
            Pinout=SimpleNamespace(Active3BGR="active3-bgr"),
            Colorspace=SimpleNamespace(RGB888Packed="rgb888"),
        )
        with patch.dict(sys.modules, {"adafruit_blinka_raspberry_pi5_piomatter": driver}):
            display = PanelDisplay()
        driver.Geometry.assert_called_once_with(
            width=128, height=64, n_addr_lines=5, n_planes=10,
            n_temporal_planes=4, rotation="normal",
        )
        kwargs = driver.PioMatter.call_args.kwargs
        self.assertEqual(kwargs["pinout"], "active3-bgr")
        self.assertEqual(kwargs["colorspace"], "rgb888")
        buffer = kwargs["framebuffer"]
        self.assertEqual(buffer.shape, (64, 128, 3))
        self.assertEqual(buffer.dtype, np.uint8)
        self.assertTrue(buffer.flags.c_contiguous and buffer.flags.writeable)
        aircraft = Aircraft("ABC123", utcnow(), callsign="AAL100", latitude=38, longitude=-77)
        frame = build_frame(aircraft, 12, 90)
        display.render(frame)
        np.testing.assert_array_equal(buffer, draw_matrix(frame).pixels)
        points = [(aircraft, (12, 34, 56))]
        display.render_overview(points, 38, -77, 200)
        np.testing.assert_array_equal(buffer, draw_overview(points, 38, -77, 200).pixels)
        flights = [(aircraft, 12, FlightMetadata("AAL", "DCA", "LGA"))]
        display.render_flight_list(flights)
        np.testing.assert_array_equal(buffer, draw_flight_list(flights).pixels)
        display.render_waiting()
        self.assertTrue(buffer.any())
        display.close()
        self.assertFalse(buffer.any())
        self.assertIs(display.framebuffer, buffer)
        self.assertEqual(display.matrix.show.call_count, 5)
