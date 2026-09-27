"""Pixel buffer, bitmap font, and drawing primitives."""
from __future__ import annotations
import math
RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)

# Classic 5×7 dot-matrix typeface, designed for crisp LED readability.
FONT: dict[str, tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"), "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"), "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"), "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"), "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"), "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"), "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"), "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"), "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"), "J": ("00111", "00010", "00010", "00010", "00010", "10010", "01100"), "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"), "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"), "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"), "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"), "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"), "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"), "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"), "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"), "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"), "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"), "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"), "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"), "W": ("10001", "10001", "10001", "10101", "10101", "10101", "01010"), "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"), "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"), "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"), "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"), "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"), "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"), "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"), "5": ("11111", "10000", "10000", "11110", "00001", "00001", "11110"), "6": ("01110", "10000", "10000", "11110", "10001", "10001", "01110"), "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"), "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"), "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"), "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"), ".": ("00000", "00000", "00000", "00000", "00000", "00110", "00110"), ",": ("00000", "00000", "00000", "00000", "00110", "00110", "00100"), " ": ("00000",) * 7,
}

class Matrix:
    """Native LED buffer, independent of the terminal's character geometry."""
    width, height = 128, 64
    def __init__(self) -> None:
        self.pixels: list[list[RGB]] = [[BLACK] * self.width for _ in range(self.height)]
    def rect(self, x: int, y: int, width: int, height: int, color: RGB) -> None:
        for row in range(max(0, y), min(self.height, y + height)):
            for column in range(max(0, x), min(self.width, x + width)):
                self.pixels[row][column] = color

    def blend(self, x: int, y: int, color: RGB, coverage: float) -> None:
        """Blend a color onto one LED using fractional pixel coverage."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            return
        coverage = max(0.0, min(1.0, coverage))
        shaded = tuple(round(channel * coverage) for channel in color)
        current = self.pixels[y][x]
        self.pixels[y][x] = tuple(max(old, new) for old, new in zip(current, shaded))

    def line(self, x0: float, y0: float, x1: float, y1: float, color: RGB) -> None:
        """Draw an antialiased one-pixel line using Xiaolin Wu's algorithm."""
        def blend(x: int, y: int, coverage: float) -> None:
            self.blend(x, y, color, coverage)

        steep = abs(y1 - y0) > abs(x1 - x0)
        if steep:
            x0, y0, x1, y1 = y0, x0, y1, x1
        if x0 > x1:
            x0, x1, y0, y1 = x1, x0, y1, y0
        dx, dy = x1 - x0, y1 - y0
        if dx == 0:
            x, y = round(x0), round(y0)
            blend(y, x, 1.0) if steep else blend(x, y, 1.0)
            return
        gradient = dy / dx

        def fraction(value: float) -> float:
            return value - math.floor(value)

        def plot(x: int, y: int, coverage: float) -> None:
            blend(y, x, coverage) if steep else blend(x, y, coverage)

        first_x = round(x0)
        first_y = y0 + gradient * (first_x - x0)
        first_gap = 1 - fraction(x0 + 0.5)
        first_pixel_y = math.floor(first_y)
        plot(first_x, first_pixel_y, (1 - fraction(first_y)) * first_gap)
        plot(first_x, first_pixel_y + 1, fraction(first_y) * first_gap)
        intersect_y = first_y + gradient

        last_x = round(x1)
        last_y = y1 + gradient * (last_x - x1)
        last_gap = fraction(x1 + 0.5)
        last_pixel_y = math.floor(last_y)
        plot(last_x, last_pixel_y, (1 - fraction(last_y)) * last_gap)
        plot(last_x, last_pixel_y + 1, fraction(last_y) * last_gap)

        for x in range(first_x + 1, last_x):
            y = math.floor(intersect_y)
            plot(x, y, 1 - fraction(intersect_y))
            plot(x, y + 1, fraction(intersect_y))
            intersect_y += gradient

    def crisp_line(
        self, x0: float, y0: float, x1: float, y1: float, color: RGB,
    ) -> None:
        """Draw a solid one-pixel line without antialiasing."""
        x0, y0, x1, y1 = map(round, (x0, y0, x1, y1))
        delta_x = abs(x1 - x0)
        step_x = 1 if x0 < x1 else -1
        delta_y = -abs(y1 - y0)
        step_y = 1 if y0 < y1 else -1
        error = delta_x + delta_y
        while True:
            self.rect(x0, y0, 1, 1, color)
            if x0 == x1 and y0 == y1:
                return
            doubled_error = 2 * error
            if doubled_error >= delta_y:
                error += delta_y
                x0 += step_x
            if doubled_error <= delta_x:
                error += delta_x
                y0 += step_y

    def text(self, x: int, y: int, value: str, color: RGB, scale: int = 1) -> None:
        for character in value.upper():
            for gy, row in enumerate(FONT.get(character, FONT[" "])):
                for gx, bit in enumerate(row):
                    if bit == "1":
                        self.rect(x + gx * scale, y + gy * scale, scale, scale, color)
            x += 6 * scale

    def logo(self, image: tuple[int, int, tuple[RGB, ...]], x: int, y: int, width: int, height: int) -> None:
        """Nearest-neighbour fit for an ICAO-named FlightAware logo asset."""
        source_width, source_height, source = image
        for target_y in range(height):
            for target_x in range(width):
                source_x = target_x * source_width // width
                source_y = target_y * source_height // height
                self.rect(x + target_x, y + target_y, 1, 1, source[source_y * source_width + source_x])

    def logo_contain(
        self, image: tuple[int, int, tuple[RGB, ...]],
        x: int, y: int, width: int, height: int,
    ) -> None:
        """Fit a logo within a box without distorting its aspect ratio."""
        source_width, source_height, _ = image
        scale = min(width / source_width, height / source_height)
        target_width = max(1, round(source_width * scale))
        target_height = max(1, round(source_height * scale))
        self.logo(
            image,
            x + (width - target_width) // 2,
            y + (height - target_height) // 2,
            target_width,
            target_height,
        )
