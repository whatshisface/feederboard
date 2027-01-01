"""Consistent passenger-facing identities and readable route labels."""
from functools import lru_cache
import json
import math
from pathlib import Path
import re

from .airports import airport_code, airport_label, airport_name
from .identity import (
    AIRLINES, ASSET_DIRECTORY, MANUFACTURERS, MILITARY_SERVICES,
    airline_display_color, is_registration_callsign, manufacturer_for_aircraft_type, marketing_icao,
    military_service_for_flight,
)

LIST_FLIGHT_NUMBER = re.compile(r'([A-Z]{3}|[A-Z0-9]{2})([0-9][A-Z0-9]{0,5})')


def normalize_ident(value):
    return str(value or '').strip().upper().replace(' ', '')


@lru_cache(maxsize=1)
def aircraft_type_labels():
    """Curated display names keyed by exact aircraft type designator."""
    path = Path(__file__).with_name('assets') / 'aircraft_type_labels.json'
    return json.loads(path.read_text(encoding='utf-8'))


def aircraft_type_label(aircraft_type: str | None) -> str:
    code = (aircraft_type or '').strip().upper()
    return aircraft_type_labels().get(code, code)


def airline_ident(value):
    """Accept full ICAO/IATA flight identifiers, never a carrier alone."""
    value = normalize_ident(value)
    if re.fullmatch(r'(?:[A-Z]{3}|[A-Z]{2})[0-9][A-Z0-9]{0,5}', value):
        return value
    # Alphanumeric IATA codes must be known, so N123AB stays a registration.
    if (any(brand.iata and value.startswith(brand.iata) for brand in AIRLINES.values())
            and re.fullmatch(r'[A-Z0-9]{2}[0-9][A-Z0-9]{0,5}', value)):
        return value
    return None


def normalize_flight(value):
    """Compare known IATA/ICAO aliases without rewriting flight numbers."""
    value = normalize_ident(value)
    if len(value) > 2 and value[2].isdigit():
        for icao, brand in AIRLINES.items():
            if brand.iata and value.startswith(brand.iata):
                return icao + value[2:]
    return value


def _flight_parts(value):
    ident = airline_ident(value)
    if not ident:
        return None
    match = re.fullmatch(r'([A-Z]{3}|[A-Z0-9]{2})([0-9][A-Z0-9]*)', normalize_flight(ident))
    return (match[1], match[2]) if match else None


def display_carrier(aircraft, metadata):
    """One marketed-carrier decision shared by labels, logos, and colors."""
    operating = normalize_ident(aircraft.callsign)[:3]
    carrier = normalize_ident(metadata.marketing_icao)
    commercial = _flight_parts(metadata.marketed_ident)
    # A complete marketed ident can correct older operator-only branding.
    if commercial and len(commercial[0]) == 3 and commercial[0] != operating:
        return commercial[0]
    if not re.fullmatch(r'[A-Z]{3}', carrier):
        carrier = operating if re.fullmatch(r'[A-Z]{3}', operating) else ''
    # An explicit commercial operator identity (e.g. a QK Jazz charter) wins
    # over scheduled-service defaults. Otherwise apply known parent mappings.
    return carrier if commercial else marketing_icao(carrier)


def passenger_ident(aircraft, metadata):
    """Always use a known marketed carrier; prefer its verified full number."""
    callsign = normalize_ident(aircraft.callsign)
    carrier = display_carrier(aircraft, metadata)
    if military_service_for_flight(callsign, carrier):
        return callsign or normalize_ident(metadata.registration) or aircraft.hex_id
    value = airline_ident(metadata.marketed_ident) or callsign
    parts = _flight_parts(value)
    brand = AIRLINES.get(carrier)
    if parts and carrier:
        # A carrier-only cache entry still controls the visible airline. Its
        # operating-number fallback is not stored as a verified commercial id.
        return (brand.iata if brand and brand.iata else carrier) + parts[1]
    return value or normalize_ident(metadata.registration) or aircraft.hex_id


@lru_cache(maxsize=1)
def airline_iata_codes():
    """Use the bundled list reference with the app's explicit carrier definitions."""
    path = Path(__file__).with_name('assets') / 'airline_iata_codes.json'
    reference = json.loads(path.read_text(encoding='utf-8'))['airlines']
    reference.update({icao: brand.iata for icao, brand in AIRLINES.items() if brand.iata})
    return reference


@lru_cache(maxsize=1)
def known_iata_codes():
    return frozenset(airline_iata_codes().values())


@lru_cache(maxsize=1)
def airline_list_codes():
    """Local display aliases keyed by IATA or ICAO designator."""
    path = Path(__file__).with_name('assets') / 'airline_list_codes.json'
    aliases = json.loads(path.read_text(encoding='utf-8'))
    iata_codes = {brand.iata for brand in AIRLINES.values() if brand.iata}
    if (not isinstance(aliases, dict) or any(
            (code not in known_iata_codes() and not re.fullmatch(r'[A-Z]{3}', code))
            or not isinstance(label, str) or not re.fullmatch(r'[A-Z]{2}', label)
            for code, label in aliases.items())):
        raise ValueError('airline_list_codes.json must map known IATA or three-letter ICAO codes to two uppercase letters')
    labels = [aliases.get(code, code) for code in iata_codes | aliases.keys()]
    if len(set(labels)) != len(labels):
        raise ValueError('airline_list_codes.json contains overlapping airline display codes')
    return aliases


