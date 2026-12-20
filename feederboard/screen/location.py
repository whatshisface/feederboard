"""Select a live GPS fix or the saved coordinates for the board and receiver."""
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import socket
import tempfile
import time

from ..core import distance_nm


@dataclass(frozen=True)
class Position:
    latitude: float
    longitude: float

    @classmethod
    def from_tpv(cls, message):
        if not isinstance(message, dict) or message.get('class') != 'TPV' or message.get('mode') not in (2, 3):
            return None
        lat, lon = message.get('lat'), message.get('lon')
        if (type(lat) not in (int, float) or type(lon) not in (int, float)
                or not -90 <= lat <= 90 or not -180 <= lon <= 180):
            return None
        return cls(lat, lon)

    def tpv(self):
        return json.dumps({'class': 'TPV', 'mode': 2, 'lat': self.latitude, 'lon': self.longitude},
                          allow_nan=False) + '\n'


class Gpsd:
    """Read gpsd on a background thread so reconnects never stall tracking."""
    def __init__(self):
        self._fix = None

    def current(self):
        fix = self._fix
        if fix is not None and time.monotonic() - fix[1] <= 12:
            return fix[0]
        return None

    def run(self, control, shutdown):
        while not shutdown.is_set():
            if control.settings()[0].screen_location_source == 'gps':
                try:
                    self._watch(control, shutdown)
                except OSError:
                    pass  # gpsd can start or lose its device at any time.
            else:
                self._fix = None
            shutdown.wait(2)

    def _watch(self, control, shutdown):
        with socket.create_connection(('127.0.0.1', 2947), timeout=2) as client, client.makefile('rb') as reports:
            client.sendall(b'?WATCH={"enable":true,"json":true};\n')
            while not shutdown.is_set() and control.settings()[0].screen_location_source == 'gps':
                line = reports.readline(8193)
                if not line or len(line) > 8192:
                    return
                try:
                    position = Position.from_tpv(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                if position is not None:
                    previous = self.current()
                    # Avoid repeatedly recentring the map while parked.
                    if (previous is not None and distance_nm(previous.latitude, previous.longitude,
                                                            position.latitude, position.longitude) < 10 / 1852):
                        position = previous
                    self._fix = position, time.monotonic()


class ReceiverLocationFile:
    """Atomically publish only the effective position to the decoder."""
    def __init__(self, filename):
        self.path = Path(filename).expanduser() if filename else None
        self._last = None
        self._next_write = 0

    def publish(self, position):
        if self.path is None or self._last == position:
            return
        now = time.monotonic()
        if now < self._next_write:
            return
        self._next_write = now + 2
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='.location-',
                                             dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(position.tpv())
                    stream.flush()
                    os.replace(temporary, self.path)
                finally:
                    temporary.unlink(missing_ok=True)
            self._last = position
        except OSError:
            self._next_write = now + 30
            logging.warning('Unable to write receiver location to %s', self.path)
