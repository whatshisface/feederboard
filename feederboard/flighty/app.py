"""Small companion CLI: inspect, preview, sync once, or sync continuously."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading

from ruamel.yaml import YAML, YAMLError

from .source import FLIGHTY_QUERY, PASSENGER_FLIGHTY_QUERY, extract_flights, inspect_source
from .health import begin_attempt, finish_attempt, health_report
from .sync import BoardClient, SyncError, synchronize


def load_settings(path, *, source_root=None):
    path = Path(path).resolve()
    try:
        settings = YAML(typ='safe').load(path.read_text(encoding='utf-8'))
    except YAMLError:
        raise ValueError('Invalid Flighty YAML; check syntax (credential values are not logged)') from None
    if not isinstance(settings, dict):
        raise ValueError('Flighty configuration must be a YAML mapping')
    defaults = dict(source_root='~/Library/Containers/com.flightyapp.flighty/Data/Documents',
                    source_database='MainFlightyDatabase.db', source_query='', timestamp_format='unix',
                    days=7, include_manually_tracked_flights=True,
                    board_url='http://10.0.1.180:8888', board_token='',
                    board_token_env='FEEDERBOARD_WEB_TOKEN', state_file='flighty-state.json',
                    status_file='flighty-status.json',
                    interval_seconds=300)
    if set(settings) - defaults.keys():
        raise ValueError('Unknown Flighty configuration setting')
    defaults.update(settings)
    if source_root is not None:
        defaults['source_root'] = source_root
    for key, value in defaults.items():
        if key == 'include_manually_tracked_flights':
            if type(value) is not bool:
                raise ValueError('include_manually_tracked_flights must be true or false')
        elif key in {'days', 'interval_seconds'}:
            if type(value) is not int or value <= 0:
                raise ValueError(f'{key} must be a positive integer')
        elif not isinstance(value, str):
            raise ValueError(f'{key} must be a string')
    if defaults['timestamp_format'] not in {'iso8601', 'unix', 'apple'}:
        raise ValueError('timestamp_format must be iso8601, unix, or apple')
    for key in ('source_root', 'state_file', 'status_file'):
        target = Path(defaults[key]).expanduser()
        defaults[key] = str(target if target.is_absolute() else path.parent / target)
    if defaults['source_database']:
        target = Path(defaults['source_database']).expanduser()
        defaults['source_database'] = str(target if target.is_absolute() else Path(defaults['source_root']) / target)
    if defaults['status_file'] in {defaults['state_file'], defaults['state_file'] + '.lock', defaults['source_database'], str(path)}:
        raise ValueError('status_file must be separate from configuration, ownership, lock, and source database')
    return defaults


def read_flights(settings):
    if not settings['source_database']:
        raise ValueError('Set source_database to MainFlightyDatabase.db, or inspect for a custom database')
    builtin = FLIGHTY_QUERY if settings['include_manually_tracked_flights'] else PASSENGER_FLIGHTY_QUERY
    return extract_flights(settings['source_database'], settings['source_query'] or builtin,
                           settings['timestamp_format'], settings['days'])


def sync_once(settings):
    status = begin_attempt(settings)
    try:
        token = settings['board_token'] or os.getenv(settings['board_token_env'], '')
        client = BoardClient(settings['board_url'], token)
        flights = read_flights(settings)
        numbers = list(dict.fromkeys(flight.number for flight in flights))
        changed = synchronize(client, numbers, settings['state_file'])
    except (OSError, ValueError, sqlite3.Error, SyncError) as error:
        finish_attempt(settings, status, error=error_message(error))
        raise
    finish_attempt(settings, status, priorities=numbers, changed=changed)
    print(f'{datetime.now(timezone.utc).isoformat()}: {len(numbers)} upcoming priorities; '
          + ('board updated' if changed else 'already current'), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Sync your and friends\' upcoming Flighty flights to Feederboard priorities.')
    parser.add_argument('command', choices=('inspect', 'preview', 'sync', 'watch', 'status'))
    parser.add_argument('--config', default='flighty.yaml')
    parser.add_argument('--source-root', help='Override the Flighty data folder, e.g. to preview a local copy')
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config, source_root=args.source_root)
        if args.command == 'status':
            status = health_report(settings)
            print(json.dumps(status, indent=2))
            return 0 if status['healthy'] else 1
        if args.command == 'inspect':
            print(json.dumps(inspect_source(settings['source_root']), indent=2))
            return 0
        if args.command == 'preview':
            flights = read_flights(settings)
            print(json.dumps([dict(flight_number=flight.number, departure_utc=flight.departure.isoformat(),
                                   traveler_kind=flight.traveler_kind) for flight in flights], indent=2))
            return 0
        # Cross-process ownership must not be raced by a second CLI or watcher.
        lock_path = settings['state_file'] + '.lock'
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, 'w') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SyncError('Another Flighty sync is using this state_file') from None
            while True:
                try:
                    sync_once(settings)
                except (OSError, ValueError, sqlite3.Error, SyncError) as error:
                    if args.command != 'watch':
                        raise
                    report_error(error)
                if args.command != 'watch':
                    return 0
                threading.Event().wait(settings['interval_seconds'])
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error, SyncError) as error:
        report_error(error)
        return 1


def report_error(error):
    print(f'Flighty sync: {error_message(error)}', file=sys.stderr, flush=True)


def error_message(error):
    # Database diagnostics can contain private SQL/values; expose only the type.
    if isinstance(error, sqlite3.OperationalError) and str(error) == 'unable to open database file':
        return 'Cannot open Flighty database; check source path and macOS privacy access'
    return type(error).__name__ if isinstance(error, (OSError, sqlite3.Error)) else str(error)
