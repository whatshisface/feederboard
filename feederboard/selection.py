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

    def closest(self, latitude, longitude, count):
        ranked = sorted(((aircraft, distance_nm(latitude, longitude, aircraft.latitude, aircraft.longitude))
                         for aircraft in self.all_aircraft()), key=lambda row: row[1])
        return ranked[:count]

    def pinned(self):
        pin = self.config.pin.strip().upper()
        if pin:
            return next((aircraft for aircraft in self.all_aircraft()
                         if aircraft.hex_id == pin or (aircraft.callsign or '').upper() == pin), None)
        return None
