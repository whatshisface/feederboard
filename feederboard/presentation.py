"""Consistent passenger-facing identities and readable route labels."""
from functools import lru_cache
import json
from pathlib import Path
import re

from .airports import airport_label, airport_name
from .identity import AIRLINES, marketing_icao, military_service_for_flight


def normalize_ident(value):
    return str(value or '').strip().upper().replace(' ', '')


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
def airline_list_codes():
    """Local list abbreviations; unlisted carriers keep their official IATA code."""
    path = Path(__file__).with_name('assets') / 'airline_list_codes.json'
    aliases = json.loads(path.read_text(encoding='utf-8'))
    iata_codes = {brand.iata for brand in AIRLINES.values() if brand.iata}
    if (not isinstance(aliases, dict) or any(
            code not in iata_codes or not isinstance(label, str) or not re.fullmatch(r'[A-Z]{2}', label)
            for code, label in aliases.items())):
        raise ValueError('airline_list_codes.json must map known IATA codes to two uppercase letters')
    labels = [aliases.get(code, code) for code in iata_codes]
    if len(set(labels)) != len(labels):
        raise ValueError('airline_list_codes.json contains overlapping airline display codes')
    return aliases


def list_flight_ident(aircraft, metadata):
    """Format only the airline prefix; leave verified numbers and raw callsigns intact."""
    value = passenger_ident(aircraft, metadata)
    carrier = display_carrier(aircraft, metadata)
    brand = AIRLINES.get(carrier)
    if not brand or not brand.iata or military_service_for_flight(aircraft.callsign, carrier):
        return value
    match = re.fullmatch(re.escape(brand.iata) + r'([0-9][A-Z0-9]*)', value)
    if match:
        return airline_list_codes().get(brand.iata, brand.iata) + match[1]
    return value


def single_flight_ident(aircraft, metadata, logo_carrier=None):
    """Hide the prefix only when the rendered airline logo identifies it."""
    value = passenger_ident(aircraft, metadata)
    if not logo_carrier or not airline_ident(value):
        return value
    normalized = normalize_flight(value)
    match = re.fullmatch(r'([A-Z]{3}|[A-Z0-9]{2})([0-9][A-Z0-9]*)', normalized)
    if match and (match[1] == normalize_ident(logo_carrier)
                  or (len(match[1]) == 2 and airline_ident(metadata.marketed_ident))):
        # The carrier decision is shared with the rendered logo, including
        # carrier-only translations whose number still uses the feed fallback.
        return match[2]
    return value


def flight_aliases(aircraft, metadata=None):
    values = [aircraft.hex_id, aircraft.callsign]
    if metadata:
        values.extend([passenger_ident(aircraft, metadata), list_flight_ident(aircraft, metadata),
                       metadata.marketed_ident, *metadata.codeshares])
    return {normalize_flight(value) for value in values if value}


def route_label(origin, destination, airport_overrides=None):
    """Keep complete endpoints, including partial and unmapped ICAO routes."""
    if not origin and not destination:
        return '---'
    return f'{airport_label(origin, airport_overrides) or "???"}-{airport_label(destination, airport_overrides) or "???"}'


def flight_summary(aircraft, metadata, airport_overrides=None):
    carrier = display_carrier(aircraft, metadata)
    brand = AIRLINES.get(carrier)
    labels = dict(provider_ident='Verified flight number', commercial_number='Verified flight number',
                  fr24_backfill='Verified flight number (FR24 backfill)',
                  codeshare='Codeshare', parent_rule='Parent carrier',
                  ambiguous_number='Multiple flight numbers', ambiguous_codeshares='Multiple carriers',
                  operating_ident='Operating flight', provider_carrier='Carrier only')
    identity = labels.get(metadata.identity_basis, 'Carrier translation (operating number)')
    if not airline_ident(metadata.marketed_ident) and carrier != normalize_ident(aircraft.callsign)[:3]:
        identity = 'Carrier translation (operating number)'
    return dict(flight=passenger_ident(aircraft, metadata), callsign=aircraft.callsign,
                hex_id=aircraft.hex_id, airline=brand.name if brand else carrier or 'Unknown',
                route=route_label(metadata.origin, metadata.destination, airport_overrides),
                origin_name=airport_name(metadata.origin), destination_name=airport_name(metadata.destination),
                identity=identity)
