"""Bounded SBS transport, feed health, and offline replay."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import math
from pathlib import Path
import socket
import threading
import time

from .sbs import parse_message

log = logging.getLogger(__name__)


@dataclass
class EmptyFeedReconnect:
    """Request receiver resets when a previously active feed becomes empty."""

    retry_seconds: float = 60.0
    saw_aircraft: bool = False
    next_retry: float | None = None

    def update(self, has_aircraft: bool, now: float) -> bool:
        if has_aircraft:
            self.saw_aircraft = True
            self.next_retry = None
            return False
        if not self.saw_aircraft:
            return False
        if self.next_retry is None or now >= self.next_retry:
            self.next_retry = now + self.retry_seconds
            return True
        return False

    def limit_deadline(self, deadline: float) -> float:
        if self.next_retry is None:
            return deadline
        return min(deadline, self.next_retry)


@dataclass
class FeedHealth:
    connected: bool = False
    last_received: float | None = None
    last_message: float | None = None
    messages: int = 0
    malformed: int = 0
    reconnects: int = 0
    error: str | None = None
    mode: str = 'live'
    finished: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def set(self, **values):
        with self._lock:
            for name, value in values.items():
                setattr(self, name, value)

    def count(self, name):
        with self._lock:
            setattr(self, name, getattr(self, name) + 1)

    def snapshot(self):
        with self._lock:
            result = {name: value for name, value in vars(self).items() if name != '_lock'}
        now = time.time()
        result['message_age_seconds'] = None if result['last_message'] is None else max(0, now - result['last_message'])
        return result


class SBSLineBuffer:
    """Drop oversized records entirely, including fragments received later."""
    def __init__(self, limit=4096):
        self.limit = limit
        self.buffer = b''
        self.dropping = False
        self.dropped = 0

    def feed(self, data: bytes) -> list[str]:
        lines = []
        parts = data.split(b'\n')
        for index, part in enumerate(parts):
            ended = index < len(parts) - 1
            if not self.dropping:
                if len(self.buffer) + len(part) > self.limit:
                    self.buffer = b''
                    self.dropping = True
                    self.dropped += 1
                else:
                    self.buffer += part
            if ended:
                if not self.dropping:
                    lines.append(self.buffer.decode('ascii', errors='replace'))
                self.buffer = b''
                self.dropping = False
        return lines


def ingest(line, tracker, health):
    message = parse_message(line)
    if message:
        tracker.update(message)
        health.count('messages')
        health.set(last_message=time.time())
    elif line.startswith('MSG,'):
        health.count('malformed')


def receive_forever(tracker, host, port, stop, reconnect=None, health=None):
    reconnect = reconnect or threading.Event()
    health = health or FeedHealth()
    while not stop.is_set():
        reconnect.clear()
        try:
            log.debug('Connecting receiver to %s:%s', host, port)
            with socket.create_connection((host, port), timeout=5) as connection:
                connection.settimeout(1)
                health.set(connected=True, error=None)
                log.info('Receiver connected')
                buffer = SBSLineBuffer()
                while not stop.is_set() and not reconnect.is_set():
                    try:
                        data = connection.recv(8192)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    health.set(last_received=time.time())
                    dropped = buffer.dropped
                    for line in buffer.feed(data):
                        ingest(line, tracker, health)
                    for _ in range(buffer.dropped - dropped):
                        health.count('malformed')
                        log.warning('Receiver discarded an oversized SBS record (limit=%s bytes)', buffer.limit)
                if reconnect.is_set():
                    log.info('Receiver reconnect requested after the visible aircraft list became empty')
                elif not stop.is_set():
                    log.info('Receiver connection closed by peer')
        except OSError as error:
            health.set(error=type(error).__name__)
            log.warning('Receiver unavailable: %s', type(error).__name__)
        finally:
            health.set(connected=False)
        if not stop.is_set():
            health.count('reconnects')
            log.debug('Receiver reconnecting in 3 seconds (attempt=%s)', health.snapshot()['reconnects'])
            stop.wait(3)


def replay_records(path, interval):
    """Read raw SBS lines or JSONL {offset: seconds, line: SBS text}."""
    previous = -1.0
    count = 0
    with Path(path).open(encoding='utf-8') as stream:
        for raw in stream:
            raw = raw.strip()
            if not raw or raw.startswith('#'):
                continue
            if raw.startswith('{'):
                item = json.loads(raw)
                offset, line = item.get('offset'), item.get('line')
                if type(offset) not in (int, float) or not math.isfinite(offset) or not isinstance(line, str):
                    raise ValueError('replay needs finite offsets and string lines')
            else:
                offset, line = count * interval, raw
            if offset < 0 or offset < previous or len(line) > 4096:
                raise ValueError('replay offsets must increase and records must fit 4096 bytes')
            yield offset, line
            previous = offset
            count += 1


def replay_forever(tracker, path, stop, health, *, interval=0.2, speed=1, loop=False):
    health.set(mode='replay', connected=True)
    log.info('Starting replay from %s (speed=%sx, loop=%s)', path, speed, loop)
    try:
        while not stop.is_set():
            started = time.monotonic()
            count = 0
            for offset, line in replay_records(path, interval):
                if stop.wait(max(0, started + offset / speed - time.monotonic())):
                    return
                health.set(last_received=time.time())
                ingest(line, tracker, health)
                count += 1
            if not loop or count == 0 or stop.wait(interval / speed):
                break
    except (OSError, ValueError) as error:
        health.set(error=f'Replay failed: {type(error).__name__}')
        log.error('Replay failed: %s', error)
    finally:
        health.set(connected=False, finished=True)
        log.info('Replay finished (records=%s, error=%s)', count if 'count' in locals() else 0, health.snapshot()['error'])
