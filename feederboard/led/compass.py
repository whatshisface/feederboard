"""North-up track and bearing symbols for the single-flight LED display."""
from collections import Counter
from functools import lru_cache
import math

from .canvas import Matrix, RGB

_RING_RADIUS = 12.75
_RING_COLOR = (102, 116, 137)
_NORTH_TICK = (194, 210, 226)
_CARDINAL_TICK = (150, 180, 204)
_INTERCARDINAL_TICK = (131, 147, 165)

_NORTH_ARROW = ('..#..', '.###.', '#.#.#', '..#..', '..#..')
_NORTHEAST_ARROW = ('..###', '...##', '..#.#', '.#...', '#....')

# One side of the north-facing airframe, from nose to tail.
_AIRPLANE_SIDE = ((0, -12), (1.3, -10.5), (2, -7.5), (2, -3.4), (11.7, 2),
                  (11.7, 4.5), (2, 2.5), (1.5, 7.5), (5, 10), (5, 11.8), (0, 10.5))
_AIRPLANE = _AIRPLANE_SIDE + tuple((-x, y) for x, y in reversed(_AIRPLANE_SIDE[1:-1]))


@lru_cache(maxsize=64)
def _airplane_coverage(track: int) -> tuple[tuple[int, int, float], ...]:
    angle = math.radians(track)
    cosine, sine = math.cos(angle), math.sin(angle)
    scale = 0.72
    points = tuple(((x * cosine - y * sine) * scale, (x * sine + y * cosine) * scale) for x, y in _AIRPLANE)
    edges = tuple(zip(points, points[1:] + points[:1]))
    samples = 4
    coverage = Counter()
    top = math.floor(min(y for _, y in points) * samples)
    bottom = math.ceil(max(y for _, y in points) * samples)
    for sample_y in range(top, bottom):
        y = (sample_y + 0.5) / samples
        intersections = sorted(
            x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            for (x0, y0), (x1, y1) in edges if min(y0, y1) <= y < max(y0, y1)
        )
        # Pairs of intersections bound the filled spans on this subpixel row.
        pixel_y = (sample_y + samples // 2) // samples
        for left, right in zip(intersections[::2], intersections[1::2]):
            for sample_x in range(math.ceil(left * samples - 0.5), math.ceil(right * samples - 0.5)):
                pixel_x = (sample_x + samples // 2) // samples
                coverage[pixel_x, pixel_y] += 1
    return tuple((x, y, count / (samples * samples)) for (x, y), count in coverage.items())


def draw_track_compass(matrix: Matrix, center_x: int, center_y: int, track: float | None, color: RGB) -> None:
    """Keep the ticks fixed with north up and turn the airplane along its track."""
    if track is None or not math.isfinite(track):
        return
    for y in range(-13, 14):
        for x in range(-13, 14):
            coverage = 1 - abs(math.hypot(x, y) - _RING_RADIUS)
            if coverage > 0:
                matrix.blend(center_x + x, center_y + y, _RING_COLOR, coverage)

    for angle in range(0, 360, 45):
        radians = math.radians(angle)
        dx, dy = math.sin(radians), -math.cos(radians)
        if angle == 0:
            inside, tick_color = 9.75, _NORTH_TICK
        elif angle % 90 == 0:
            inside, tick_color = 10.25, _CARDINAL_TICK
        else:
            inside, tick_color = 10.9, _INTERCARDINAL_TICK
        matrix.line(center_x + inside * dx, center_y + inside * dy,
                    center_x + _RING_RADIUS * dx, center_y + _RING_RADIUS * dy, tick_color)

    for x, y, coverage in _airplane_coverage(round(track) % 360):
        matrix.blend(center_x + x, center_y + y, color, coverage)


def draw_bearing_glyph(matrix: Matrix, left: int, top: int, bearing: float | None, color: RGB) -> None:
    """Draw a 5×5 arrow toward the aircraft at the nearest compass point."""
    if bearing is None or not math.isfinite(bearing):
        return
    sector = int((bearing % 360 + 22.5) // 45) % 8
    glyph = _NORTHEAST_ARROW if sector % 2 else _NORTH_ARROW
    for row, line in enumerate(glyph):
        for column, pixel in enumerate(line):
            if pixel == '#':
                x, y = column - 2, row - 2
                for _ in range(sector // 2):
                    x, y = -y, x
                matrix.rect(left + x + 2, top + y + 2, 1, 1, color)
