"""Shared rendering and output adapters for a 128×64 RGB LED matrix."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import struct
import sys
import zlib
from typing import Protocol

from .models import Aircraft, DisplayFrame, FlightMetadata

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)
WHITE: RGB = (245, 248, 250)
DIM: RGB = (110, 132, 150)
MAP_OUTLINE: RGB = (1, 3, 4)
AIRPORT_RUNWAY: RGB = (55, 72, 80)
AIRPORT_RUNWAY_SCALE = 1.6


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
LOGO_ROOT = Path(__file__).with_name("assets") / "airline-logos"
ASSET_DIRECTORY = LOGO_ROOT / "flightaware_logos"
COASTLINE_PATH = Path(__file__).with_name("assets") / "ne_50m_coastline.geojson"
STATE_BOUNDARIES_PATH = (
    Path(__file__).with_name("assets")
    / "ne_50m_admin_1_states_provinces_lines.geojson"
)
MAJOR_AIRPORT_RUNWAYS_PATH = Path(__file__).with_name("assets") / "major_airport_runways.json"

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


@dataclass(frozen=True)
class ManufacturerBrand:
    name: str
    wordmark: str
    logo_path: Path | None = None


@dataclass(frozen=True)
class MilitaryService:
    name: str
    wordmark: str
    primary: RGB
    accent: RGB
    logo_path: Path | None = None


MANUFACTURERS = {
    "AIRBUS": ManufacturerBrand("Airbus", "AIRBUS", LOGO_ROOT / "radarbox_logos" / "AIB.png"),
    "ATR": ManufacturerBrand("ATR", "ATR"),
    "BEECH": ManufacturerBrand("Beechcraft", "BEECH"),
    "BELL": ManufacturerBrand("Bell", "BELL"),
    "BOEING": ManufacturerBrand("Boeing", "BOEING", ASSET_DIRECTORY / "BOE.png"),
    "BOMBARDIER": ManufacturerBrand("Bombardier", "BOMB", LOGO_ROOT / "radarbox_banners" / "BBA.png"),
    "CESSNA": ManufacturerBrand("Cessna", "CESSNA"),
    "CIRRUS": ManufacturerBrand("Cirrus", "CIRRUS"),
    "DAHER": ManufacturerBrand("Daher", "DAHER"),
    "DASSAULT": ManufacturerBrand("Dassault", "DASSLT"),
    "DIAMOND": ManufacturerBrand("Diamond", "DIAMND"),
    "EMBRAER": ManufacturerBrand("Embraer", "EMBR", LOGO_ROOT / "fr24_banners" / "EMB.png"),
    "GULFSTREAM": ManufacturerBrand("Gulfstream", "GULF", LOGO_ROOT / "fr24_banners" / "GLF.png"),
    "HAWKER": ManufacturerBrand("Hawker", "HAWKER"),
    "LEARJET": ManufacturerBrand("Learjet", "LEAR"),
    "LOCKHEED": ManufacturerBrand("Lockheed Martin", "LOCKHD"),
    "PILATUS": ManufacturerBrand("Pilatus", "PILAT"),
    "PIPER": ManufacturerBrand("Piper", "PIPER"),
    "SIKORSKY": ManufacturerBrand("Sikorsky", "SIKORS"),
}

MILITARY_SERVICES = {
    "AIR_FORCE": MilitaryService(
        "U.S. Air Force", "USAF", (0, 85, 135), (150, 190, 220),
        LOGO_ROOT / "radarbox_logos" / "RCH.png",
    ),
    "ARMY": MilitaryService("U.S. Army", "ARMY", (255, 204, 1), (245, 248, 250)),
    "NAVY": MilitaryService("U.S. Navy", "NAVY", (246, 180, 14), (10, 55, 130)),
    "MARINES": MilitaryService("U.S. Marine Corps", "USMC", (196, 18, 48), (255, 204, 0)),
    "COAST_GUARD": MilitaryService("U.S. Coast Guard", "USCG", (0, 83, 138), (227, 24, 55)),
    "SPACE_FORCE": MilitaryService("U.S. Space Force", "USSF", (150, 190, 220), (85, 160, 220)),
}


def military_service_for_flight(
    callsign: str | None, carrier: str | None,
) -> MilitaryService | None:
    """Identify a U.S. military service only from distinctive flight identifiers."""
    callsign = (callsign or "").strip().upper().replace(" ", "")
    carrier = (carrier or "").strip().upper()
    if carrier in {"PAT", "JPA", "USR"} or callsign.startswith(("PAT", "JPA", "USARMY")):
        return MILITARY_SERVICES["ARMY"]
    if carrier == "CNV" or callsign.startswith(("CNV", "NAVY")):
        return MILITARY_SERVICES["NAVY"]
    if callsign.startswith(("MARINE", "USMC")):
        return MILITARY_SERVICES["MARINES"]
    if (callsign.startswith(("USCG", "COASTGUARD"))
            or len(callsign) == 5
            and callsign.startswith("C")
            and callsign[1:].isdigit()):
        return MILITARY_SERVICES["COAST_GUARD"]
    if callsign.startswith(("USSF", "SPACEFORCE")):
        return MILITARY_SERVICES["SPACE_FORCE"]
    if carrier in {"RCH", "SAM", "DOD"} or callsign.startswith(("RCH", "REACH", "SAM")):
        return MILITARY_SERVICES["AIR_FORCE"]
    return None


def manufacturer_for_aircraft_type(aircraft_type: str | None) -> ManufacturerBrand | None:
    """Map common ICAO aircraft type designators to their manufacturer."""
    aircraft_type = (aircraft_type or "").strip().upper()
    if not aircraft_type:
        return None
    rules = (
        (("B190", "B350", "BE"), "BEECH"),
        (("B06", "B212", "B407", "B429"), "BELL"),
        (("C130", "C5M", "L101", "P3"), "LOCKHEED"),
        (("H60", "S61", "S76", "S92"), "SIKORSKY"),
        (("A1", "A2", "A3", "A4", "A5", "AS", "BCS", "EC"), "AIRBUS"),
        (("B3", "B7", "BLCF", "C17", "KC13", "KC46"), "BOEING"),
        (("E1", "E2", "E3", "E5", "E7", "EMB", "ERJ"), "EMBRAER"),
        (("CRJ", "CL", "BD"), "BOMBARDIER"),
        (("C1", "C25", "C3", "C4", "C5", "C6", "C7"), "CESSNA"),
        (("PC",), "PILATUS"),
        (("GLF",), "GULFSTREAM"),
        (("F2", "F9", "FA"), "DASSAULT"),
        (("H25",), "HAWKER"),
        (("LJ",), "LEARJET"),
        (("TBM",), "DAHER"),
        (("PA",), "PIPER"),
        (("SR",), "CIRRUS"),
        (("DA",), "DIAMOND"),
        (("AT",), "ATR"),
    )
    return next((MANUFACTURERS[name] for prefixes, name in rules
                 if aircraft_type.startswith(prefixes)), None)


def airline_for_callsign(callsign: str | None) -> AirlineBrand:
    """Resolve a callsign's three-letter ICAO prefix to a display brand."""
    return AIRLINES.get((callsign or "").strip().upper()[:3], UNKNOWN_AIRLINE)


