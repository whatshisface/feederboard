"""User-selected aircraft filters shared by every scene."""
from .tracker import distance_nm
from .presentation import flight_aliases, normalize_flight


class FilteredTracker:
    def __init__(self, tracker, config, metadata=None):
        self.tracker, self.config = tracker, config
        self._metadata = metadata
        self._priorities = {normalize_flight(flight) for flight in config.priority_flights}

    def aliases(self, aircraft):
        metadata = self._metadata(aircraft) if self._metadata else None
        return flight_aliases(aircraft, metadata)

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
        return bool(self.aliases(aircraft) & self._priorities) if self._priorities else False

    def closest(self, latitude, longitude, count):
        ranked = sorted(((aircraft, distance_nm(latitude, longitude, aircraft.latitude, aircraft.longitude))
                         for aircraft in self.all_aircraft()), key=lambda row: (not self.priority(row[0]), row[1]))
        priority_count = sum(self.priority(row[0]) for row in ranked)
        return ranked if count is None else ranked[:max(count, priority_count)]

    def pinned(self):
        pin = normalize_flight(self.config.pin)
        if pin:
            return next((aircraft for aircraft in self.all_aircraft()
                         if pin in self.aliases(aircraft)), None)
        return None
