"""User-selected aircraft filters shared by every scene."""
from .tracker import distance_nm


class FilteredTracker:
    def __init__(self, tracker, config):
        self.tracker, self.config = tracker, config

    def eligible(self, aircraft):
        config = self.config
        if aircraft.latitude is None or aircraft.longitude is None:
            return False
        if config.airborne_only and aircraft.on_ground is not False:
            return False
        altitude = aircraft.altitude_ft
        if config.min_altitude_ft is not None and (altitude is None or altitude < config.min_altitude_ft):
            return False
        if config.max_altitude_ft is not None and (altitude is None or altitude > config.max_altitude_ft):
            return False
        return config.max_distance_nm is None or distance_nm(
            config.latitude, config.longitude, aircraft.latitude, aircraft.longitude) <= config.max_distance_nm

    def all_aircraft(self):
        return [aircraft for aircraft in self.tracker.all_aircraft() if self.eligible(aircraft)]

    def aircraft(self, hex_id):
        aircraft = self.tracker.aircraft(hex_id)
        return aircraft if aircraft and self.eligible(aircraft) else None

    def priority(self, aircraft):
        return normalize_flight(aircraft.callsign or '') in {
            normalize_flight(flight) for flight in self.config.priority_flights}

    def closest(self, latitude, longitude, count):
        ranked = sorted(((aircraft, distance_nm(latitude, longitude, aircraft.latitude, aircraft.longitude))
                         for aircraft in self.all_aircraft()), key=lambda row: (not self.priority(row[0]), row[1]))
        priority_count = sum(self.priority(row[0]) for row in ranked)
        return ranked if count is None else ranked[:max(count, priority_count)]

    def pinned(self):
        pin = self.config.pin.strip().upper()
        if pin:
            return next((aircraft for aircraft in self.all_aircraft()
                         if aircraft.hex_id == pin or (aircraft.callsign or '').upper() == pin), None)
        return None


# Common passenger/cargo IATA flight-number prefixes. Other operators can use
# their exact SBS/ICAO callsign, including regional and alphanumeric flights.
IATA_OPERATORS = dict(AA='AAL', DL='DAL', UA='UAL', WN='SWA', AS='ASA', B6='JBU',
                      F9='FFT', NK='NKS', FX='FDX', UPS='UPS', BA='BAW', AF='AFR',
                      LH='DLH', AC='ACA', KL='KLM')


def normalize_flight(value):
    value = value.strip().upper().replace(' ', '')
    prefix = value[:2]
    if prefix in IATA_OPERATORS and value[2:3].isdigit():
        value = IATA_OPERATORS[prefix] + value[2:]
    return value
