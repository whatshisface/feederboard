"""Label formatting for the limited space on the LED matrix."""
from collections import Counter, defaultdict
from functools import lru_cache
import re
import unicodedata

from ..core.airports import (airport_city, airport_label, airport_name, airport_name_aliases,
                             airport_name_cities, airport_override,
                             reference_airport_cities, reference_large_scheduled_airports)
from ..core.presentation import airline_ident, list_flight_ident, normalize_flight, normalize_ident, passenger_ident


def led_route(origin, destination, overrides=None, *, list_mode=False):
    """Fit whole airport labels into the seven- or nine-character route slot."""
    origin = airport_label(origin, overrides)
    destination = airport_label(destination, overrides)
    if origin and origin == destination:
        return origin + '↩'
    if origin and destination:
        if len(origin) == len(destination) == 3:
            return f'{origin}→{destination}'
        if not list_mode:
            return f'{origin}-{destination}'
        # A four-character endpoint makes the pair too wide for the list.
        origin = origin if len(origin) == 3 else None
        destination = destination if len(destination) == 3 else None
    if origin:
        return origin + '→'
    if destination:
        return '→' + destination
    return ''


def single_flight_route(origin, destination, overrides=None):
    """Prefer readable places from the offline reference in single view."""
    origin_code = airport_label(origin, overrides)
    destination_code = airport_label(destination, overrides)
    origin_name = _route_place(origin, origin_code, overrides)
    destination_name = _route_place(destination, destination_code, overrides)
    if origin_name and origin_code == destination_code:
        return origin_name + '↩'
    if origin_name and destination_name:
        if origin_name == destination_name:
            # Different source labels can still produce identical LED text.
            origin_name = _route_place(origin, origin_code, overrides, prefer_city=False)
            destination_name = _route_place(destination, destination_code, overrides, prefer_city=False)
            if origin_name == destination_name:
                origin_name, destination_name = origin_code, destination_code
        return f'{origin_name} → {destination_name}'
    if origin_name:
        return origin_name + ' →'
    if destination_name:
        return '→ ' + destination_name
    return ''


def _route_place(code, display_code, overrides, *, prefer_city=True):
    if not display_code:
        return ''
    code = normalize_ident(code)
    if airport_override(code, overrides) != code:
        return display_code
    if alias := airport_name_aliases().get(display_code):
        return alias
    city = _route_city(airport_city(code))
    shared_airports = _shared_city_airport_labels().get(city)
    name = _place_text(airport_name(code))
    if shared_airports and name in shared_airports:
        label, needs_code = shared_airports[name]
        if not prefer_city and label == city:
            label = _short_airport_name(name, city) or display_code
        return f'{label} {display_code}' if needs_code else label
    if prefer_city and city and shared_airports is None and not _requires_airport_name(city, name):
        return city
    return _short_airport_name(name, city) or display_code


@lru_cache(maxsize=1)
def _shared_city_airport_labels():
    # Count each airport once using the same spelling that the LED renders.
    by_city = defaultdict(list)
    for code, city in reference_airport_cities().items():
        if label := _route_city(city):
            by_city[label].append(code)

    shared = {}
    large_scheduled = reference_large_scheduled_airports()
    for city, airports in by_city.items():
        if len(airports) < 2:
            continue
        names = [name for code in airports if (name := _place_text(airport_name(code)))]
        primary_airports = large_scheduled.intersection(airports)
        primary_name = ''
        if len(primary_airports) == 1:
            candidate = _place_text(airport_name(next(iter(primary_airports))))
            if names.count(candidate) == 1 and not _requires_airport_name(city, candidate):
                primary_name = candidate
        short_names = {name: _short_airport_name(name, city) for name in names}
        short_counts = Counter(short_names[name] for name in names)
        labels = {}
        for name, short in short_names.items():
            qualified = name.removesuffix(' AIRPORT')
            if name == primary_name:
                labels[name] = city
            elif short_counts[short] == 1 and (not primary_name or short != city):
                labels[name] = short
            else:
                labels[name] = name if qualified == city else qualified
        counts = Counter(labels[name] for name in names)
        shared[city] = {name: (label, counts[label] > 1) for name, label in labels.items()}
    return shared


def _route_city(city):
    # Some metropolitan entries include the local municipality or county in parentheses.
    metro = _place_text(re.split(r'[(,]', city or '', maxsplit=1)[0])
    return metro if metro in airport_name_cities() else _place_text(city)


def _requires_airport_name(city, name):
    cities = airport_name_cities()
    return city in cities or any(name.startswith((metro + ' ', metro + '-')) for metro in cities)


def _short_airport_name(name, city):
    short = re.sub(r'\s+(?:(?:INTERNATIONAL|MUNICIPAL|REGIONAL)\s+)?AIRPORT$', '', name)
    if city and (place_with_qualifier := re.search(rf'(?<!\S){re.escape(city)}(?= \S)', short)):
        # When the city and a qualifier survive, omit the preceding namesake.
        return short[place_with_qualifier.start():]
    return short


def _place_text(label):
    place = unicodedata.normalize('NFKD', (label or '').upper()).replace('’', '').replace("'", '')
    place = place.encode('ascii', errors='ignore').decode()
    return ' '.join(re.sub(r'[^A-Z0-9. -]+', ' ', place).split())


def flight_list_identifier(aircraft, metadata):
    """Choose a whole identifier within the LED list's ten compact glyphs."""
    identifier = list_flight_ident(aircraft, metadata)
    if len(identifier) <= 10:
        return identifier
    registration = metadata.registration
    return registration if registration and len(registration) <= 10 else aircraft.hex_id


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
