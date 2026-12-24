"""Airline, manufacturer and service identities, plus local logo decoding."""
from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import struct
import zlib
RGB = tuple[int, int, int]

REGISTRATION_CALLSIGN = re.compile(r'N[0-9]{1,5}[A-Z]{0,2}')
FOREIGN_REGISTRATION_CALLSIGN = re.compile(r'(?:C-?[FGI][A-Z]{3}|X[ABC]-?[A-Z]{3}|D-?[A-Z]{4})')

# NetJets, Flexjet, Vista America, and Wheels Up Private Jets (FAA JO 7340.2).
ON_DEMAND_OPERATORS = frozenset({'EJA', 'LXJ', 'VJA', 'WUP'})


def is_registration_callsign(callsign: str, registration: str | None = None) -> bool:
    callsign = callsign.strip().upper()
    registration = (registration or '').strip().upper().replace('-', '')
    return bool(REGISTRATION_CALLSIGN.fullmatch(callsign) or FOREIGN_REGISTRATION_CALLSIGN.fullmatch(callsign)
                or (registration and callsign.replace('-', '') == registration))

@dataclass(frozen=True)
class AirlineBrand:
    name: str
    wordmark: str
    primary: RGB
    accent: RGB
    iata: str = ''
    display_color: RGB | None = None

