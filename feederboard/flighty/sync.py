"""Send priority-only revision-checked changes to the existing board API."""
import json
import errno
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SyncError(Exception):
    pass


LAN_RETRY_DELAYS = (1, 2, 4, 8, 15)
LAN_ERRORS = {errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EACCES, errno.EPERM}
log = logging.getLogger(__name__)


def connection_error(error):
    """Keep the OS cause without echoing URLs, proxy credentials, or bodies."""
    reason = error.reason if isinstance(error, URLError) else error
    number = getattr(reason, 'errno', None)
    if isinstance(number, int):
        description = f'{errno.errorcode.get(number, "OS error")} ({number}): {os.strerror(number)}'
    else:
        description = type(reason).__name__
    message = f'Board connection failed: {description}'
    if sys.platform == 'darwin' and number in LAN_ERRORS:
        message += '; check the app\'s Local Network access in System Settings > Privacy & Security'
    return message


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise SyncError('Board redirected a request; check board_url')


class BoardClient:
    def __init__(self, url, token):
        parts = urlsplit(url)
        if (parts.scheme not in {'http', 'https'} or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment
                or parts.path not in {'', '/'}):
            raise ValueError('board_url must be an HTTP(S) origin without credentials or a path')
        if not token or not token.isascii() or any(not 33 <= ord(char) <= 126 for char in token):
            raise ValueError('Set board_token or the configured token environment variable')
        self.url = url.rstrip('/')
        self.token = token
        self.opener = build_opener(NoRedirect())

    def request(self, path, payload=None):
        headers = {'Authorization': 'Bearer ' + self.token}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers['Content-Type'] = 'application/json'
        request = Request(self.url + path, body, headers)
        for attempt in range(len(LAN_RETRY_DELAYS) + 1):
            try:
                return self._request(request)
            except (URLError, OSError) as error:
                reason = error.reason if isinstance(error, URLError) else error
                # A macOS agent must stay alive long enough for local-network
                # permission evaluation/the prompt. Retry reads only: repeating
                # an ambiguously completed configuration POST is not safe.
                if (payload is None and sys.platform == 'darwin'
                        and getattr(reason, 'errno', None) in LAN_ERRORS
                        and attempt < len(LAN_RETRY_DELAYS)):
                    delay = LAN_RETRY_DELAYS[attempt]
                    log.warning('%s; retrying in %ss', connection_error(error), delay)
                    time.sleep(delay)
                    continue
                raise SyncError(connection_error(error)) from None

    def _request(self, request):
        try:
            with self.opener.open(request, timeout=10) as response:
                return json.load(response)
        except HTTPError as error:
            with error:
                if error.code == 400 and request.data is not None:
                    # Only a stale revision merits retrying; other validation failures
                    # must not be treated as successful synchronization.
                    message = error.read(65536)
                    if b'Configuration changed' in message:
                        raise SyncError('revision conflict') from None
                raise SyncError(f'Board returned HTTP {error.code}; check its address/token/settings') from None
        except ValueError:
            raise SyncError('Board returned an invalid JSON response') from None


def write_state(path, value):
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def synchronize(client, desired, state_path):
    """Preserve manual priorities; retire only entries this app introduced.

    Store intended ownership before POST so interrupted or ambiguous writes
    can be reconciled on the next successful run. Run one sync process per state.
    """
    desired = list(dict.fromkeys(desired))
    path = Path(state_path)
    saved = json.loads(path.read_text()) if path.exists() else {'board_url': client.url, 'owned': []}
    if saved.get('board_url') != client.url:
        raise SyncError('State belongs to a different board; use a separate state_file')
    owned = saved.get('owned')
    if not isinstance(owned, list) or any(not isinstance(item, str) for item in owned):
        raise SyncError('Invalid ownership state; restore the previous state_file')
    for attempt in range(3):
        snapshot = client.request('/api/state')
        try:
            current = snapshot['config']['priority_flights']
            revision = snapshot['revision']
        except (KeyError, TypeError):
            raise SyncError('Board returned an incompatible settings response') from None
        if (not isinstance(current, list) or any(not isinstance(number, str) for number in current)
                or type(revision) is not int):
            raise SyncError('Board returned an incompatible settings response')
        manual = [number for number in current if number not in owned]
        merged = list(dict.fromkeys(manual + desired))
        if len(merged) > 256:
            raise SyncError('Combined manual and Flighty priorities exceed the board limit of 256')
        next_owned = [number for number in desired if number in owned or number not in current]
        if merged == current:
            write_state(path, {'board_url': client.url, 'owned': next_owned})
            return False
        # Keep retired ownership until the remote removal is acknowledged.
        write_state(path, {'board_url': client.url, 'owned': list(dict.fromkeys(owned + next_owned))})
        try:
            result = client.request('/api/config', {'config': {'priority_flights': merged}, 'revision': revision})
            if not isinstance(result, dict) or result.get('ok') is not True:
                raise SyncError('Board did not acknowledge the priority update')
        except SyncError as error:
            if str(error) == 'revision conflict' and attempt < 2:
                continue
            raise
        write_state(path, {'board_url': client.url, 'owned': next_owned})
        return True
    raise SyncError('Board settings kept changing; try again later')
