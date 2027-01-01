"""Bounded background enrichment with retries and observable worker health."""
from __future__ import annotations

import logging
import queue
import threading
import time

from .identity import REGISTRATION_CALLSIGN

log = logging.getLogger(__name__)


class MetadataLoader:
    def __init__(self, resolver_factory, *, retry_seconds=30, refresh_seconds=900, clock=None,
                 maintenance=False, airframes_aircraft=None):
        self._resolver_factory = resolver_factory
        self._maintenance = maintenance
        self._airframes_aircraft = airframes_aircraft
        self._airframes_changed = False
        self._requests = queue.Queue(maxsize=128)
        self._results = queue.Queue(maxsize=128)
        self._pending = set()
        self._schedule = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._clock = clock or time.monotonic
        self.retry_seconds = retry_seconds
        self.refresh_seconds = refresh_seconds
        self._stats = dict(completed=0, failures=0, misses=0, cache_hits=0, fallbacks=0, last_error=None)
        self._thread = threading.Thread(target=self._run, name='metadata', daemon=True)
        self._thread.start()

    def submit(self, callsign, fallback, icao):
        """Return whether a bounded, deduplicated request was newly queued."""
        callsign, icao = (callsign or '').strip().upper(), (icao or '').strip().upper()
        key = callsign, icao
        with self._lock:
            if not callsign or self._schedule.get(key, (0, 0))[0] > self._clock():
                return False
            return self._enqueue(key, (callsign, fallback, icao))

    def submit_operator(self, code):
        """Queue one operator code independently of any route request."""
        with self._lock:
            return self._enqueue(code, code)

    def _enqueue(self, key, request):
        if self._stop.is_set() or key in self._pending:
            return False
        try:
            self._requests.put_nowait(request)
        except queue.Full:
            return False
        self._pending.add(key)
        return True

    def drain(self):
        results = []
        while True:
            try:
                results.append(self._results.get_nowait())
            except queue.Empty:
                return results

    def has_pending(self):
        with self._lock:
            return bool(self._pending)

    def airframes_changed(self):
        with self._lock:
            changed = self._airframes_changed
            self._airframes_changed = False
            return changed

    def snapshot(self):
        with self._lock:
            return dict(self._stats, pending=len(self._pending), alive=self._thread.is_alive())

    def stop(self):
        """Stop accepting work and discard queued requests after any in-flight call."""
        self._stop.set()
        try:
            self._requests.put_nowait(None)
        except queue.Full:
            pass

    def close(self):
        self.stop()
        self._thread.join(timeout=20)

    def _run(self):
        resolver = None
        next_airframes = 0
        try:
            while not self._stop.is_set():
                if self._maintenance:
                    try:
                        if resolver is None:
                            resolver = self._resolver_factory()
                        resolver.refresh_usage()
                        with self._lock:
                            self._stats['fr24_credit_usage'] = resolver.credit_status()
                            self._stats['flightaware_spend_usage'] = resolver.spend_status()
                            self._stats['last_error'] = resolver.last_error
                    except Exception as exception:
                        log.warning('Usage maintenance recovered from %s', type(exception).__name__)
                        with self._lock:
                            self._stats['last_error'] = type(exception).__name__
                        self._stop.wait(1)
                        continue
                if self._airframes_aircraft and self._clock() >= next_airframes:
                    next_airframes = self._clock() + 5
                    try:
                        if resolver is None:
                            resolver = self._resolver_factory()
                        changed = resolver.enrich_airframes(self._airframes_aircraft())
                        with self._lock:
                            self._airframes_changed |= changed
                            self._stats['last_error'] = resolver.last_error
                    except Exception as exception:
                        log.warning('Airframes enrichment recovered from %s', type(exception).__name__)
                        with self._lock:
                            self._stats['last_error'] = type(exception).__name__
                try:
                    request = self._requests.get(timeout=1)
                except queue.Empty:
                    continue
                if request is None or self._stop.is_set():
                    break
                if isinstance(request, str):
                    try:
                        if resolver is None:
                            resolver = self._resolver_factory()
                        resolver.refresh_operator(request)
                    except Exception as exception:
                        log.warning('Operator name lookup recovered from %s', type(exception).__name__)
                    finally:
                        with self._lock:
                            self._pending.discard(request)
                    continue
                callsign, fallback, icao = request
                key = callsign, icao
                success = False
                error = None
                try:
                    if resolver is None:
                        resolver = self._resolver_factory()
                    metadata = resolver.resolve(callsign, fallback, icao)
                    metadata = resolver.with_aircraft_cache(
                        icao, metadata, callsign if REGISTRATION_CALLSIGN.fullmatch(callsign) else None)
                    success = bool(resolver.last_lookup_success)
                    error = resolver.last_error
                    try:
                        self._results.put_nowait((key, metadata))
                    except queue.Full:
                        self._results.get_nowait()
                        self._results.put_nowait((key, metadata))
                except Exception as exception:
                    error = type(exception).__name__
                    log.warning('Metadata worker recovered from %s', error)
                    if resolver is not None:
                        resolver.close()
                        resolver = None
                finally:
                    with self._lock:
                        failures = 0 if success else self._schedule.get(key, (0, 0))[1] + 1
                        delay = self.refresh_seconds if success else min(300, self.retry_seconds * 2 ** min(failures - 1, 5))
                        self._schedule[key] = (self._clock() + delay, failures)
                        if len(self._schedule) > 4096:
                            oldest = min(self._schedule, key=lambda k: self._schedule[k][0])
                            del self._schedule[oldest]
                        self._pending.discard(key)
                        self._stats['completed' if success else 'failures' if error else 'misses'] += 1
                        self._stats['last_error'] = error
                        if resolver:
                            self._stats['cache_hits'] = resolver.cache_hits
                            self._stats['fallbacks'] = resolver.fallbacks
        finally:
            if resolver is not None:
                resolver.close()
            with self._lock:
                self._pending.clear()
