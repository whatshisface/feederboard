"""Map icon and color decisions using cached shared-core identities only."""
from ..core.identity import airline_display_color, military_service_for_flight
from ..core.presentation import display_carrier


# Conservative ICAO type allowlist, not a category inferred from a manufacturer
# prefix. References: FAA JO 7110.65V Appendix B (helicopters/rotorcraft),
# https://www.faa.gov/air_traffic/publications/ATpubs/ATC/AppdxB.html
# and FAA Order JO 7360.1G aircraft type designators:
# https://www.faa.gov/documentLibrary/media/Order/JO_7360.1G_Aircraft_Type_Designators_FINAL.pdf
# Missing/new types intentionally retain the generic plane icon. This list is
# a display hint, not an aircraft-identity database or a reason to request APIs.
HELICOPTER_TYPES = frozenset({
    'A109', 'A119', 'A139', 'A149', 'A169', 'A189', 'AS32', 'AS50', 'AS55', 'AS65',
    'B06', 'B105', 'B12', 'B212', 'B214', 'B222', 'B230', 'B407',
    'B412', 'B429', 'B430', 'B47G', 'B47J', 'B505', 'BK17',
    'EC20', 'EC25', 'EC30', 'EC35', 'EC45', 'EC55', 'EC75',
    'EN28', 'EN48', 'GAZL', 'H2', 'H269', 'H46', 'H47', 'H500',
    'H53', 'H60', 'H64', 'LAMA', 'PUMA', 'R22', 'R44', 'R66',
    'S330', 'S51', 'S52', 'S61', 'S61R', 'S62', 'S64', 'S76', 'S92',
    'UH1', 'UH12', 'UH1Y',
})


def aircraft_icon(aircraft_type: str | None) -> str:
    """Choose a helicopter only for a recognized cached ICAO type designator.

    SBS does not report an aircraft category. Missing or unsupported types use
    the generic plane; no callsign, registration, or provider lookup is used.
    """
    return 'helicopter' if (aircraft_type or '').strip().upper() in HELICOPTER_TYPES else 'plane'


def map_aircraft_color(aircraft, metadata, overrides=None):
    """Match the LED map's marketed/service hue and peak-channel intensity."""
    carrier = display_carrier(aircraft, metadata)
    service = military_service_for_flight(aircraft.callsign, carrier)
    color = service.accent if service else airline_display_color(carrier, overrides)
    brightest = max(color)
    if brightest == 0:
        return tuple(color)
    scale = 255 / brightest
    return tuple(min(255, round(channel * scale)) for channel in color)
