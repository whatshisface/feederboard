"""Read the bundled Mictronics Mode S aircraft reference offline."""
from functools import lru_cache
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

AIRCRAFT_DATABASE = Path(__file__).with_name('assets') / 'mictronics-aircraft' / 'aircraft_db.zip'


@lru_cache(maxsize=1)
def _members(path):
    try:
        with ZipFile(path) as archive:
            return frozenset(archive.namelist())
    except (OSError, BadZipFile):
        return frozenset()


@lru_cache(maxsize=16)
def _partition(path, filename):
    try:
        with ZipFile(path) as archive:
            data = json.loads(archive.read(filename))
    except (OSError, BadZipFile, KeyError, ValueError, RuntimeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=4096)
def _reference_by_address(path, icao):
    members = _members(path)
    for length in range(len(icao) - 1, 0, -1):
        filename = f'{icao[:length]}.json'
        if filename not in members:
            continue
        record = _partition(path, filename).get(icao[length:])
        if not isinstance(record, dict):
            continue
        raw_type, raw_registration = record.get('t'), record.get('r')
        aircraft_type = raw_type.strip().upper() if isinstance(raw_type, str) else ''
        registration = raw_registration.strip().upper() if isinstance(raw_registration, str) else ''
        if (not re.fullmatch(r'(?=.*[A-Z])[A-Z0-9]{2,4}', aircraft_type)
                or aircraft_type in {'ZZZZ', 'XXXX', 'UNKN', 'NONE', 'TBD'}):
            aircraft_type = ''
        if (not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{1,15}', registration)
                or registration in {'UNKNOWN', 'UNK', 'NONE', 'NIL', 'N-A'}):
            registration = ''
        if aircraft_type or registration:
            return aircraft_type or None, registration or None
    return None


def reference_aircraft(icao: str, *, registration: str | None = None,
                       aircraft_type: str | None = None) -> tuple[str | None, str | None] | None:
    """Find an exact Mode S record consistent with any known tail and type."""
    icao = icao.strip().upper()
    if not re.fullmatch(r'[0-9A-F]{6}', icao) or icao in {'000000', 'FFFFFF'}:
        return None
    record = _reference_by_address(AIRCRAFT_DATABASE, icao)
    if record is None:
        return None
    reference_type, reference_registration = record
    if registration and registration.strip().upper().replace('-', '') != (reference_registration or '').replace('-', ''):
        return None
    if aircraft_type and aircraft_type.strip().upper() != reference_type:
        return None
    return record
