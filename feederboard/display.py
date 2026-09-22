"""Terminal simulation of a 128×64 RGB LED matrix."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
import struct
import sys
import zlib
from typing import Protocol

from .models import Aircraft, DisplayFrame

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)
WHITE: RGB = (245, 248, 250)
DIM: RGB = (110, 132, 150)

@dataclass(frozen=True)
class AirlineBrand:
    name: str
    wordmark: str
    primary: RGB
    accent: RGB

# ICAO operator designators; the regional carriers are especially common near DC.
AIRLINES: dict[str, AirlineBrand] = {
    "AAL": AirlineBrand("American Airlines", "AMERICAN", (0, 82, 155), (196, 36, 47)),
    "DAL": AirlineBrand("Delta Air Lines", "DELTA", (210, 32, 48), (40, 45, 70)),
    "UAL": AirlineBrand("United Airlines", "UNITED", (0, 95, 180), (0, 150, 195)),
    "SWA": AirlineBrand("Southwest Airlines", "SOUTHWEST", (48, 90, 170), (255, 195, 0)),
    "ASA": AirlineBrand("Alaska Airlines", "ALASKA", (0, 58, 112), (0, 160, 145)),
    "JBU": AirlineBrand("JetBlue", "JETBLUE", (0, 68, 145), (85, 160, 220)),
    "FFT": AirlineBrand("Frontier Airlines", "FRONTIER", (0, 122, 76), (120, 186, 70)),
    "NKS": AirlineBrand("Spirit Airlines", "SPIRIT", (255, 216, 0), (35, 35, 35)),
    "RPA": AirlineBrand("Republic Airways", "REPUBLIC", (16, 63, 119), (92, 150, 205)),
    "ENY": AirlineBrand("Envoy Air", "ENVOY", (0, 82, 155), (196, 36, 47)),
    "PDT": AirlineBrand("Piedmont Airlines", "PIEDMONT", (11, 63, 126), (194, 35, 46)),
    "JIA": AirlineBrand("PSA Airlines", "PSA", (0, 90, 160), (220, 40, 55)),
    "ASH": AirlineBrand("Mesa Airlines", "MESA", (25, 60, 115), (210, 35, 50)),
    "SKW": AirlineBrand("SkyWest Airlines", "SKYWEST", (26, 66, 120), (90, 154, 210)),
    "EDV": AirlineBrand("Endeavor Air", "ENDEAVOR", (210, 32, 48), (40, 45, 70)),
    "FDX": AirlineBrand("FedEx", "FEDEX", (75, 35, 125), (255, 95, 30)),
    "UPS": AirlineBrand("UPS", "UPS", (104, 69, 34), (255, 197, 65)),
    "GTI": AirlineBrand("Atlas Air", "ATLAS", (24, 77, 146), (235, 180, 35)),
    "CKS": AirlineBrand("Kalitta Air", "KALITTA", (193, 35, 43), (235, 235, 235)),
}
UNKNOWN_AIRLINE = AirlineBrand("Unknown operator", "FLIGHT", (90, 150, 205), (150, 190, 220))
ASSET_DIRECTORY = Path(__file__).with_name("assets") / "airline-logos" / "flightaware_logos"

# SBS/BaseStation callsigns identify the operating airline. These operators
# exclusively advertise under the following major-carrier regional brands.
# Multi-partner operators (notably RPA and SKW) stay unmodified: the feed has
# no marketing-carrier field with which to choose their individual flight brand.
MARKETING_CARRIERS = {
    "ENY": "AAL",  # Envoy Air -> American Eagle
    "PDT": "AAL",  # Piedmont Airlines -> American Eagle
    "JIA": "AAL",  # PSA Airlines -> American Eagle
    "EDV": "DAL",  # Endeavor Air -> Delta Connection
    "ASH": "UAL",  # Mesa Airlines -> United Express
}

def airline_for_callsign(callsign: str | None) -> AirlineBrand:
    """Resolve a callsign's three-letter ICAO prefix to a display brand."""
    return AIRLINES.get((callsign or "").strip().upper()[:3], UNKNOWN_AIRLINE)


def marketing_icao(operating_icao: str) -> str:
    """Return the advertised carrier code when the operator has one parent."""
    return MARKETING_CARRIERS.get(operating_icao, operating_icao)