def marketing_icao(operating_icao: str) -> str:
    """Return the advertised carrier code when the operator has one parent."""
    return MARKETING_CARRIERS.get(operating_icao, operating_icao)


@lru_cache(maxsize=None)
def _load_png_logo(path: Path) -> tuple[int, int, tuple[RGB, ...]] | None:
    """Decode a palette or RGBA PNG without requiring Pillow at runtime."""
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


def operator_logo(icao: str) -> tuple[int, int, tuple[RGB, ...]] | None:
    """Load an ICAO-named FlightAware PNG from the complete vendored set."""
    if len(icao) != 3 or not icao.isalpha():
        return None
    return _load_png_logo(ASSET_DIRECTORY / f"{icao.upper()}.png")


def manufacturer_logo(
    manufacturer: ManufacturerBrand | None,
) -> tuple[int, int, tuple[RGB, ...]] | None:
    """Load a bundled manufacturer logo when one is available."""
    return _load_png_logo(manufacturer.logo_path) if manufacturer and manufacturer.logo_path else None


def military_logo(
    service: MilitaryService | None,
) -> tuple[int, int, tuple[RGB, ...]] | None:
    """Load a bundled service logo when one is available."""
    return _load_png_logo(service.logo_path) if service and service.logo_path else None


def flight_number(callsign: str | None, fallback: str) -> str:
    """Remove an operator prefix when its ICAO logo identifies the carrier."""
    value = (callsign or "").strip().upper()
    prefix = value[:3]
    return value[3:] if len(value) > 3 and operator_logo(prefix) else value or fallback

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
) -> DisplayFrame:
    altitude = f"{aircraft.altitude_ft:,} FT" if aircraft.altitude_ft is not None else "ALT UNKNOWN"
    speed = f"{aircraft.groundspeed_kts:.0f} KT" if aircraft.groundspeed_kts is not None else "SPD UNKNOWN"
    heading = f"HDG {aircraft.track_deg:03.0f}" if aircraft.track_deg is not None else "HDG ---"
    state = "GROUND" if aircraft.on_ground else "AIRBORNE" if aircraft.on_ground is False else "UNKNOWN"
    return DisplayFrame(
        aircraft, distance, (altitude, speed, heading, state), bearing,
        marketing_carrier, origin, destination, aircraft_type, registration,
    )