# ICAO operator designators; the regional carriers are especially common near DC.
AIRLINES: dict[str, AirlineBrand] = {
    "AAL": AirlineBrand("American Airlines", "AMERICAN", (0, 82, 155), (196, 36, 47), 'AA'),
    "DAL": AirlineBrand("Delta Air Lines", "DELTA", (210, 32, 48), (40, 45, 70), 'DL', (155, 110, 255)),
    "UAL": AirlineBrand("United Airlines", "UNITED", (20, 20, 210), (20, 20, 210), 'UA'),
    "SWA": AirlineBrand("Southwest Airlines", "SOUTHWEST", (48, 90, 170), (255, 195, 0), 'WN'),
    "ASA": AirlineBrand("Alaska Airlines", "ALASKA", (0, 58, 112), (0, 160, 145), 'AS'),
    "JBU": AirlineBrand("JetBlue", "JETBLUE", (0, 68, 145), (85, 160, 220), 'B6'),
    "FFT": AirlineBrand("Frontier Airlines", "FRONTIER", (0, 122, 76), (120, 186, 70), 'F9'),
    "NKS": AirlineBrand("Spirit Airlines", "SPIRIT", (255, 216, 0), (35, 35, 35), 'NK', (255, 216, 0)),
    "RPA": AirlineBrand("Republic Airways", "REPUBLIC", (16, 63, 119), (92, 150, 205)),
    "ENY": AirlineBrand("Envoy Air", "ENVOY", (0, 82, 155), (196, 36, 47)),
    "PDT": AirlineBrand("Piedmont Airlines", "PIEDMONT", (11, 63, 126), (194, 35, 46)),
    "JIA": AirlineBrand("PSA Airlines", "PSA", (0, 90, 160), (220, 40, 55)),
    "ASH": AirlineBrand("Mesa Airlines", "MESA", (25, 60, 115), (210, 35, 50)),
    "SKW": AirlineBrand("SkyWest Airlines", "SKYWEST", (26, 66, 120), (90, 154, 210)),
    "EDV": AirlineBrand("Endeavor Air", "ENDEAVOR", (210, 32, 48), (40, 45, 70)),
    "FDX": AirlineBrand("FedEx", "FEDEX", (75, 35, 125), (255, 95, 30), 'FX'),
    "UPS": AirlineBrand("UPS", "UPS", (104, 69, 34), (255, 197, 65)),
    "GTI": AirlineBrand("Atlas Air", "ATLAS", (24, 77, 146), (235, 180, 35)),
    "CKS": AirlineBrand("Kalitta Air", "KALITTA", (193, 35, 43), (235, 235, 235)),
    "BAW": AirlineBrand("British Airways", "BRITISH", (30, 65, 130), (235, 105, 145), 'BA'),
    "AFR": AirlineBrand("Air France", "AIRFRANCE", (30, 60, 115), (245, 248, 250), 'AF'),
    "DLH": AirlineBrand("Lufthansa", "LUFTHANSA", (25, 55, 100), (255, 170, 0), 'LH'),
    "ACA": AirlineBrand("Air Canada", "AIRCANADA", (190, 20, 35), (255, 95, 60), 'AC'),
    "JZA": AirlineBrand("Jazz Aviation", "JAZZ", (190, 20, 35), (255, 140, 0), 'QK'),
    "KLM": AirlineBrand("KLM", "KLM", (0, 160, 220), (0, 200, 255), 'KL'),
    "VIR": AirlineBrand("Virgin Atlantic", "VIRGIN", (200, 20, 70), (220, 80, 210), 'VS'),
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
# use the following major-carrier brands for scheduled regional services.
# Multi-partner operators (notably RPA and SKW) stay unmodified: the feed has
# no marketing-carrier field with which to choose their individual flight brand.
MARKETING_CARRIERS = {
    "ENY": "AAL",  # Envoy Air -> American Eagle
    "PDT": "AAL",  # Piedmont Airlines -> American Eagle
    "JIA": "AAL",  # PSA Airlines -> American Eagle
    "EDV": "DAL",  # Endeavor Air -> Delta Connection
    "ASH": "UAL",  # Mesa Airlines -> United Express
    "JZA": "ACA",  # Jazz Aviation -> Air Canada Express (not Jazz charters)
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

# Military operator designators from FAA Order JO 7340.2, chapter 3.
INTERNATIONAL_MILITARY_OPERATORS = frozenset({'BAF', 'CFC', 'CTM', 'GAF', 'IAM', 'NAF', 'PLF', 'RFR'})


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


def is_military_flight(callsign: str, carrier: str) -> bool:
    callsign = callsign.strip().upper().replace(' ', '')
    if military_service_for_flight(callsign, carrier):
        return True
    if carrier.strip().upper() in INTERNATIONAL_MILITARY_OPERATORS:
        return True
    return (len(callsign) > 3 and callsign[3].isdigit()
            and callsign[:3] in INTERNATIONAL_MILITARY_OPERATORS)


# Exact matches precede family prefixes. In particular, C17 is not a Cessna C17x.
_MODEL_MANUFACTURERS = {
    "C17": "BOEING", "C30J": "LOCKHEED",
    "GA4C": "GULFSTREAM", "GA5C": "GULFSTREAM", "GA6C": "GULFSTREAM",
    "GA7C": "GULFSTREAM", "GA8C": "GULFSTREAM",
    "GL5T": "BOMBARDIER", "GL7T": "BOMBARDIER", "GLEX": "BOMBARDIER",
}


def manufacturer_for_aircraft_type(aircraft_type: str | None) -> ManufacturerBrand | None:
    """Map common ICAO aircraft type designators to their manufacturer."""
    aircraft_type = (aircraft_type or "").strip().upper()
    if not aircraft_type:
        return None
    if aircraft_type in _MODEL_MANUFACTURERS:
        return MANUFACTURERS[_MODEL_MANUFACTURERS[aircraft_type]]
    rules = (
        (("B190", "B350", "BE"), "BEECH"),
        (("B06", "B212", "B407", "B429"), "BELL"),
        (("C130", "C5M", "L101", "P3"), "LOCKHEED"),
        (("H60", "S61", "S76", "S92"), "SIKORSKY"),
        (("A1", "A2", "A3", "A4", "A5", "AS", "BCS", "EC"), "AIRBUS"),
        (("B3", "B7", "BLCF", "KC13", "KC46"), "BOEING"),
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
    operating_icao = operating_icao.strip().upper()
    return MARKETING_CARRIERS.get(operating_icao, operating_icao)


def airline_display_color(carrier: str, overrides=None) -> RGB:
    carrier = (carrier or '').strip().upper()
    if overrides and carrier in overrides:
        return tuple(overrides[carrier])
    brand = airline_for_callsign(carrier)
    return brand.display_color or brand.accent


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


FRIEND_COLOR: RGB = (97, 189, 219)
PRIORITY_COLOR: RGB = (255, 185, 65)


def friends_logo_path(config):
    """Find an optional local friends PNG beside the configuration."""
    if config is None or not config.friends_logo:
        return None
    root = Path(config.config).resolve().parent
    path = root / config.friends_logo
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            return None
        with path.open('rb') as image:
            header = image.read(24)
        if header[:16] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR':
            return None
        if not all(0 < dimension <= 512 for dimension in struct.unpack('>II', header[16:24])):
            return None
    except (OSError, struct.error):
        return None
    return path


def friends_logo(path):
    return _load_png_logo(path) if path is not None else None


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
