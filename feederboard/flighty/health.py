"""Persistent, credential-free evidence of completed synchronization attempts."""
from datetime import datetime, timezone
import json
from pathlib import Path

from .sync import write_state


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def load_status(settings):
    path = Path(settings['status_file'])
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Invalid Flighty status file')
    if value.get('board_url') != settings['board_url'].rstrip('/') or value.get('source_database') != settings['source_database']:
        return {}
    return value


def begin_attempt(settings):
    previous = load_status(settings)
    value = dict(board_url=settings['board_url'].rstrip('/'), source_database=settings['source_database'],
                 state='syncing', last_attempt_at=utc_now(), last_success_at=previous.get('last_success_at'),
                 last_success_priorities=previous.get('last_success_priorities', []), error=None)
    write_state(settings['status_file'], value)
    return value


def finish_attempt(settings, status, *, priorities=None, changed=False, error=None):
    status = dict(status, state='error' if error else 'ok', last_completed_at=utc_now(), error=error)
    if error is None:
        status.update(last_success_at=status['last_completed_at'], last_success_priorities=priorities,
                      changed=changed)
    write_state(settings['status_file'], status)


def health_report(settings, *, now=None):
    value = load_status(settings)
    if not value:
        return dict(healthy=False, state='never_synced', message='No sync status for this board/source yet')
    now = now or datetime.now(timezone.utc)
    completed = value.get('last_success_at')
    age = (now - datetime.fromisoformat(completed)).total_seconds() if completed else None
    healthy = (value.get('state') in {'ok', 'syncing'} and age is not None
               and -60 <= age <= max(900, settings['interval_seconds'] * 3))
    return dict(value, healthy=healthy, last_success_age_seconds=round(age) if age is not None else None)
