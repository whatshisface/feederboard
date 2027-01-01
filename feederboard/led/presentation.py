"""Label formatting for the limited space on the LED matrix."""
import re

from ..core.airports import airport_label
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