def draw_bearing_arrow(
    matrix: Matrix, center_x: int, center_y: int, bearing: float | None,
    color: RGB, radius: int = 8,
) -> None:
    """Draw an antialiased true-north-referenced arrow toward the aircraft."""
    if bearing is None:
        return
    radians = math.radians(bearing)
    direction_x, direction_y = math.sin(radians), -math.cos(radians)
    perpendicular_x, perpendicular_y = -direction_y, direction_x
    tip = (
        center_x + direction_x * (radius - 1),
        center_y + direction_y * (radius - 1),
    )
    head_length = max(4.0, radius * 0.45)
    head_half_width = max(3.0, radius * 0.32)
    head_base = (
        tip[0] - direction_x * head_length,
        tip[1] - direction_y * head_length,
    )
    left = (
        head_base[0] + perpendicular_x * head_half_width,
        head_base[1] + perpendicular_y * head_half_width,
    )
    right = (
        head_base[0] - perpendicular_x * head_half_width,
        head_base[1] - perpendicular_y * head_half_width,
    )
    shaft_start = (float(center_x), float(center_y))
    shaft_end = (
        head_base[0] + direction_x,
        head_base[1] + direction_y,
    )
    shaft_radius = 1.15

    def distance_to_shaft_squared(x: float, y: float) -> float:
        segment_x = shaft_end[0] - shaft_start[0]
        segment_y = shaft_end[1] - shaft_start[1]
        length_squared = segment_x * segment_x + segment_y * segment_y
        if length_squared == 0:
            return (x - shaft_start[0]) ** 2 + (y - shaft_start[1]) ** 2
        position = max(0.0, min(1.0, (
            (x - shaft_start[0]) * segment_x + (y - shaft_start[1]) * segment_y
        ) / length_squared))
        closest_x = shaft_start[0] + position * segment_x
        closest_y = shaft_start[1] + position * segment_y
        return (x - closest_x) ** 2 + (y - closest_y) ** 2

    def inside_head(x: float, y: float) -> bool:
        def edge(
            start: tuple[float, float], end: tuple[float, float],
        ) -> float:
            return (x - end[0]) * (start[1] - end[1]) - (start[0] - end[0]) * (y - end[1])

        sides = (edge(tip, left), edge(left, right), edge(right, tip))
        return not (any(side < 0 for side in sides) and any(side > 0 for side in sides))

    samples_per_axis = 4
    points = (shaft_start, shaft_end, tip, left, right)
    min_x = math.floor(min(point[0] for point in points) - shaft_radius - 1)
    max_x = math.ceil(max(point[0] for point in points) + shaft_radius + 1)
    min_y = math.floor(min(point[1] for point in points) - shaft_radius - 1)
    max_y = math.ceil(max(point[1] for point in points) + shaft_radius + 1)
    sample_count = samples_per_axis * samples_per_axis
    for y in range(min_y, max_y + 1):
        for x in range(min_x, max_x + 1):
            covered = 0
            for sample_y in range(samples_per_axis):
                for sample_x in range(samples_per_axis):
                    test_x = x + (sample_x + 0.5) / samples_per_axis - 0.5
                    test_y = y + (sample_y + 0.5) / samples_per_axis - 0.5
                    if (inside_head(test_x, test_y)
                            or distance_to_shaft_squared(test_x, test_y) <= shaft_radius ** 2):
                        covered += 1
            if covered:
                matrix.blend(x, y, color, covered / sample_count)