@lru_cache(maxsize=None)
def operator_logo(icao: str) -> tuple[int, int, tuple[RGB, ...]] | None:
    """Load an ICAO-named FlightAware PNG from the complete vendored set."""
    if len(icao) != 3 or not icao.isalpha():
        return None
    path = ASSET_DIRECTORY / f"{icao.upper()}.png"
    try:
        data = path.read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        chunks: dict[bytes, list[bytes]] = {}
        offset = 8
        while offset < len(data):
            length = struct.unpack_from(">I", data, offset)[0]
            kind = data[offset + 4:offset + 8]
            chunks.setdefault(kind, []).append(data[offset + 8:offset + 8 + length])
            offset += length + 12
        width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunks[b"IHDR"][0])
        if compression or filtering or interlace or color_type not in {3, 6} or bit_depth not in {4, 8}:
            return None
        bytes_per_pixel = 4 if color_type == 6 else 1
        packed_row_size = (width * bit_depth + 7) // 8 if color_type == 3 else width * 4
        raw = zlib.decompress(b"".join(chunks[b"IDAT"]))
        rows: list[bytes] = []
        previous = bytearray(packed_row_size)
        cursor = 0
        for _ in range(height):
            filter_type = raw[cursor]
            cursor += 1
            row = bytearray(raw[cursor:cursor + packed_row_size])
            cursor += packed_row_size
            for index in range(len(row)):
                left = row[index - bytes_per_pixel] if index >= bytes_per_pixel else 0
                up = previous[index]
                upper_left = previous[index - bytes_per_pixel] if index >= bytes_per_pixel else 0
                if filter_type == 1:
                    row[index] = (row[index] + left) & 0xFF
                elif filter_type == 2:
                    row[index] = (row[index] + up) & 0xFF
                elif filter_type == 3:
                    row[index] = (row[index] + (left + up) // 2) & 0xFF
                elif filter_type == 4:
                    prediction = left + up - upper_left
                    candidates = (abs(prediction - left), abs(prediction - up), abs(prediction - upper_left))
                    row[index] = (row[index] + (left, up, upper_left)[candidates.index(min(candidates))]) & 0xFF
                elif filter_type != 0:
                    return None
            rows.append(bytes(row))
            previous = row
        palette = chunks.get(b"PLTE", [b""])[0]
        transparency = chunks.get(b"tRNS", [b""])[0]
        pixels: list[RGB] = []
        for row in rows:
            for column in range(width):
                if color_type == 6:
                    red, green, blue, alpha = row[column * 4:column * 4 + 4]
                else:
                    index = row[column] if bit_depth == 8 else (row[column // 2] >> (4 if column % 2 == 0 else 0)) & 0x0F
                    red, green, blue = palette[index * 3:index * 3 + 3]
                    alpha = transparency[index] if index < len(transparency) else 255
                pixels.append((red * alpha // 255, green * alpha // 255, blue * alpha // 255))
        return width, height, tuple(pixels)
    except (KeyError, OSError, struct.error, ValueError, zlib.error):
        return None


def flight_number(callsign: str | None, fallback: str) -> str:
    """Remove a recognized operator prefix, retaining unknown callsigns intact."""
    value = (callsign or "").strip().upper()
    prefix = value[:3]
    return value[3:] if len(value) > 3 and prefix in AIRLINES else value or fallback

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

def build_frame(
    aircraft: Aircraft, distance: float, bearing: float | None = None,
    marketing_carrier: str | None = None, origin: str | None = None,
    destination: str | None = None, aircraft_type: str | None = None,
) -> DisplayFrame:
    altitude = f"{aircraft.altitude_ft:,} FT" if aircraft.altitude_ft is not None else "ALT UNKNOWN"
    speed = f"{aircraft.groundspeed_kts:.0f} KT" if aircraft.groundspeed_kts is not None else "SPD UNKNOWN"
    heading = f"HDG {aircraft.track_deg:03.0f}" if aircraft.track_deg is not None else "HDG ---"
    state = "GROUND" if aircraft.on_ground else "AIRBORNE" if aircraft.on_ground is False else "UNKNOWN"
    return DisplayFrame(
        aircraft, distance, (altitude, speed, heading, state), bearing,
        marketing_carrier, origin, destination, aircraft_type,
    )


def draw_bearing_arrow(
    matrix: Matrix, center_x: int, center_y: int, bearing: float | None,
    color: RGB, radius: int = 8,
) -> None:
    """Draw a standalone true-north-referenced arrow toward the aircraft."""
    if bearing is None:
        return
    radians = math.radians(bearing)
    direction_x, direction_y = math.sin(radians), -math.cos(radians)
    for step in range(radius - 1):
        matrix.rect(round(center_x + direction_x * step), round(center_y + direction_y * step), 1, 1, color)
    tip_x, tip_y = center_x + direction_x * (radius - 1), center_y + direction_y * (radius - 1)
    for angle_offset in (2.45, -2.45):
        wing_x, wing_y = math.sin(radians + angle_offset), -math.cos(radians + angle_offset)
        for step in range(max(4, radius // 2 + 1)):
            matrix.rect(round(tip_x + wing_x * step), round(tip_y + wing_y * step), 1, 1, color)

def draw_matrix(frame: DisplayFrame) -> Matrix:
    matrix = Matrix()
    aircraft = frame.aircraft
    icao = (aircraft.callsign or "").strip().upper()[:3]
    display_icao = frame.marketing_icao or marketing_icao(icao)
    brand = airline_for_callsign(display_icao)
    logo = operator_logo(display_icao)
    flight = flight_number(aircraft.callsign, aircraft.hex_id)[:9]
    flight_scale = 2 if len(flight) <= 4 else 1
    route = f"{frame.origin}-{frame.destination}" if frame.origin and frame.destination else "ROUTE ---"
    aircraft_type = frame.aircraft_type or "----"
    flight_end = 46 + len(flight) * 6 * flight_scale
    route_end = 46 + min(len(route), 9) * 6
    arrow_radius = 14
    # Flight, route, type, and whole-NM distance all end no later than x=98.
    # Anchor the arrow at x=113 to preserve one dark LED column (x=99)
    # between it and the text, while using the rest of the right margin.
    arrow_x = 127 - arrow_radius

    matrix.rect(0, 0, matrix.width, 2, brand.accent)
    if logo:
        matrix.logo(logo, 2, 3, 38, 38)
        draw_bearing_arrow(matrix, arrow_x, 22, frame.bearing_deg, brand.accent, radius=arrow_radius)
    else:
        # The large logo panel becomes a clear direction indicator when no
        # airline identity can be resolved from the callsign/logo collection.
        draw_bearing_arrow(matrix, 21, 21, frame.bearing_deg, brand.accent, radius=14)
    matrix.text(46, 4, flight, WHITE, flight_scale)
    matrix.text(46, 22, route[:9], brand.primary)
    matrix.text(46, 31, aircraft_type[:6], WHITE)
    matrix.text(76, 31, f"{frame.distance_nm:.0f}NM", brand.accent)
    matrix.rect(0, 42, matrix.width, 1, brand.primary)
    altitude = f"ALT {aircraft.altitude_ft:,}" if aircraft.altitude_ft is not None else "ALT ---"
    speed = f"SPD {aircraft.groundspeed_kts:.0f}" if aircraft.groundspeed_kts is not None else "SPD ---"
    heading = f"HDG {aircraft.track_deg:03.0f}" if aircraft.track_deg is not None else "HDG ---"
    vertical_rate = f"VR {aircraft.vertical_rate_fpm:+,}" if aircraft.vertical_rate_fpm is not None else "VR ---"
    matrix.text(4, 46, altitude, DIM)
    matrix.text(68, 46, speed, DIM)
    matrix.text(4, 55, heading, DIM)
    matrix.text(68, 55, vertical_rate, DIM)
    return matrix


def draw_overview(
    aircraft_with_colors: list[tuple[Aircraft, RGB]], latitude: float, longitude: float,
    horizontal_radius_miles: float, vertical_radius_miles: float,
) -> Matrix:
    """Draw a full-screen north-up map with independent horizontal/vertical range."""
    matrix = Matrix()
    center_x, center_y = 64, 32
    matrix.rect(center_x - 1, center_y - 1, 3, 3, WHITE)  # configured display location
    miles_per_degree = 60 * 1.15078
    longitude_scale = miles_per_degree * math.cos(math.radians(latitude))
    for aircraft, color in aircraft_with_colors:
        if aircraft.latitude is None or aircraft.longitude is None:
            continue
        north_miles = (aircraft.latitude - latitude) * miles_per_degree
        east_miles = (aircraft.longitude - longitude) * longitude_scale
        if abs(north_miles) > vertical_radius_miles or abs(east_miles) > horizontal_radius_miles:
            continue
        x = round(center_x + east_miles / horizontal_radius_miles * 64)
        y = round(center_y - north_miles / vertical_radius_miles * 32)
        matrix.rect(x, y, 2, 2, color)
    return matrix

class Display(Protocol):
    def render(self, frame: DisplayFrame) -> None: ...
    def render_overview(self, aircraft_with_colors: list[tuple[Aircraft, RGB]], latitude: float, longitude: float, horizontal_radius_miles: float, vertical_radius_miles: float) -> None: ...

class TerminalDisplay:
    """Render square-looking RGB LEDs by using two terminal cells per pixel."""
    def render(self, frame: DisplayFrame) -> None:
        self._render_matrix(draw_matrix(frame))

    def render_overview(self, aircraft_with_colors: list[tuple[Aircraft, RGB]], latitude: float, longitude: float, horizontal_radius_miles: float, vertical_radius_miles: float) -> None:
        self._render_matrix(draw_overview(aircraft_with_colors, latitude, longitude, horizontal_radius_miles, vertical_radius_miles))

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
