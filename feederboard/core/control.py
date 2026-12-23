"""Thread-safe runtime settings, persistent edits, schedules and session totals."""
import argparse
from dataclasses import asdict, replace
from datetime import datetime
import os
import secrets
from pathlib import Path
import tempfile
import threading
import time

from .config import serialize_config
from .trails import TrailDeltas

SECRET_FIELDS = {'airframes_api_key', 'flightradar_api_key', 'flightaware_api_key', 'web_token', 'peer_token'}


def scheduled_on(config, now=None):
    if not config.schedule_enabled:
        return True
    current = (now or datetime.now()).strftime('%H:%M')
    start, end = config.schedule_start, config.schedule_end
    if start == end:
        return True  # A full day, matching a daily 24-hour schedule.
    return start <= current < end if start < end else current >= start or current < end


class ControlState:
    def __init__(self, config):
        self._lock = threading.RLock()
        self.local_web_token = secrets.token_urlsafe(32)
        self.credit_check_session = secrets.token_hex(16)
        self.config = config
        self.revision = 0
        self.overrides = {'screen': None, 'gathering': None}
        self.status = {}
        self._trails = TrailDeltas()
        self.started = time.time()
        self.messages = 0
        self.aircraft = set()
        self.flights = set()
        self.max_altitude = None
        self.recent = []

    def settings(self):
        with self._lock:
            return self.config, self.revision

    def effective(self, now=None):
        with self._lock:
            active = scheduled_on(self.config, now)
            return {name: override if override is not None else active and getattr(self.config, name + '_enabled')
                    for name, override in self.overrides.items()}

    def set_overrides(self, values):
        if not isinstance(values, dict) or not values or set(values) - {'screen', 'gathering'}:
            raise ValueError('Expected screen and/or gathering controls')
        if any(value is not None and type(value) is not bool for value in values.values()):
            raise ValueError('Controls must be true, false, or null (follow schedule)')
        with self._lock:
            self.overrides.update(values)

    def update_config(self, values, revision):
        if not isinstance(values, dict):
            raise ValueError('Configuration must be an object')
        with self._lock:
            if revision != self.revision:
                raise ValueError('Configuration changed; reload settings before saving')
            try:
                updated = replace(self.config, **values)
            except TypeError as error:
                raise ValueError('Unknown configuration field') from error
            except argparse.ArgumentTypeError as error:
                raise ValueError(str(error)) from error
            # Save the complete effective configuration, including CLI settings.
            # Publish it to the runtime only after the atomic write succeeds.
            path = Path(updated.config)
            contents = serialize_config(updated)
            descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
            try:
                with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                    stream.write(contents)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            self.config = updated
            self.revision += 1
            return self.revision

    def observe(self, aircraft):
        with self._lock:
            self.messages += 1
            # Bound long-running process memory; counters explicitly expose the cap.
            if len(self.aircraft) < 65536:
                self.aircraft.add(aircraft.hex_id)
            if aircraft.callsign and len(self.flights) < 65536:
                self.flights.add(aircraft.callsign.strip().upper())
            if aircraft.altitude_ft is not None:
                self.max_altitude = aircraft.altitude_ft if self.max_altitude is None else max(self.max_altitude, aircraft.altitude_ft)
            self.recent = [item for item in self.recent if item['hex_id'] != aircraft.hex_id]
            self.recent.insert(0, dict(hex_id=aircraft.hex_id, callsign=aircraft.callsign,
                altitude_ft=aircraft.altitude_ft, last_seen=aircraft.last_seen.isoformat()))
            del self.recent[20:]

    def publish(self, status, *, trails=None):
        with self._lock:
            self.status = status
            if trails is not None:
                self._trails.publish(trails)

    def flight_trail(self, hex_id, cursor=None):
        with self._lock:
            return self._trails.delta(hex_id, cursor)

    def snapshot(self):
        with self._lock:
            config = asdict(self.config)
            configured_secrets = {name: bool(config.pop(name)) for name in SECRET_FIELDS}
            return dict(config=config, configured_secrets=configured_secrets, revision=self.revision,
                overrides=dict(self.overrides), effective=self.effective(),
                schedule_active=scheduled_on(self.config), local_time=datetime.now().isoformat(timespec='seconds'),
                status=self.status, stats=dict(started_at=self.started, uptime_seconds=int(time.time() - self.started),
                    messages=self.messages, unique_aircraft=len(self.aircraft), unique_flights=len(self.flights),
                    unique_count_limit=65536, max_altitude_ft=self.max_altitude, recent=list(self.recent)))