def list_flight_ident(aircraft, metadata, *, use_aliases=True):
    """Format airline flight numbers with a local alias or a two-character IATA code."""
    callsign = normalize_ident(aircraft.callsign)
    registration = normalize_ident(metadata.registration)
    carrier = display_carrier(aircraft, metadata)
    if military_service_for_flight(callsign, carrier):
        return callsign or registration or aircraft.hex_id

    commercial = LIST_FLIGHT_NUMBER.fullmatch(normalize_ident(metadata.marketed_ident))
    if commercial and len(commercial[1]) == 2 and commercial[1] not in known_iata_codes():
        commercial = None
    if not commercial and is_registration_callsign(callsign, registration):
        return callsign
    match = commercial or LIST_FLIGHT_NUMBER.fullmatch(callsign)
    if not match:
        return callsign or registration or aircraft.hex_id

    prefix, number = match.groups()
    iata = airline_iata_codes().get(carrier)
    if prefix in known_iata_codes() and (commercial or not iata):
        if commercial and prefix != iata:
            carrier = ''
        iata = prefix
    if use_aliases:
        aliases = airline_list_codes()
        iata = aliases.get(carrier) or aliases.get(iata, iata)
    return iata + number if iata else registration or aircraft.hex_id


def flight_aliases(aircraft, metadata=None):
    values = [aircraft.hex_id, aircraft.callsign]
    if metadata:
        values.extend([passenger_ident(aircraft, metadata), list_flight_ident(aircraft, metadata),
                       list_flight_ident(aircraft, metadata, use_aliases=False),
                       metadata.marketed_ident, *metadata.codeshares])
    return {normalize_flight(value) for value in values if value}


def route_label(origin, destination, airport_overrides=None):
    """Keep known endpoint labels, including unmapped ICAO codes on partial routes."""
    origin = airport_label(origin, airport_overrides)
    destination = airport_label(destination, airport_overrides)
    if not origin and not destination:
        return '---'
    return f'{origin or "???"}-{destination or "???"}'


def flight_summary(aircraft, metadata, airport_overrides=None, *, distance=None,
                   bearing=None, color_overrides=None, operator_name=None):
    """Serialize cached identity and telemetry without fetching provider data.

    Optional geometry is supplied by the caller's existing nearest selection;
    no receiver location is inferred when it is unavailable.
    """
    carrier = display_carrier(aircraft, metadata)
    brand = AIRLINES.get(carrier)
    labels = dict(provider_ident='Verified flight number', commercial_number='Verified flight number',
                  codeshare='Codeshare', parent_rule='Parent carrier',
                  ambiguous_number='Multiple flight numbers', ambiguous_codeshares='Multiple carriers',
                  operating_ident='Operating flight', provider_carrier='Carrier only')
    translation = 'Carrier translation (operating number)'
    if airline_ident(metadata.marketed_ident):
        identity = labels.get(metadata.identity_basis, 'Marketed flight number')
    elif carrier != normalize_ident(aircraft.callsign)[:3]:
        identity = translation
    else:
        identity = labels.get(metadata.identity_basis, translation)
    return dict(flight=passenger_ident(aircraft, metadata), callsign=aircraft.callsign,
                hex_id=aircraft.hex_id, airline=brand.name if brand else operator_name or carrier or 'Unknown',
                route=route_label(metadata.origin, metadata.destination, airport_overrides),
                origin_name=airport_name(metadata.origin), destination_name=airport_name(metadata.destination),
                identity=identity, **flight_telemetry(
                    aircraft, metadata, carrier, distance, bearing, color_overrides))


def flight_telemetry(aircraft, metadata, carrier, distance, bearing, color_overrides):
    def finite(value):
        return value if value is not None and math.isfinite(value) else None

    service = military_service_for_flight(aircraft.callsign, carrier)
    manufacturer = manufacturer_for_aircraft_type(metadata.aircraft_type)
    logo_key = (carrier if not service and re.fullmatch(r'[A-Z]{3}', carrier)
                and (ASSET_DIRECTORY / f'{carrier}.png').is_file() else None)
    return dict(
        list_flight=list_flight_ident(aircraft, metadata), airline_icao=carrier,
        logo_key=logo_key,
        manufacturer_key=next((key for key, value in MANUFACTURERS.items()
                               if value == manufacturer), None),
        service_key=next((key for key, value in MILITARY_SERVICES.items()
                          if value == service), None),
        aircraft_type=metadata.aircraft_type, registration=metadata.registration,
        origin=airport_code(metadata.origin), destination=airport_code(metadata.destination),
        latitude=finite(aircraft.latitude), longitude=finite(aircraft.longitude),
        altitude_ft=finite(aircraft.altitude_ft), speed_kts=finite(aircraft.groundspeed_kts),
        track_deg=finite(aircraft.track_deg), vertical_rate_fpm=finite(aircraft.vertical_rate_fpm),
        on_ground=aircraft.on_ground, distance_nm=finite(distance), bearing_deg=finite(bearing),
        last_seen=aircraft.last_seen.isoformat(),
        position_seen=aircraft.position_seen.isoformat() if aircraft.position_seen else None,
        color=service.accent if service else airline_display_color(carrier, color_overrides),
    )
