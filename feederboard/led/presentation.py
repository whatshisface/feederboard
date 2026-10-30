"""Label formatting for the limited space on the LED matrix."""
import re

from ..core.presentation import airline_ident, normalize_flight, normalize_ident, passenger_ident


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
