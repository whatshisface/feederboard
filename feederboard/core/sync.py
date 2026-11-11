"""Explicit, pull-only cache synchronization; no receiver or provider workers."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
import json
import math
import sqlite3
import sys
import time

from .cache import CacheDatabase
from .config import AppConfig, load_config
from .peer_cache import PeerCache, PeerRequestError
from .peer_protocol import endpoint
from . import peer_records as records

DEFAULT_TIMEOUT = 300
MAX_PAGES = 10000
PAGE_INTERVAL = .05  # Leave replay-cache capacity for ordinary board traffic.


def peer_timeout(seconds):
    suggested = min(3600, max(600, math.ceil(seconds * 2)))
    return PeerRequestError('peer_timeout',
        f'Peer sync exceeded its {seconds:g}-second time limit; '
        f'rerun with --timeout {suggested}. Completed pages were retained')


def sync_peer(client, database, address, *, timeout=DEFAULT_TIMEOUT, seen_nodes=None):
    """Import bounded pages. Completed pages survive errors or interruption."""
    endpoint(address)
    seen_nodes = seen_nodes if seen_nodes is not None else set()
    report = dict(address=address, node=None, status='error', pages=0,
                  received={kind: 0 for kind in records.KINDS},
                  imported={kind: 0 for kind in records.KINDS}, error=None, error_code=None)
    deadline = time.monotonic() + timeout
    next_request = 0
    try:
        for kind in records.KINDS:
            cursor = ''
            while True:
                now = time.monotonic()
                if next_request > now:
                    time.sleep(min(next_request - now, max(0, deadline - now)))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise peer_timeout(timeout)
                if report['pages'] >= MAX_PAGES:
                    raise ValueError('Peer sync exceeded its page limit')
                scan = dict(kind=kind, after=cursor, limit=records.PAGE_SIZE)
                next_request = time.monotonic() + PAGE_INTERVAL
                response = client.fetch_page(address, scan, timeout=min(2, remaining))
                if response is None:
                    if time.monotonic() >= deadline:
                        raise peer_timeout(timeout)
                    raise PeerRequestError('request', 'Peer returned no sync page')
                node = response['node']
                if report['node'] is None:
                    report['node'] = node
                    if node in seen_nodes:
                        report['status'] = 'duplicate'
                        return report
                elif node != report['node']:
                    raise ValueError('Peer identity changed during synchronization')
                page = response['page']
                wanted = records.validate_page(page, scan)
                count = records.import_records(database, page['records'], wanted,
                                                max_flight_seconds=client.config.flight_cache_seconds, bulk=True) if page['records'][kind] else 0
                report['pages'] += 1
                report['received'][kind] += len(page['records'][kind])
                report['imported'][kind] += count
                if page['next_cursor'] is None:
                    break
                cursor = page['next_cursor']
        report['status'] = 'complete'
        seen_nodes.add(report['node'])
    except PeerRequestError as error:
        if time.monotonic() >= deadline:
            error = peer_timeout(timeout)
        report['error'], report['error_code'] = str(error), error.code
    except ValueError as error:
        report['error'], report['error_code'] = str(error), 'validation'
    except (OSError, sqlite3.Error) as error:
        report['error'] = f'Cache synchronization failed ({type(error).__name__})'
        report['error_code'] = 'cache'
    return report


def run_sync(config, *, discovery_seconds=3, timeout=DEFAULT_TIMEOUT):
    # Explicit maintenance is allowed while automatic sharing/gathering is off.
    # Validating a replaced config still requires a distinct, strong peer secret.
    config = replace(config, peer_enabled=True)
    with closing(CacheDatabase(config.cache_database_file, None, None)) as database, closing(PeerCache(config)) as client:
        client.start_client(database)
        if config.peer_discovery and discovery_seconds:
            time.sleep(discovery_seconds)
        addresses = client.addresses()
        seen_nodes = set()
        results = [sync_peer(client, database, address, timeout=timeout, seen_nodes=seen_nodes)
                   for address in addresses]
        complete = any(result['status'] == 'complete' for result in results)
        ok = complete and all(result['status'] in ('complete', 'duplicate') for result in results)
        return dict(ok=ok, peers=results,
                    imported={kind: sum(result['imported'][kind] for result in results) for kind in records.KINDS},
                    discovery_error=client.snapshot()['discovery_error'],
                    error=None if results else 'No peers found; enable sharing on another board or specify --peer IPv4:port')


def bounded_number(minimum, maximum):
    def parse(value):
        result = float(value)
        if not math.isfinite(result) or not minimum <= result <= maximum:
            raise argparse.ArgumentTypeError(f'must be within {minimum}..{maximum} seconds')
        return result
    return parse


def peer_address(value):
    try:
        endpoint(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description='Pull cached flight, aircraft and airport metadata from authenticated LAN peers; no paid API calls.')
    parser.add_argument('--config', default='feederboard.yaml', help='YAML configuration containing the shared peer_token')
    parser.add_argument('--peer', action='append', type=peer_address, help='LAN IPv4:port; repeat for multiple peers (replaces discovery/configured peers)')
    parser.add_argument('--discovery-seconds', type=bounded_number(0, 30), default=3, help='mDNS discovery wait, default 3 seconds')
    parser.add_argument('--timeout', type=bounded_number(.1, 3600), default=DEFAULT_TIMEOUT, help='Maximum seconds per peer, default 300')
    args = parser.parse_args(argv)
    try:
        try:
            values = load_config(args.config, required=True)
        except SystemExit as error:
            parser.error(str(error))
        config = AppConfig(**dict(values, config=args.config))
        if args.peer:
            config = replace(config, peer_addresses=tuple(args.peer), peer_discovery=False)
        report = run_sync(config, discovery_seconds=args.discovery_seconds, timeout=args.timeout)
    except (ValueError, OSError, sqlite3.Error) as error:
        message = str(error) if isinstance(error, ValueError) else f'Unable to synchronize cache ({type(error).__name__})'
        parser.error(message)
    except KeyboardInterrupt:
        print('Cache sync interrupted; completed pages were retained.', file=sys.stderr)
        return 130
    print(json.dumps(report, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