def draw_matrix(frame: DisplayFrame) -> Matrix:
    matrix = Matrix()
    aircraft = frame.aircraft
    icao = (aircraft.callsign or "").strip().upper()[:3]
    display_icao = frame.marketing_icao or marketing_icao(icao)
    service = military_service_for_flight(aircraft.callsign, display_icao)
    if service:
        brand = AirlineBrand(service.name, service.wordmark, service.primary, service.accent)
        logo = None
    else:
        brand = airline_for_callsign(display_icao)
        logo = operator_logo(display_icao)
    manufacturer = (
        manufacturer_for_aircraft_type(frame.aircraft_type)
        if not service and not logo else None
    )
    flight = flight_number(
        aircraft.callsign, frame.registration or aircraft.hex_id,
    )[:9]
    flight_scale = 2 if len(flight) <= 4 else 1
    route = f"{frame.origin}-{frame.destination}" if frame.origin and frame.destination else "ROUTE ---"
    aircraft_type = frame.aircraft_type or "----"
    arrow_radius = 14
    arrow_x = 127 - arrow_radius
    distance = f"{frame.distance_nm:.0f}NM"
    distance_width = len(distance) * 6 - 1
    distance_x = round(arrow_x - distance_width / 2)

    matrix.rect(0, 0, matrix.width, 2, brand.accent)
    if service:
        draw_military_mark(matrix, service, 2, 3, 38, 38)
    elif logo:
        matrix.logo(logo, 2, 3, 38, 38)
    elif manufacturer:
        draw_manufacturer_mark(matrix, manufacturer, 2, 3, 38, 38)
    draw_bearing_arrow(
        matrix, arrow_x, 16, frame.bearing_deg, brand.accent, radius=arrow_radius,
    )
    matrix.text(46, 4, flight, WHITE, flight_scale)
    matrix.text(46, 22, route[:9], brand.primary)
    matrix.text(46, 31, aircraft_type[:6], WHITE)
    matrix.text(distance_x, 31, distance, brand.accent)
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
    radius_miles: float,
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
        )
    if radius_miles <= 60:
        draw_major_airports(
            matrix, latitude, longitude, horizontal_radius_miles,
            vertical_radius_miles, miles_per_degree, longitude_scale,
        )
    matrix.rect(center_x - 1, center_y - 1, 2, 2, WHITE)  # configured display location
    for aircraft, color in aircraft_with_colors:
        if aircraft.latitude is None or aircraft.longitude is None:
            continue
        north_miles = (aircraft.latitude - latitude) * miles_per_degree
        east_miles = (aircraft.longitude - longitude) * longitude_scale
        if abs(north_miles) > vertical_radius_miles or abs(east_miles) > horizontal_radius_miles:
            continue
        x = round(center_x + east_miles / horizontal_radius_miles * 64)
        y = round(center_y - north_miles / vertical_radius_miles * 32)
        matrix.rect(x, y, 1, 1, intense_map_color(color))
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
            clipped = _clip_line(*endpoints)
            if clipped:
                matrix.crisp_line(*clipped, AIRPORT_RUNWAY)


def flight_list_identifier(aircraft: Aircraft, metadata: FlightMetadata) -> str:
    """Prefer a marketing callsign, then registration, then Mode S hex."""
    callsign = (aircraft.callsign or "").strip().upper()
    operating_icao = callsign[:3]
    marketing_carrier = (metadata.marketing_icao or "").strip().upper()
    is_airline_callsign = (
        len(callsign) > 3
        and operating_icao.isalpha()
        and callsign[3].isdigit()
        and not military_service_for_flight(callsign, marketing_carrier)
    )
    if is_airline_callsign and len(marketing_carrier) == 3 and marketing_carrier.isalpha():
        callsign = marketing_carrier + callsign[3:]
    return (
        callsign
        or (metadata.registration or "").strip().upper()
        or aircraft.hex_id.strip().upper()
    )[:7]


def flight_list_values(
    aircraft: Aircraft, distance: float, metadata: FlightMetadata,
) -> tuple[str, str, str, str]:
    """Format one nearby-flight row for the fixed-width LED columns."""
    route = (
        f"{metadata.origin}-{metadata.destination}"
        if metadata.origin and metadata.destination else "---"
    )[:7]
    distance_text = str(min(999, max(0, round(distance))))
    if aircraft.altitude_ft is None:
        altitude = "---"
    else:
        altitude_kft = aircraft.altitude_ft / 1000
        altitude = f"{altitude_kft:.1f}"
        if len(altitude) > 4:
            altitude = f"{altitude_kft:.0f}"
        if len(altitude) > 4:
            altitude = "999+" if altitude_kft > 0 else "-999"
    return flight_list_identifier(aircraft, metadata), route, distance_text, altitude


