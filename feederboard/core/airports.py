"""Offline airport labels shared by provider adapters and display formatting."""
from functools import lru_cache
import json
from pathlib import Path
import re


def airport_code(value):
    """Normalize a three- or four-character airport code, including local identifiers."""
    if isinstance(value, str):
        code = value.strip()
        if re.fullmatch(r'[A-Za-z0-9]{3,4}', code):
            return code.upper()
    return None


@lru_cache(maxsize=1)
def reference_airports():
    path = Path(__file__).with_name('assets') / 'airport_codes.json'
    return json.loads(path.read_text(encoding='utf-8'))['airports']


def airport_override(code, overrides=None):
    """Apply local labels to raw ICAO or already-cached IATA endpoints."""
    if overrides:
        if code in overrides:
            return overrides[code]
        for icao, label in overrides.items():
            entry = reference_airports().get(icao)
            if entry and entry[0] == code:
                return label
    return code


def airport_label(code, overrides=None):
    code = airport_code(code)
    if not code:
        return None
    if overrides:
        # A rendered override is a literal label, not another conversion input.
        if code in overrides.values():
            return code
        overridden = airport_override(code, overrides)
        if overridden != code:
            return overridden
    entry = reference_airports().get(code)
    return (entry[0] or code) if entry else code


def route_quality(origin, destination):
    """Rank routes by how much usable information they provide."""
    origin, destination = airport_label(origin), airport_label(destination)
    if origin and destination:
        return 3 if origin != destination else 1
    return 2 if origin or destination else 0


@lru_cache(maxsize=1)
def _airport_names():
    names = {}
    for code, (iata, name) in reference_airports().items():
        names[code] = name
        if iata:
            names.setdefault(iata, name)
    return names


def known_airport_code(value, cached_airport=None):
    """Validate provider endpoints against airport data, including local identifiers."""
    code = airport_code(value)
    if code and code not in {'UNK', 'XXX', 'XXXX', 'ZZZ', 'ZZZZ', '0000'}:
        if code in _airport_names() or (cached_airport and cached_airport(code)):
            return code
    return None


def airport_name(code):
    return _airport_names().get(str(code or '').strip().upper())


@lru_cache(maxsize=1)
def _airport_route_labels():
    path = Path(__file__).with_name('assets') / 'airport_route_labels.json'
    return json.loads(path.read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def airport_name_cities():
    """Return the cities that use airport-specific route labels."""
    return frozenset(_airport_route_labels()['airport_name_cities'])


def airport_name_aliases():
    """Return short airport names keyed by IATA code."""
    return _airport_route_labels()['iata_aliases']


@lru_cache(maxsize=1)
def _airport_city_reference():
    path = Path(__file__).with_name('assets') / 'airport_cities.json'
    return json.loads(path.read_text(encoding='utf-8'))


def reference_airport_cities():
    """Read the bundled municipality labels keyed by airport reference code."""
    return _airport_city_reference()['cities']


@lru_cache(maxsize=1)
def reference_large_scheduled_airports():
    """Return the airports classified as large with scheduled airline service."""
    return frozenset(_airport_city_reference().get('large_scheduled_airports', ()))


@lru_cache(maxsize=1)
def _airport_cities():
    cities = reference_airport_cities()
    labels = dict(cities)
    for code, city in cities.items():
        iata = reference_airports()[code][0]
        if iata:
            labels.setdefault(iata, city)
    return labels


def airport_city(code):
    """Primary municipality served, when present in the offline reference."""
    return _airport_cities().get(str(code or '').strip().upper())
