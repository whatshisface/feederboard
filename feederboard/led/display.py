"""Shared rendering and output adapters for a 128×64 RGB LED matrix."""
from __future__ import annotations

from functools import lru_cache
import json
import logging
import math
from pathlib import Path
import sys
import time
from typing import Protocol
import unicodedata

from ..core.config import AppConfig
from ..core.models import Aircraft, FlightMetadata, utcnow
from .models import DisplayFrame

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)
WHITE: RGB = (255, 255, 255)
DIM: RGB = (150, 180, 204)
LIST_HEADER: RGB = (201, 216, 230)
MIN_ACCENT = 217
MAP_CENTER: RGB = (245, 248, 250)
MAP_OUTLINE: RGB = (1, 3, 4)
AIRPORT_RUNWAY: RGB = (55, 72, 80)
AIRPORT_MARKER: RGB = (255, 255, 255)
AIRPORT_RUNWAY_SCALE = 1.6
SCROLL_GAP = 12
IDENTITY_LEFT = 2
IDENTITY_WITH_ARTWORK_LEFT = 46
IDENTITY_RIGHT = 99


from .canvas import Matrix
from .compass import draw_bearing_glyph, draw_track_compass
from ..core.identity import (
    AIRLINES,
    COASTLINE_PATH, STATE_BOUNDARIES_PATH, MAJOR_AIRPORT_RUNWAYS_PATH,
    AirlineBrand, ManufacturerBrand, MilitaryService,
    airline_for_callsign, military_service_for_flight,
    manufacturer_for_aircraft_type, operator_logo, manufacturer_logo,
    military_logo,
    airline_display_color, friends_logo, FRIEND_COLOR, PRIORITY_COLOR,
)
from ..core.presentation import aircraft_type_label, display_carrier
from .presentation import flight_list_identifier, led_route, single_flight_ident, single_flight_route


log = logging.getLogger(__name__)


def api_error_size(error: str | None) -> int:
    """Return the LED indicator width for the worker's sanitized error status."""
    if not error:
        return 0
    detail = error.rsplit(': ', 1)[-1]
    if detail in {
        'TimeoutError', 'URLError', 'OSError', 'ConnectionError',
        'ConnectionAbortedError', 'ConnectionRefusedError', 'ConnectionResetError',
        'BrokenPipeError', 'RemoteDisconnected', 'IncompleteRead', 'gaierror',
    }:
        return 1
    if detail.startswith('HTTP '):
        status = detail[5:]
        if status in {'408', '429'} or (len(status) == 3 and status.isdecimal()
                                        and '500' <= status <= '599' and status not in {'501', '505'}):
            return 1
    return 2


def draw_manufacturer_mark(
    matrix: Matrix, manufacturer: ManufacturerBrand, x: int, y: int,
    width: int, height: int,
) -> None:
    """Draw a bundled manufacturer logo or a compact identifying wordmark."""
    image = manufacturer_logo(manufacturer)
    if image:
        matrix.logo_contain(image, x, y, width, height)
        return
    text_width = len(manufacturer.wordmark) * 6 - 1
    matrix.text(
        x + (width - text_width) // 2,
        y + (height - 7) // 2,
        manufacturer.wordmark,
        WHITE,
    )