def flight_list_color(aircraft: Aircraft, metadata: FlightMetadata) -> RGB:
    """Match the airline accent used by the single-flight display's top line."""
    operating_icao = (aircraft.callsign or "").strip().upper()[:3]
    carrier = metadata.marketing_icao or marketing_icao(operating_icao)
    service = military_service_for_flight(aircraft.callsign, carrier)
    return service.accent if service else airline_for_callsign(carrier).accent


def draw_flight_list(
    flights: list[tuple[Aircraft, float, FlightMetadata]],
) -> Matrix:
    """Draw the five closest flights as a compact, cache-backed table."""
    matrix = Matrix()
    route_x, route_width = 44, 41
    matrix.text(0, 1, "IDENT", WHITE)
    matrix.text(route_x, 1, "ROUTE", WHITE)
    matrix.text(87, 1, "NM", WHITE)
    matrix.text(105, 1, "KFT", WHITE)
    matrix.rect(0, 9, matrix.width, 1, (35, 100, 150))

    for index, (aircraft, distance, metadata) in enumerate(flights[:5]):
        y = 12 + index * 10
        identifier, route, distance_text, altitude = flight_list_values(
            aircraft, distance, metadata,
        )
        color = flight_list_color(aircraft, metadata)
        matrix.text(0, y, identifier, color)
        matrix.text(
            route_x + (route_width - (len(route) * 6 - 1)) // 2,
            y, route, color,
        )
        matrix.text(87, y, distance_text, color)
        matrix.text(105, y, altitude, color)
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
                matrix.line(*clipped, MAP_OUTLINE)
            previous = current

class Display(Protocol):
    def render_waiting(self) -> None: ...
    def close(self) -> None: ...
    def render(self, frame: DisplayFrame) -> None: ...
    def render_matrix(self, matrix: Matrix) -> None: ...
    def render_overview(self, aircraft_with_colors: list[tuple[Aircraft, RGB]], latitude: float, longitude: float, radius_miles: float) -> None: ...
    def render_flight_list(self, flights: list[tuple[Aircraft, float, FlightMetadata]]) -> None: ...

class MatrixDisplay:
    """Draw identical content for terminal and hardware outputs."""
    def render(self, frame: DisplayFrame) -> None:
        self.render_matrix(draw_matrix(frame))

    def render_overview(
        self, aircraft_with_colors: list[tuple[Aircraft, RGB]],
        latitude: float, longitude: float, radius_miles: float,
    ) -> None:
        self.render_matrix(draw_overview(
            aircraft_with_colors, latitude, longitude, radius_miles,
        ))

    def render_flight_list(
        self, flights: list[tuple[Aircraft, float, FlightMetadata]],
    ) -> None:
        self.render_matrix(draw_flight_list(flights))

    def render_waiting(self) -> None:
        matrix = Matrix()
        matrix.text(4, 22, "WAITING FOR", DIM)
        matrix.text(4, 34, "AIRCRAFT", WHITE)
        self.render_matrix(matrix)

    def render_matrix(self, matrix: Matrix) -> None:
        self._render_matrix(matrix)

    def close(self) -> None:
        pass

    def _render_matrix(self, matrix: Matrix) -> None:
        raise NotImplementedError


class TerminalDisplay(MatrixDisplay):
    """Render square-looking RGB LEDs by using two terminal cells per pixel."""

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
    """Two daisy-chained 64×64 panels on the Adafruit Triple Matrix Bonnet."""

    def __init__(self) -> None:
        # Keep terminal mode usable without Raspberry Pi packages installed.
        try:
            import numpy as np
            import adafruit_blinka_raspberry_pi5_piomatter as piomatter
        except ImportError as error:
            raise RuntimeError(
                "Panel mode requires hardware dependencies: "
                "python3 -m pip install -r requirements-panel.txt"
            ) from error
        geometry = piomatter.Geometry(
            width=Matrix.width, height=Matrix.height, n_addr_lines=5,
            rotation=piomatter.Orientation.Normal,
        )
        self.framebuffer = np.zeros((Matrix.height, Matrix.width, 3), dtype=np.uint8)
        self.matrix = piomatter.PioMatter(
            colorspace=piomatter.Colorspace.RGB888Packed,
            pinout=piomatter.Pinout.Active3BGR,
            framebuffer=self.framebuffer, geometry=geometry,
        )

    def _render_matrix(self, matrix: Matrix) -> None:
        # Preserve the writable, contiguous buffer retained by PioMatter.
        self.framebuffer[:] = matrix.pixels
        self.matrix.show()

    def close(self) -> None:
        self.framebuffer[:] = 0
        self.matrix.show()
