"""Small dependency-free control server. Runtime owns all hardware and database I/O."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from email.utils import formatdate
import hashlib
import hmac
import json
import re
from pathlib import Path
import threading
import time
from urllib.parse import parse_qs, urlsplit


SESSION_COOKIE = 'feederboard_session'
SESSION_MAX_AGE = 30 * 24 * 60 * 60


class ControlServer:
    def __init__(self, control, config=None):
        self.control = control
        config = config or control.settings()[0]
        self.token = config.web_token or control.local_web_token
        self.local = not config.web_token
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass  # Never log credentials or request bodies.

            def respond(self, code, value, content_type='application/json', session=False):
                body = value.encode() if isinstance(value, str) else json.dumps(value).encode()
                self.send_response(code)
                self.send_header('Content-Type', content_type + '; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('X-Frame-Options', 'DENY')
                self.send_header('Referrer-Policy', 'no-referrer')
                if session:
                    self.send_session_cookie()
                self.end_headers()
                self.wfile.write(body)

            def valid_host(self):
                # Reject DNS rebinding, including on the token-free loopback panel.
                host = urlsplit('http://' + self.headers.get('Host', '')).hostname
                allowed = {config.web_host, self.connection.getsockname()[0]}
                if config.web_host in {'localhost', '127.0.0.1'}:
                    allowed.update({'localhost', '127.0.0.1'})
                return host in allowed

            def bearer_authorized(self):
                return hmac.compare_digest(self.headers.get('Authorization', '').encode(), ('Bearer ' + owner.token).encode())

            def session_authorized(self):
                cookie = SimpleCookie()
                try:
                    cookie.load(self.headers.get('Cookie', ''))
                    value = cookie[SESSION_COOKIE].value
                    version, issued, signature = value.split('.')
                    issued_at = int(issued)
                except (KeyError, ValueError):
                    return False
                now = time.time()
                if version != '1' or issued_at > now + 60 or now - issued_at > SESSION_MAX_AGE:
                    return False
                message = f'{version}.{issued}'.encode()
                expected = hmac.new(owner.token.encode(), message, hashlib.sha256).hexdigest()
                return hmac.compare_digest(signature, expected)

            def authorized(self):
                return self.bearer_authorized() or self.session_authorized()

            def send_session_cookie(self):
                issued = str(int(time.time()))
                message = f'1.{issued}'.encode()
                signature = hmac.new(owner.token.encode(), message, hashlib.sha256).hexdigest()
                cookie = SimpleCookie()
                cookie[SESSION_COOKIE] = f'1.{issued}.{signature}'
                morsel = cookie[SESSION_COOKIE]
                morsel['path'] = '/'
                morsel['max-age'] = str(SESSION_MAX_AGE)
                morsel['expires'] = formatdate(time.time() + SESSION_MAX_AGE, usegmt=True)
                morsel['httponly'] = True
                morsel['samesite'] = 'Strict'
                self.send_header('Set-Cookie', morsel.OutputString())

            def do_GET(self):
                if not self.valid_host():
                    self.respond(403, {'error': 'Invalid Host'})
                elif self.path == '/':
                    html = Path(__file__).with_name('web.html').read_text(encoding='utf-8')
                    self.respond(200, html.replace('__LOCAL_TOKEN__', json.dumps(owner.token if owner.local else '')), 'text/html')
                elif (match := re.fullmatch(r'/api/flights/([A-Fa-f0-9]{6})/trail', urlsplit(self.path).path)):
                    if not self.authorized():
                        self.respond(401, {'error': 'Enter the configured web token'})
                        return
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if (set(query) - {'cursor'} or len(query.get('cursor', [])) > 1
                            or any(len(value) > 128 for value in query.get('cursor', []))):
                        self.respond(400, {'error': 'Invalid trail cursor query'})
                        return
                    cursor = query.get('cursor', [None])[0]
                    try:
                        self.respond(200, control.flight_trail(match[1].upper(), cursor),
                                     session=self.bearer_authorized())
                    except KeyError:
                        self.respond(404, {'error': 'Aircraft is no longer tracked'})
                elif self.path == '/api/state':
                    if not self.authorized():
                        self.respond(401, {'error': 'Enter the configured web token'})
                    else:
                        # Exchange a supplied token for an HttpOnly signed session;
                        # later requests authenticate with the cookie instead.
                        self.respond(200, control.snapshot(), session=self.bearer_authorized())
                else:
                    self.respond(404, {'error': 'Not found'})

            def do_POST(self):
                origin = self.headers.get('Origin')
                if not self.valid_host() or (origin and origin != 'http://' + self.headers.get('Host', '')):
                    self.respond(403, {'error': 'Cross-origin request rejected'})
                    return
                if not self.authorized():
                    self.respond(401, {'error': 'Unauthorized'})
                    return
                session = self.bearer_authorized()
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 65536 or self.headers.get_content_type() != 'application/json':
                        raise ValueError('Expected JSON body of at most 64 KiB')
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError('Expected an object')
                    if self.path == '/api/config':
                        control.update_config(payload.get('config'), payload.get('revision'))
                    elif self.path == '/api/control':
                        control.set_overrides(payload)
                    else:
                        self.respond(404, {'error': 'Not found'})
                        return
                    self.respond(200, {'ok': True, 'revision': control.settings()[1]}, session=session)
                except (ValueError, TypeError) as error:
                    self.respond(400, {'error': str(error)})
                except OSError:
                    self.respond(500, {'error': 'Unable to save configuration; settings have not changed'})

            def setup(self):
                super().setup()
                self.connection.settimeout(5)

        self.httpd = ThreadingHTTPServer((config.web_host, config.web_port), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name='web-control')
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
