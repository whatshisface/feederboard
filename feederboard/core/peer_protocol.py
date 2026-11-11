"""Version-one peer wire authentication; the shared secret is never transmitted.

This is a small fixed protocol, not a general HTTP Message Signatures parser.
Request/response domain-separated HMACs cover exact body bytes, method, path,
status, nonce and timestamp. Metadata is authenticated, not encrypted.
"""
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import threading
import time

PATH = '/v1/cache/query'
SCAN_PATH = '/v1/cache/scan'
MAX_BODY = 32768
SKEW = 60


def endpoint(value):
    """IPv4 LAN literals only: no proxies, redirects, DNS rebinding or URL paths."""
    if not isinstance(value, str):
        raise ValueError('peer addresses must be IPv4:port strings')
    try:
        host, port = value.rsplit(':', 1)
        address = ipaddress.IPv4Address(host)
        port = int(port)
    except (ValueError, AttributeError) as error:
        raise ValueError('peer addresses must be IPv4:port strings') from error
    if (not 1 <= port <= 65535 or address.is_multicast or address.is_unspecified
            or not (address.is_private or address.is_loopback or address.is_link_local)):
        raise ValueError('peer addresses must be unicast LAN IPv4 addresses and valid ports')
    return str(address), port


def encode(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode('ascii')


def decode(body):
    if len(body) > MAX_BODY:
        raise ValueError('peer message too large')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate peer field')
            result[key] = value
        return result
    def reject_constant(_):
        raise ValueError('nonfinite peer number')
    return json.loads(body, object_pairs_hook=unique, parse_constant=reject_constant)


class Authentication:
    def __init__(self, token):
        if not isinstance(token, str) or len(token) < 32:
            raise ValueError('peer_token must contain at least 32 characters')
        self.keys = {role: hmac.digest(token.encode(), ('feederboard-peer-v1:' + role).encode(), 'sha256')
                     for role in ('request', 'response')}
        self._seen = {}
        self._lock = threading.Lock()

    def _signature(self, role, nonce, stamp, status, body, path=PATH):
        base = '\n'.join(('feederboard-peer-v1', role, 'POST', path, str(status), nonce, stamp,
                          hashlib.sha256(body).hexdigest())).encode('ascii')
        return hmac.new(self.keys[role], base, 'sha256').hexdigest()

    def sign(self, role, body, nonce=None, status=200, *, path=PATH):
        nonce = nonce or secrets.token_hex(16)
        stamp = str(int(time.time()))
        return {'X-Feederboard-Nonce': nonce, 'X-Feederboard-Time': stamp,
                'X-Feederboard-Signature': self._signature(role, nonce, stamp, status, body, path)}

    def verify(self, role, headers, body, *, nonce=None, status=200, path=PATH):
        def header(name):
            if hasattr(headers, 'get_all') and len(headers.get_all(name, [])) != 1:
                raise ValueError('missing or duplicate peer authentication header')
            return headers.get(name, '')
        received = header('X-Feederboard-Nonce')
        stamp = header('X-Feederboard-Time')
        signature = header('X-Feederboard-Signature')
        if (len(body) > MAX_BODY or not re.fullmatch(r'[0-9a-f]{32}', received)
                or not re.fullmatch(r'[0-9]{1,12}', stamp)
                or not re.fullmatch(r'[0-9a-f]{64}', signature)
                or abs(time.time() - int(stamp)) > SKEW
                or (nonce is not None and not hmac.compare_digest(received, nonce))):
            raise ValueError('invalid peer authentication')
        expected = self._signature(role, received, stamp, status, body, path)
        if not hmac.compare_digest(signature, expected):
            raise ValueError('invalid peer authentication')
        if role == 'request':
            now = time.monotonic()
            with self._lock:
                self._seen = {key: expiry for key, expiry in self._seen.items() if expiry > now}
                # Never evict an unexpired nonce to admit another request.
                if received in self._seen or len(self._seen) >= 4096:
                    raise ValueError('replayed peer request or nonce capacity reached')
                self._seen[received] = now + SKEW * 2 + 1
        return received