def draw_military_mark(
    matrix: Matrix, service: MilitaryService, x: int, y: int,
    width: int, height: int,
) -> None:
    """Draw a service logo or a compact service-colored badge."""
    image = military_logo(service)
    if image:
        matrix.logo_contain(image, x, y, width, height)
        return
    text_width = len(service.wordmark) * 6 - 1
    text_y = y + (height - 7) // 2
    matrix.rect(x + 2, text_y - 5, width - 4, 2, service.accent)
    matrix.text(x + (width - text_width) // 2, text_y, service.wordmark, service.primary)
    matrix.rect(x + 2, text_y + 10, width - 4, 2, service.accent)


def build_frame(
    aircraft: Aircraft, distance: float, bearing: float | None = None,
    marketing_carrier: str | None = None, origin: str | None = None,
    destination: str | None = None, aircraft_type: str | None = None,
    registration: str | None = None,
    marketed_ident: str | None = None, *, friend_logo: Path | None = None, operator_name: str | None = None,
) -> DisplayFrame:
    altitude = f"{aircraft.altitude_ft:,} FT" if aircraft.altitude_ft is not None else ""
    speed = f"{aircraft.groundspeed_kts:.0f} KT" if aircraft.groundspeed_kts is not None else ""
    distance_text = f"DIST {distance:.0f} NM" if math.isfinite(distance) and distance >= 0 else ""
    state = "GROUND" if aircraft.on_ground else "AIRBORNE" if aircraft.on_ground is False else ""
    carrier = display_carrier(aircraft, FlightMetadata(marketing_carrier or '', marketed_ident=marketed_ident))
    operator = military_service_for_flight(aircraft.callsign, carrier) or AIRLINES.get(carrier)
    name = operator.name if operator else operator_name or ''
    # The LED bitmap font uses Latin letters without diacritics.
    name = unicodedata.normalize('NFKD', name.upper()).encode('ascii', errors='ignore').decode().strip()
    return DisplayFrame(
        aircraft, distance, (altitude, speed, distance_text, state), bearing,
        marketing_carrier, origin, destination, aircraft_type, registration, marketed_ident, friend_logo,
        airline_name=name,
    )


def _draw_identity(matrix, flight, frame, route, *, has_mark, y_offset):
    """Keep the identifier and type beside the compass and the route below it."""
    left = IDENTITY_WITH_ARTWORK_LEFT if has_mark else IDENTITY_LEFT
    width = IDENTITY_RIGHT - left
    # A compact glyph takes four pixels including spacing.
    if len(flight) * 4 - 1 > width:
        flight = frame.registration or frame.aircraft.hex_id
        if len(flight) * 4 - 1 > width:
            flight = frame.aircraft.hex_id
    aircraft_type = aircraft_type_label(frame.aircraft_type)
    # Enlarging the compact font obscures letterforms in callsigns such as SKQ53.
    for draw, advance, height, scale in (
        (matrix.text, 6, 7, 2),
        (matrix.text, 6, 7, 1), (matrix.compact_text, 4, 5, 1),
    ):
        size = (advance * len(flight) - 1) * scale
        if size <= width:
            x = left if has_mark else left + (width - size) // 2
            center = 11 if has_mark or route or aircraft_type else 22
            draw(x, center + y_offset - height * scale // 2, flight, WHITE, scale)
            break

    # A nine-character label uses three pixels of the logo gutter.
    for label in (aircraft_type, frame.aircraft_type):
        if not label:
            continue
        size = 6 * len(label) - 1
        if size > width:
            continue
        x = left if has_mark else left + (width - size) // 2
        if has_mark and len(label) == 9:
            x -= 3
        matrix.text(x, 22 + y_offset, label, WHITE)
        break

    if route:
        _draw_scrolling_text(matrix, left, matrix.width, 31 + y_offset, route, WHITE,
                             frame.route_offset, center=not has_mark)


def _draw_metric(matrix, x, y, label, reading, spec):
    if reading is None:
        return
    value = format(reading, spec)
    digits = 10 - len(label) - 1
    if len(value) > digits:
        value = value.replace(',', '')
    if len(value) <= digits:
        matrix.text(x, y, f'{label} {value:>{digits}}', DIM)


def _draw_distance(matrix: Matrix, x: int, y: int, distance: float, bearing: float | None) -> None:
    if not math.isfinite(distance) or distance < 0:
        return
    value = f'{distance:.0f}NM'
    # Reserve four characters for DIST and one for the arrow. Long readings
    # use the compact font to keep the full value and unit in the same slot.
    if len(value) <= 5:
        value_x = x + (10 - len(value)) * 6
        matrix.text(value_x, y, value, DIM)
    else:
        value_x = x + 60 - len(value) * 4
        if value_x < x + 30:
            return
        matrix.compact_text(value_x, y + 1, value, DIM)
    matrix.text(x, y, 'DIST', DIM)
    draw_bearing_glyph(matrix, value_x - 6, y + 1, bearing, DIM)


def _brighten_accent(color: RGB) -> RGB:
    """Raise dim accents proportionally before the scheduled brightness is applied."""
    peak = max(color)
    if 0 < peak < MIN_ACCENT:
        return tuple(round(channel * MIN_ACCENT / peak) for channel in color)
    return color


def _scroll_state(text: str, elapsed: float, width: int) -> tuple[int, float | None]:
    """Return the leftward pixel offset and time until it next changes."""
    text_width = len(text) * 6 - 1
    if text_width <= width:
        return 0, None
    pixels_per_second = 16
    tick = int(elapsed * pixels_per_second)
    offset = tick % (text_width + SCROLL_GAP)
    return offset, (tick + 1) / pixels_per_second - elapsed


def airline_name_scroll(name: str, elapsed: float) -> tuple[int, float | None]:
    return _scroll_state(name, elapsed, Matrix.width)


def _draw_scrolling_text(matrix, left, right, y, text, color, offset, *, center):
    text_width = len(text) * 6 - 1
    width = right - left
    if text_width <= width:
        x = left + (width - text_width) // 2 if center else left
        matrix.text(x, y, text, color)
        return
    x = left - offset
    matrix.text(x, y, text, color, clip=(left, right))
    next_x = x + text_width + SCROLL_GAP
    if next_x < right:
        matrix.text(next_x, y, text, color, clip=(left, right))


def _single_flight_artwork(frame):
    metadata = FlightMetadata(frame.marketing_icao or '', registration=frame.registration,
                              marketed_ident=frame.marketed_ident)
    carrier = display_carrier(frame.aircraft, metadata)
    service = military_service_for_flight(frame.aircraft.callsign, carrier)
    logo = None if service else operator_logo(carrier)
    manufacturer = manufacturer_for_aircraft_type(frame.aircraft_type) if not service and not logo else None
    return metadata, carrier, service, logo, manufacturer, friends_logo(frame.friend_logo)


def flight_route_scroll(frame: DisplayFrame, route: str, elapsed: float) -> tuple[int, float | None]:
    narrow = Matrix.width - IDENTITY_WITH_ARTWORK_LEFT
    wide = Matrix.width - IDENTITY_LEFT
    if narrow < len(route) * 6 - 1 <= wide:
        _, _, *artwork = _single_flight_artwork(frame)
        if not any(artwork):
            return 0, None
    return _scroll_state(route, elapsed, narrow)


def draw_matrix(frame: DisplayFrame, color_overrides=None, airport_overrides=None) -> Matrix:
    matrix = Matrix()
    aircraft = frame.aircraft
    metadata, display_icao, service, logo, manufacturer, friend_image = _single_flight_artwork(frame)
    brand = (AirlineBrand(service.name, service.wordmark, service.primary, service.accent)
             if service else airline_for_callsign(display_icao))
    flight = single_flight_ident(aircraft, metadata, display_icao if logo and friend_image is None else None)
    has_mark = bool(friend_image or service or logo or manufacturer)
    route = single_flight_route(frame.origin, frame.destination, airport_overrides)
    color = _brighten_accent(service.accent if service else airline_display_color(display_icao, color_overrides))
    compass_x = matrix.width - 15

    # Branded frames reserve rows 4–10 for the name, with a dark row on either
    # side. Fit artwork inside the remaining box above the telemetry divider.
    named = bool(frame.airline_name)
    y_offset = 9 if named else 0
    mark_size = 36 if named else 38
    mark_x = 3 if named else 2
    mark_y = 3 + y_offset
    matrix.rect(0, 1 if named else 0, matrix.width, 2, color)
    if named:
        _draw_scrolling_text(matrix, 0, matrix.width, 4, frame.airline_name, (230, 230, 230),
                             frame.airline_name_offset, center=True)
    if friend_image:
        matrix.logo_contain(friend_image, mark_x, mark_y, mark_size, mark_size)
    elif service:
        draw_military_mark(matrix, service, mark_x, mark_y, mark_size, mark_size)
    elif logo:
        matrix.logo(logo, mark_x, mark_y, mark_size, mark_size)
    elif manufacturer:
        draw_manufacturer_mark(matrix, manufacturer, mark_x, mark_y, mark_size, mark_size)
    draw_track_compass(matrix, compass_x, 16 + y_offset, aircraft.track_deg, color)
    _draw_identity(matrix, flight, frame, route, has_mark=has_mark, y_offset=y_offset)
    matrix.rect(0, 48, matrix.width, 1, brand.primary)
    _draw_metric(matrix, 4, 49, 'ALT', aircraft.altitude_ft, ',')
    _draw_metric(matrix, 68, 49, 'SPD', aircraft.groundspeed_kts, '.0f')
    _draw_distance(matrix, 4, 57, frame.distance_nm, frame.bearing_deg)
    _draw_metric(matrix, 68, 57, 'VR', aircraft.vertical_rate_fpm, '+,')
    return matrix


def draw_overview(
    aircraft_with_colors: list[tuple[Aircraft, RGB]], latitude: float, longitude: float,
    radius_miles: float, *, details: bool = False, position_stale_seconds: float = 60,
    background_brightness: float = 100,
) -> Matrix:
    """Draw a north-up map with equal distance scale on both pixel axes."""
    matrix = Matrix()
    center_x, center_y = 64, 32
    horizontal_radius_miles = radius_miles
    vertical_radius_miles = radius_miles * matrix.height / matrix.width
    miles_per_degree = 60 * 1.15078
    longitude_scale = miles_per_degree * math.cos(math.radians(latitude))
    for polylines in (state_boundary_polylines(), coastline_polylines()):
        draw_geographic_lines(
            matrix, polylines, latitude, longitude, horizontal_radius_miles,
            vertical_radius_miles, miles_per_degree, longitude_scale,
            color=tuple(round(channel * background_brightness / 100) for channel in MAP_OUTLINE),
        )
    show_runways = radius_miles <= 60
    if show_runways:
        draw_major_airports(
            matrix, latitude, longitude, horizontal_radius_miles,
            vertical_radius_miles, miles_per_degree, longitude_scale,
        )
    else:
        draw_major_airport_markers(
            matrix, latitude, longitude, horizontal_radius_miles,
            vertical_radius_miles, miles_per_degree, longitude_scale,
        )
    matrix.rect(center_x - 1, center_y - 1, 2, 2, MAP_CENTER)
    current_positions = []
    for aircraft, color in aircraft_with_colors:
        if aircraft.latitude is None or aircraft.longitude is None:
            continue
        north_miles = (aircraft.latitude - latitude) * miles_per_degree
        east_miles = ((aircraft.longitude - longitude + 180) % 360 - 180) * longitude_scale
        if abs(north_miles) > vertical_radius_miles or abs(east_miles) > horizontal_radius_miles:
            continue
        x = round(center_x + east_miles / horizontal_radius_miles * 64)
        y = round(center_y - north_miles / vertical_radius_miles * 32)
        intensity = intense_map_color(color)
        if details:
            age = max(0, (utcnow() - aircraft.position_seen).total_seconds()) if aircraft.position_seen else 0
            fade = max(0.2, 1 - age / position_stale_seconds)
            intensity = tuple(round(channel * fade) for channel in intensity)
            visible_trail = aircraft.trail[:-1] if show_runways else ()
            for index, (trail_lat, trail_lon) in enumerate(visible_trail):
                tx = round(center_x + ((trail_lon - longitude + 180) % 360 - 180) * longitude_scale / horizontal_radius_miles * 64)
                ty = round(center_y - (trail_lat - latitude) * miles_per_degree / vertical_radius_miles * 32)
                factor = 0.08 + 0.17 * (index + 1) / max(1, len(aircraft.trail))
                matrix.rect(tx, ty, 1, 1, tuple(round(c * factor) for c in intensity))
        current_positions.append((x, y, intensity))
    # Keep current positions above every aircraft's trail.
    for x, y, intensity in current_positions:
        matrix.rect(x, y, 1, 1, intensity)
    return matrix


@lru_cache(maxsize=1)
def major_airport_runways() -> tuple[
    tuple[str, float, float, tuple[tuple[float, float, float, float], ...]], ...
]:
    """Load major-airport locations and runway endpoints from the asset file."""
    try:
        payload = json.loads(MAJOR_AIRPORT_RUNWAYS_PATH.read_text(encoding="utf-8"))
        airports = []
        for airport in payload.get("airports", []):
            runways = tuple((
                float(runway["low"][0]), float(runway["low"][1]),
                float(runway["high"][0]), float(runway["high"][1]),
            ) for runway in airport.get("runways", []))
            airports.append((
                str(airport["iata"]), float(airport["latitude"]),
                float(airport["longitude"]), runways,
            ))
        return tuple(airports)
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return ()


def draw_major_airports(
    matrix: Matrix, latitude: float, longitude: float,
    horizontal_radius_miles: float, vertical_radius_miles: float,
    miles_per_degree: float, longitude_scale: float,
) -> None:
    """Draw slightly enlarged runway layouts for nearby major airports."""
    for _, airport_latitude, airport_longitude, runways in major_airport_runways():
        north_miles = (airport_latitude - latitude) * miles_per_degree
        east_miles = (airport_longitude - longitude) * longitude_scale
        if (abs(north_miles) > vertical_radius_miles
                or abs(east_miles) > horizontal_radius_miles):
            continue
        for low_latitude, low_longitude, high_latitude, high_longitude in runways:
            midpoint_latitude = (low_latitude + high_latitude) / 2
            midpoint_longitude = (low_longitude + high_longitude) / 2
            half_latitude = (
                (high_latitude - low_latitude) * AIRPORT_RUNWAY_SCALE / 2
            )
            half_longitude = (
                (high_longitude - low_longitude) * AIRPORT_RUNWAY_SCALE / 2
            )
            endpoints = []
            for runway_latitude, runway_longitude in (
                (midpoint_latitude - half_latitude, midpoint_longitude - half_longitude),
                (midpoint_latitude + half_latitude, midpoint_longitude + half_longitude),
            ):
                runway_north = (runway_latitude - latitude) * miles_per_degree
                runway_east = (runway_longitude - longitude) * longitude_scale
                endpoints.extend((
                    64 + runway_east / horizontal_radius_miles * 64,
                    32 - runway_north / vertical_radius_miles * 32,
                ))
            clipped = _clip_line(endpoints[0], endpoints[1], endpoints[2], endpoints[3])
            if clipped:
                matrix.crisp_line(*clipped, AIRPORT_RUNWAY)


def draw_major_airport_markers(
    matrix: Matrix, latitude: float, longitude: float,
    horizontal_radius_miles: float, vertical_radius_miles: float,
    miles_per_degree: float, longitude_scale: float,
) -> None:
    """Draw one full-intensity white pixel for each visible major airport."""
    for _, airport_latitude, airport_longitude, _ in major_airport_runways():
        north_miles = (airport_latitude - latitude) * miles_per_degree
        east_miles = (airport_longitude - longitude) * longitude_scale
        if (abs(north_miles) > vertical_radius_miles
                or abs(east_miles) > horizontal_radius_miles):
            continue
        x = round(64 + east_miles / horizontal_radius_miles * 64)
        y = round(32 - north_miles / vertical_radius_miles * 32)
        matrix.rect(x, y, 1, 1, AIRPORT_MARKER)


def flight_list_values(
    aircraft: Aircraft, distance: float, metadata: FlightMetadata, airport_overrides=None,
) -> tuple[str, str, str, str]:
    """Format one nearby-flight row for the fixed-width LED columns."""
    route = led_route(metadata.origin, metadata.destination, airport_overrides, list_mode=True)
    distance_text = str(round(distance)) if 0 <= round(distance) <= 999 else ''
    if aircraft.altitude_ft is None:
        altitude = ""
    else:
        altitude_kft = aircraft.altitude_ft / 1000
        altitude = f"{altitude_kft:.1f}"
        if len(altitude) > 4:
            altitude = f"{altitude_kft:.0f}"
        if len(altitude) > 4:
            altitude = ""
    identifier = flight_list_identifier(aircraft, metadata)
    return identifier, route, distance_text, altitude


def flight_list_color(aircraft: Aircraft, metadata: FlightMetadata, overrides=None) -> RGB:
    """Match the airline accent used by the single-flight display's top line."""
    carrier = display_carrier(aircraft, metadata)
    service = military_service_for_flight(aircraft.callsign, carrier)
    return service.accent if service else airline_display_color(carrier, overrides)


def draw_flight_list(
    flights: list[tuple[Aircraft, float, FlightMetadata]],
    color_overrides=None,
    airport_overrides=None, *, highlights=None,
) -> Matrix:
    """Draw up to five nearby flights as a compact, cache-backed table."""
    matrix = Matrix()
    # Maximum text widths are 41, 41, 17, and 23 pixels; leave two pixels
    # between every column, including three-digit distances and four-character altitudes.
    route_x, route_width = 43, 41
    distance_x, altitude_x = 86, 105
    matrix.text(0, 1, "IDENT", LIST_HEADER)
    matrix.text(route_x + 6, 1, "ROUTE", LIST_HEADER)
    matrix.text(distance_x + 6, 1, "NM", LIST_HEADER)
    matrix.text(altitude_x + 6, 1, "KFT", LIST_HEADER)
    matrix.rect(0, 9, matrix.width, 1, (35, 100, 150))

    for index, (aircraft, distance, metadata) in enumerate(flights[:5]):
        y = 12 + index * 10
        identifier, route, distance_text, altitude = flight_list_values(
            aircraft, distance, metadata, airport_overrides,
        )
        color = flight_list_color(aircraft, metadata, color_overrides)
        kind = highlights.get(aircraft.hex_id) if highlights else None
        if kind:
            color = FRIEND_COLOR if kind == 'friend' else PRIORITY_COLOR
        else:
            color = _brighten_accent(color)
        if len(identifier) <= 7:
            matrix.text(0, y, identifier, color)
        else:
            matrix.compact_text(0, y + 1, identifier, color)
        if kind == 'friend':
            # Match the actual glyph edges, including narrow glyphs and compact text.
            glyph_rows = matrix.pixels[y:y + 8]
            columns = [x for x in range(route_x - 2) if any(row[x] == color for row in glyph_rows)]
            if columns:
                matrix.rect(columns[0], y + 8, columns[-1] - columns[0] + 1, 1, color)
        elif kind == 'priority':
            matrix.rect(0, y + 8, 41, 1, color)
        if route:
            matrix.text(route_x + (route_width - (len(route) * 6 - 1)) // 2, y, route, color)
        matrix.text(distance_x, y, distance_text.rjust(3), color)
        matrix.text(altitude_x, y, altitude.rjust(4), color)
    return matrix


def intense_map_color(color: RGB) -> RGB:
    """Increase aircraft-dot intensity while preserving its carrier hue."""
    brightest = max(color)
    if brightest == 0:
        return color
    scale = 255 / brightest
    return tuple(min(255, round(channel * scale)) for channel in color)


@lru_cache(maxsize=2)
def _load_polylines(path: Path) -> tuple[
    tuple[float, float, float, float, tuple[tuple[float, float], ...]], ...
]:
    """Load geographic polylines with bounds for quick rejection."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    polylines = []
    for feature in payload.get("features", []):
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []
        lines = coordinates if geometry.get("type") == "MultiLineString" else [coordinates]
        for line in lines:
            points = tuple((float(point[0]), float(point[1])) for point in line)
            if len(points) < 2:
                continue
            longitudes, latitudes = zip(*points)
            polylines.append((
                min(longitudes), min(latitudes), max(longitudes), max(latitudes), points,
            ))
    return tuple(polylines)


def coastline_polylines() -> tuple[
    tuple[float, float, float, float, tuple[tuple[float, float], ...]], ...
]:
    return _load_polylines(COASTLINE_PATH)


def state_boundary_polylines() -> tuple[
    tuple[float, float, float, float, tuple[tuple[float, float], ...]], ...
]:
    return _load_polylines(STATE_BOUNDARIES_PATH)


def _clip_line(
    x0: float, y0: float, x1: float, y1: float,
) -> tuple[float, float, float, float] | None:
    """Clip a line to the matrix using the Liang-Barsky algorithm."""
    dx, dy = x1 - x0, y1 - y0
    start, end = 0.0, 1.0
    for direction, distance in (
        (-dx, x0), (dx, Matrix.width - 1 - x0),
        (-dy, y0), (dy, Matrix.height - 1 - y0),
    ):
        if direction == 0:
            if distance < 0:
                return None
            continue
        ratio = distance / direction
        if direction < 0:
            if ratio > end:
                return None
            start = max(start, ratio)
        else:
            if ratio < start:
                return None
            end = min(end, ratio)
    return (
        x0 + start * dx, y0 + start * dy,
        x0 + end * dx, y0 + end * dy,
    )


def draw_geographic_lines(
    matrix: Matrix,
    polylines: tuple[
        tuple[float, float, float, float, tuple[tuple[float, float], ...]], ...
    ],
    latitude: float, longitude: float,
    horizontal_radius_miles: float, vertical_radius_miles: float,
    miles_per_degree: float, longitude_scale: float,
    *, color: RGB = MAP_OUTLINE,
) -> None:
    """Project and draw geographic lines intersecting the overview window."""
    min_latitude = latitude - vertical_radius_miles / miles_per_degree
    max_latitude = latitude + vertical_radius_miles / miles_per_degree
    min_longitude = longitude - horizontal_radius_miles / longitude_scale
    max_longitude = longitude + horizontal_radius_miles / longitude_scale

    def project(point: tuple[float, float]) -> tuple[float, float]:
        point_longitude, point_latitude = point
        return (
            64 + (point_longitude - longitude) * longitude_scale
            / horizontal_radius_miles * 64,
            32 - (point_latitude - latitude) * miles_per_degree
            / vertical_radius_miles * 32,
        )

    for min_lon, min_lat, max_lon, max_lat, points in polylines:
        if (max_lon < min_longitude or min_lon > max_longitude
                or max_lat < min_latitude or min_lat > max_latitude):
            continue
        previous = project(points[0])
        for point in points[1:]:
            current = project(point)
            clipped = _clip_line(*previous, *current)
            if clipped:
                matrix.line(*clipped, color)
            previous = current

class Display(Protocol):
    def render_waiting(self) -> None: ...
    def close(self) -> None: ...
    def render(self, frame: DisplayFrame) -> None: ...
    def render_matrix(self, matrix: Matrix) -> None: ...
    def render_overview(self, aircraft_with_colors: list[tuple[Aircraft, RGB]], latitude: float, longitude: float, radius_miles: float) -> None: ...
    def render_flight_list(self, flights: list[tuple[Aircraft, float, FlightMetadata]], *, highlights=None) -> None: ...

class MatrixDisplay:
    """Draw identical content for terminal and hardware outputs."""
    def render(self, frame: DisplayFrame) -> None:
        self.render_matrix(draw_matrix(frame, self.airline_color_overrides, self.airport_overrides))

    def render_overview(
        self, aircraft_with_colors: list[tuple[Aircraft, RGB]],
        latitude: float, longitude: float, radius_miles: float,
    ) -> None:
        self.render_matrix(draw_overview(
            aircraft_with_colors, latitude, longitude, radius_miles,
            details=self.map_details, position_stale_seconds=self.position_stale_seconds,
            background_brightness=self.map_background_brightness,
        ))

    def render_flight_list(
        self, flights: list[tuple[Aircraft, float, FlightMetadata]], *, highlights=None,
    ) -> None:
        self.render_matrix(draw_flight_list(flights, self.airline_color_overrides, self.airport_overrides,
                                           highlights=highlights))

    def render_waiting(self, title="WAITING FOR", detail="AIRCRAFT") -> None:
        matrix = Matrix()
        matrix.text(4, 22, title[:20], DIM)
        matrix.text(4, 34, detail[:20], WHITE)
        self.render_matrix(matrix)

    brightness = 100.0
    status_color = None
    api_error_width = 0
    map_background_brightness = 100
    map_details = False
    position_stale_seconds = 60
    airline_color_overrides = None
    airport_overrides = None
    render_count = 0
    last_render_at = None
    last_lit_pixels = 0

    def render_matrix(self, matrix: Matrix) -> None:
        if self.brightness != 100 or self.status_color is not None or self.api_error_width:
            output = Matrix()
            output.pixels = [list(row) for row in matrix.pixels]
            if self.status_color is not None:
                output.rect(127, 0, 1, 1, self.status_color)
            if self.api_error_width:
                output.rect(123, 0, self.api_error_width, self.api_error_width, (255, 0, 220))
            if self.brightness != 100:
                factor = self.brightness / 100
                output.pixels = [[tuple(round(channel * factor) for channel in color) for color in row]
                                 for row in output.pixels]
            matrix = output
        self._render_matrix(matrix)
        self.render_count += 1
        self.last_render_at = time.monotonic()
        self.last_lit_pixels = sum(any(color) for row in matrix.pixels for color in row)

    def debug_snapshot(self) -> dict[str, object]:
        """Small, credential-free summary for runtime logs and status files."""
        return {
            'backend': type(self).__name__,
            'renders': self.render_count,
            'lit_pixels': self.last_lit_pixels,
            'brightness': self.brightness,
        }

    def close(self) -> None:
        pass

    def _render_matrix(self, matrix: Matrix) -> None:
        raise NotImplementedError


class TerminalDisplay(MatrixDisplay):
    """Render square-looking RGB LEDs by using two terminal cells per pixel."""

    def __init__(self) -> None:
        log.debug('Terminal display initialized (stdout_tty=%s)', sys.stdout.isatty())

    def _render_matrix(self, matrix: Matrix) -> None:
        output = ["\x1b[2J\x1b[H"]
        for y in range(matrix.height):
            row = []
            for x in range(matrix.width):
                red, green, blue = matrix.pixels[y][x]
                # Monospace terminal cells are commonly ~2× taller than wide.
                # Doubling each horizontal cell makes a simulated LED square.
                row.append(f"\x1b[38;2;{red};{green};{blue}m██")
            output.append("".join(row) + "\x1b[0m\n")
        sys.stdout.write("".join(output))
        sys.stdout.flush()


class PanelDisplay(MatrixDisplay):
    """VSync-swapped rgbmatrix output for two chained 64×64 panels."""

    def __init__(self, config: AppConfig | None = None) -> None:
        # Keep terminal mode usable without Raspberry Pi packages installed.
        try:
            from PIL import Image
            from rgbmatrix import RGBMatrix, RGBMatrixOptions
        except ImportError as error:
            raise RuntimeError(
                "Panel mode requires hzeller's rgbmatrix Python bindings and Pillow: "
                "python3 -m pip install -r requirements-panel.txt (see README for build prerequisites)"
            ) from error
        config = config or AppConfig()
        options = RGBMatrixOptions()
        options.rows = 64
        options.cols = 64
        options.chain_length = 2
        options.parallel = 1
        options.hardware_mapping = config.led_hardware_mapping
        options.led_rgb_sequence = config.led_rgb_sequence
        options.gpio_slowdown = config.led_gpio_slowdown
        options.pwm_bits = config.led_pwm_bits
        options.pwm_dither_bits = config.led_pwm_dither_bits
        options.rp1_pio = int(config.led_rp1_pio)
        options.show_refresh_rate = config.led_show_refresh_rate
        # Brightness/schedules are applied once by MatrixDisplay to every scene.
        options.brightness = 100
        # Keep the explicitly chosen service user and its cache/config access.
        # Upstream otherwise switches a sudo-launched process to 'daemon'.
        options.drop_privileges = False
        self.image = Image.new('RGB', (Matrix.width, Matrix.height))
        self.matrix = RGBMatrix(options=options)
        self.canvas = self.matrix.CreateFrameCanvas()
        log.debug(
            'Panel display initialized (driver=rgbmatrix, geometry=%sx%s, mapping=%s, colors=%s, '
            'pwm_bits=%s, dither_bits=%s, gpio_slowdown=%s, rp1_pio=%s)',
            Matrix.width, Matrix.height, config.led_hardware_mapping, config.led_rgb_sequence,
            config.led_pwm_bits, config.led_pwm_dither_bits, config.led_gpio_slowdown, config.led_rp1_pio,
        )

    def _render_matrix(self, matrix: Matrix) -> None:
        if self.matrix is None:
            raise RuntimeError('Panel display is closed')
        self.image.putdata([pixel for row in matrix.pixels for pixel in row])
        # Bulk-copy RGB pixels in native code rather than 8192 Python SetPixel calls.
        self.canvas.SetImage(self.image)
        self.canvas = self.matrix.SwapOnVSync(self.canvas)

    def close(self) -> None:
        if self.matrix is not None:
            self.canvas.Clear()
            # Clear the active frame directly. Waiting for another VSync can
            # hang if the native refresh thread is stuck. The native destructor
            # also blanks the panel as it stops the refresh thread.
            self.matrix.Clear()
            # Releasing the native matrix stops its refresh thread and frees GPIO.
            self.canvas = None
            self.matrix = None
