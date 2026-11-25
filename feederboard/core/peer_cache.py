"""Authenticated on-demand LAN cache queries and optional mDNS discovery."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import logging
from pathlib import Path
import socket
import sqlite3
import threading
import time

from . import peer_records as records
from .peer_protocol import Authentication, MAX_BODY, PATH, SCAN_PATH, decode, encode, endpoint

log = logging.getLogger(__name__)
SERVICE = '_feederboard._tcp.local.'
MAX_PEERS = 8


def discovery_properties(config, node):
    """Extend the cache advertisement with a LAN-accessible control API endpoint."""
    properties = {'version': '1', 'node': node}
    host = config.web_host.strip()
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.rstrip('.').lower() == 'localhost'
    if config.web_enabled and not loopback:
        properties['web_port'] = str(config.web_port)
        # A wildcard bind uses the addresses already carried by the service.
        if host != '0.0.0.0':
            properties['web_host'] = host
    return properties


class PeerRequestError(ValueError):
    """Sanitized failure category for explicit maintenance; never contains payloads."""
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def read_body(stream, length, sock, deadline):
    chunks = []
    while length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('peer body deadline exceeded')
        sock.settimeout(remaining)
        chunk = stream.read1(min(length, 4096))
        if not chunk:
            raise ValueError('truncated peer body')
        chunks.append(chunk)
        length -= len(chunk)
    return b''.join(chunks)


def deadline_timer(sock, seconds):
    def abort():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    timer = threading.Timer(max(.001, seconds), abort)
    timer.daemon = True
    timer.start()
    return timer


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 8

    def __init__(self, *args):
        self._slots = threading.BoundedSemaphore(8)
        super().__init__(*args)

    def process_request(self, request, address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self._slots.release()

    def handle_error(self, *_):
        pass  # No request data, authentication material or payloads in tracebacks.


class PeerCache:
    """One per tracking session; lookups run only on enrichment worker threads."""
    def __init__(self, config, request_allowed=None, *, serve_allowed=None):
        self.config = config
        self.allowed = request_allowed or (lambda: True)
        self._serve_allowed = serve_allowed
        self.auth = Authentication(config.peer_token)
        self.node = None
        self._server = self._thread = self._zc = self._browser = self._info = None
        self._discovered = {}
        self._lock = threading.Lock()
        self._closed = False
        self._stats = dict(queries=0, hits=0, imports=0, failures=0, served=0, rejected=0, discovery_error=None)
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='peer-cache')

    def can_serve(self):
        """Cache serving can stay enabled while outbound enrichment is paused."""
        return self._serve_allowed() if self._serve_allowed is not None else self.allowed()

    def _count(self, name, amount=1):
        with self._lock:
            self._stats[name] += amount

    def snapshot(self):
        with self._lock:
            return dict(self._stats, enabled=True, node=self.node,
                        listening=self._server is not None and not self._closed,
                        peers=len(self._addresses_locked()))

    def _addresses_locked(self):
        found = list(self.config.peer_addresses)
        for addresses in self._discovered.values():
            found.extend(addresses)
        return list(dict.fromkeys(found))[:MAX_PEERS]

    def start(self, database):
        self.node = records.initialize(database)
        owner = self
        database_uri = Path(self.config.cache_database_file).resolve().as_uri() + '?mode=ro'

        class Handler(BaseHTTPRequestHandler):
            # One bounded request per connection; browser control API is separate.
            protocol_version = 'HTTP/1.0'
            def setup(self):
                super().setup()
                self.connection.settimeout(2)
                self._deadline_timer = deadline_timer(self.connection, 3)
            def finish(self):
                self._deadline_timer.cancel()
                super().finish()
            def log_message(self, *_):
                pass
            def do_POST(self):
                try:
                    self.connection.settimeout(2)
                    if self.path not in (PATH, SCAN_PATH) or not owner.can_serve() or owner._closed:
                        raise ValueError('peer request not allowed')
                    lengths = self.headers.get_all('Content-Length', [])
                    if len(lengths) != 1 or not lengths[0].isdigit() or self.headers.get('Transfer-Encoding'):
                        raise ValueError('invalid peer framing')
                    size = int(lengths[0])
                    if not 0 < size <= MAX_BODY:
                        raise ValueError('invalid peer length')
                    body = read_body(self.rfile, size, self.connection, time.monotonic() + 2)
                    nonce = owner.auth.verify('request', self.headers, body, path=self.path)
                    request = decode(body)
                    operation = 'query' if self.path == PATH else 'scan'
                    records.shape(request, ('version', 'node', operation))
                    if type(request['version']) is not int or request['version'] != 1:
                        raise ValueError('unsupported peer version')
                    records.text(request['node'], records.NODE)
                    if request['node'] == owner.node:
                        raise ValueError('self query')
                    if operation == 'query':
                        records.validate_query(request['query'])
                    else:
                        records.validate_scan(request['scan'])
                    # Each handler owns a read-only connection; no provider I/O.
                    with closing(sqlite3.connect(database_uri, uri=True, timeout=.25)) as db:
                        db.execute('BEGIN')
                        if operation == 'query':
                            result = records.export_records(db, request['query'], owner.node)
                            records.validate_records(result, request['query'])
                            response = encode(dict(version=1, node=owner.node, records=result))
                        else:
                            page = records.export_page(db, request['scan'], owner.node)
                            response = encode(dict(version=1, node=owner.node, page=page))
                    if len(response) > MAX_BODY:
                        raise ValueError('peer response too large')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(response)))
                    self.send_header('Cache-Control', 'no-store')
                    for key, value in owner.auth.sign('response', response, nonce, path=self.path).items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(response)
                    owner._count('served')
                except (ValueError, OSError, sqlite3.Error, RecursionError):
                    owner._count('rejected')
                    self.send_error(403, 'Peer request rejected')

        try:
            self._server = _Server((self.config.peer_host, self.config.peer_port), Handler)
            self._thread = threading.Thread(target=self._server.serve_forever,
                                            kwargs={'poll_interval': .1}, daemon=True, name='peer-server')
            self._thread.start()
            if self.config.peer_discovery:
                self._start_discovery()
        except BaseException:
            self.close()
            raise
        return self

    def start_client(self, database):
        """One-time maintenance client: no listener, advertisement, or port binding."""
        self.node = records.initialize(database)
        if self.config.peer_discovery:
            self._start_discovery(advertise=False)
        return self

    def addresses(self):
        with self._lock:
            return self._addresses_locked()

    def _start_discovery(self, *, advertise=True):
        # Importing the core or running with sharing disabled does not start mDNS.
        from zeroconf import IPVersion, ServiceBrowser, ServiceInfo, Zeroconf
        from ifaddr import get_adapters
        owner = self
        class Listener:
            def add_service(self, zc, kind, name):
                self.update_service(zc, kind, name)
            def update_service(self, zc, kind, name):
                info = zc.get_service_info(kind, name, timeout=400)
                if not info or info.properties.get(b'version') != b'1' or info.properties.get(b'node') == owner.node.encode():
                    return
                addresses = []
                for address in info.parsed_addresses(IPVersion.V4Only):
                    candidate = f'{address}:{info.port}'
                    try:
                        endpoint(candidate)
                        addresses.append(candidate)
                    except ValueError:
                        pass
                with owner._lock:
                    if len(owner._discovered) < 64 or name in owner._discovered:
                        owner._discovered[name] = addresses[:4]
            def remove_service(self, zc, kind, name):
                with owner._lock:
                    owner._discovered.pop(name, None)
        try:
            self._zc = Zeroconf(ip_version=IPVersion.V4Only)
            if advertise:
                addresses = [ip.ip for adapter in get_adapters() for ip in adapter.ips
                             if isinstance(ip.ip, str) and not ip.ip.startswith('127.')
                             and ip.ip != '0.0.0.0']
                if self.config.peer_host != '0.0.0.0':
                    addresses = [self.config.peer_host]
                if not addresses:
                    raise OSError('no LAN address available for discovery')
                self._info = ServiceInfo(SERVICE, f'{self.config.board_name}.{SERVICE}',
                                         addresses=[socket.inet_aton(address) for address in addresses],
                                         port=self._server.server_port,
                                         properties=discovery_properties(self.config, self.node))
                self._zc.register_service(self._info, allow_name_change=True)
            self._browser = ServiceBrowser(self._zc, SERVICE, Listener())
        except (OSError, RuntimeError):
            # Static peer addresses keep working if multicast is unavailable.
            with self._lock:
                self._stats['discovery_error'] = 'LAN discovery unavailable; use peer_addresses'
            log.warning('Peer discovery unavailable; static peer addresses remain usable')
            if self._zc:
                self._zc.close()
            self._zc = None

    def _exchange(self, address, payload, *, path=PATH, timeout=.8, raise_errors=False):
        host, port = endpoint(address)
        body = encode(payload)
        headers = self.auth.sign('request', body, path=path)
        nonce = headers['X-Feederboard-Nonce']
        headers['Content-Type'] = 'application/json'
        deadline = time.monotonic() + timeout
        connection = HTTPConnection(host, port, timeout=timeout)
        timer = None
        stage = 'connection'
        try:
            connection.connect()
            sock = connection.sock
            timer = deadline_timer(sock, deadline - time.monotonic())
            connection.request('POST', path, body, headers)
            response = connection.getresponse()
            if response.status != 200:
                raise PeerRequestError('http', f'Peer returned HTTP {response.status}; sync request was rejected')
            stage = 'protocol'
            size = response.getheader('Content-Length', '')
            if (response.getheader('Transfer-Encoding')
                    or not size.isdigit() or not 0 < int(size) <= MAX_BODY):
                raise ValueError('invalid peer response')
            data = read_body(response, int(size), sock, deadline)
            stage = 'authentication'
            self.auth.verify('response', response.headers, data, nonce=nonce, status=response.status, path=path)
            stage = 'protocol'
            result = decode(data)
            records.shape(result, ('version', 'node', 'records' if path == PATH else 'page'))
            if type(result['version']) is not int or result['version'] != 1:
                raise ValueError('unsupported peer version')
            records.text(result['node'], records.NODE)
            if result['node'] == self.node:
                if raise_errors:
                    raise PeerRequestError('self', 'Peer uses this local cache identity; self-sync is not needed')
                return None
            return result
        except (OSError, HTTPException, ValueError, RecursionError) as error:
            self._count('failures')
            if raise_errors:
                if isinstance(error, PeerRequestError):
                    raise
                if isinstance(error, TimeoutError) or time.monotonic() >= deadline:
                    raise PeerRequestError('timeout', f'Peer request timed out after {timeout:g} seconds') from None
                if isinstance(error, (OSError, HTTPException)):
                    raise PeerRequestError('connection', f'Peer connection failed ({type(error).__name__})') from None
                messages = {'authentication': 'Peer response authentication failed; check shared token and clocks',
                            'protocol': 'Peer response failed protocol validation'}
                raise PeerRequestError(stage, messages.get(stage, 'Peer request failed')) from None
            return None
        finally:
            if timer is not None:
                timer.cancel()
            connection.close()

    def _fetch(self, address, wanted):
        result = self._exchange(address, dict(version=1, node=self.node, query=wanted))
        if result is None:
            return None
        try:
            return records.validate_records(result['records'], wanted)
        except ValueError:
            self._count('failures')
            return None

    def fetch_page(self, address, scan, *, timeout=2):
        records.validate_scan(scan)
        result = self._exchange(address, dict(version=1, node=self.node, scan=scan),
                                path=SCAN_PATH, timeout=timeout, raise_errors=True)
        if result is None:
            return None
        try:
            records.validate_page(result['page'], scan)
            return result
        except ValueError as error:
            self._count('failures')
            raise PeerRequestError('validation', f'Peer sync page rejected: {error}') from None

    def lookup(self, database, *, callsign='', icao='', airports=()):
        if self._closed or not self.allowed():
            return 0
        try:
            wanted = records.query(callsign, icao, airports)
        except ValueError:
            return 0  # An unusual local identifier must not break provider fallback.
        with self._lock:
            addresses = self._addresses_locked()
        self._count('queries')
        # Import on the resolver's owner thread, not executor or HTTP threads.
        futures = [self._pool.submit(self._fetch, address, wanted) for address in addresses]
        changed = 0
        for future in futures:
            result = future.result()
            if result is not None and self.allowed() and not self._closed:
                try:
                    count = records.import_records(database, result, wanted,
                                                    max_flight_seconds=self.config.flight_cache_seconds)
                except ValueError:  # An entry can expire while another peer is responding.
                    self._count('failures')
                    continue
                changed += count
                self._count('imports', count)
        if changed:
            self._count('hits')
        return changed

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._browser:
            self._browser.cancel()
        if self._zc:
            self._zc.close()
        if self._server:
            if self._thread and self._thread.is_alive():
                self._server.shutdown()
                self._thread.join(timeout=3)
            self._server.server_close()
        self._pool.shutdown(wait=True, cancel_futures=True)
