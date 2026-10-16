"""Explicit, FR24-only backfill of missing Jazz commercial flight identities.

Run with --apply to make paid lookups; the default is a read-only preview.
This command is never invoked automatically by the display application.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
import time

from .cache import CACHE_VERSION, CacheDatabase
from .config import AppConfig, build_parser, load_config
from .credit_usage import CreditUsage
from .identity import marketing_icao
from .presentation import airline_ident
from .providers import AirportCodeResolver, ApiTransport, FlightProviders


def candidates(path: str, *, retry_rate_limited=False) -> list[tuple[str, float]]:
    """Preview only missing, unexpired Jazz entries, excluding prior attempts."""
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        columns = {row[1] for row in connection.execute('PRAGMA table_info(flight_metadata)')}
        missing = "(marketed_ident IS NULL OR trim(marketed_ident) = '')" if 'marketed_ident' in columns else '1'
        attempted = connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'identity_backfill_attempts'").fetchone()
        retry = "AND NOT (a.outcome = 'rate_limited' AND a.attempted_at <= ?)" if retry_rate_limited else ''
        unattempted = f'''AND NOT EXISTS (SELECT 1 FROM identity_backfill_attempts a
            WHERE a.callsign = f.callsign AND a.expires_at = f.expires_at {retry})''' if attempted else ''
        parameters = (CACHE_VERSION, time.time())
        if attempted and retry_rate_limited:
            parameters += (time.time() - 60,)
        return connection.execute(f'''SELECT callsign, expires_at FROM flight_metadata f
            WHERE callsign LIKE 'JZA%' AND version = ? AND expires_at > ? AND {missing}
            {unattempted} ORDER BY callsign''', parameters).fetchall()


def run_backfill(database, flights, providers, transport, *, interval_seconds=0,
                 retry_rate_limited=False, progress=None):
    """One latest-summary request per claimed entry; no fallback or airport calls."""
    database.prepare_identity_backfill()
    report = dict(candidates=len(flights), attempted=0, updated=0, no_number=0,
                  errors=0, skipped=0, requests=0, stopped_reason=None)
    initial_requests = transport.requests_made
    next_request = 0
    for callsign, expires_at in flights:
        if not database.claim_identity_backfill(callsign, expires_at, retry_rate_limited=retry_rate_limited):
            report['skipped'] += 1
            continue
        before = transport.requests_made
        try:
            delay = max(0, next_request - time.monotonic())
            if delay:
                time.sleep(delay)
            next_request = time.monotonic() + interval_seconds
            # No observed hex: reuse the latest leg for this flight number,
            # including completed flights. Do not expand to ten results.
            metadata = providers.flightradar(callsign, marketing_icao(callsign[:3]))
        except Exception:
            database.finish_identity_backfill(callsign, expires_at, 'error')
            raise
        if transport.last_error:
            if transport.requests_made == before:
                database.release_identity_backfill(callsign, expires_at)
            else:
                report['attempted'] += 1
                report['errors'] += 1
                outcome = 'rate_limited' if transport.last_error == 'flightradar24: HTTP 429' else 'error'
                database.finish_identity_backfill(callsign, expires_at, outcome)
            # Do not amplify failures, budget denials, or credit-check pauses.
            report['stopped_reason'] = transport.last_error
            break
        report['attempted'] += 1
        if metadata and airline_ident(metadata.marketed_ident):
            if database.finish_identity_backfill(callsign, expires_at, 'updated', metadata):
                report['updated'] += 1
            else:
                report['skipped'] += 1
        else:
            database.finish_identity_backfill(callsign, expires_at, 'no_number')
            report['no_number'] += 1
        if progress:
            progress(callsign, dict(report))
    report['requests'] = transport.requests_made - initial_requests
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='feederboard.json')
    parser.add_argument('--apply', action='store_true', help='Make paid FR24 lookups and update identity fields')
    parser.add_argument('--interval-seconds', type=float, default=10,
                        help='Space flight requests by this many seconds (1..60, default 10)')
    parser.add_argument('--retry-rate-limited', action='store_true',
                        help='Retry only HTTP 429 entries after at least a 60-second cooldown')
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval_seconds) or not 1 <= args.interval_seconds <= 60:
        parser.error('--interval-seconds must be within 1..60')
    config = AppConfig(**vars(build_parser(load_config(args.config, required=True), args.config).parse_args([])))
    try:
        flights = candidates(config.cache_database_file, retry_rate_limited=args.retry_rate_limited)
        if not args.apply:
            print(json.dumps(dict(candidates=len(flights), callsigns=[row[0] for row in flights],
                                  requests=0, apply=False)))
            return 0
        if not flights:
            print(json.dumps(dict(candidates=0, requests=0, updated=0)))
            return 0
        if not config.flightradar_enabled or not config.flightradar_api_key:
            parser.error('FR24 must be enabled with an API key to apply the backfill')
        with closing(CacheDatabase(config.cache_database_file, None, None)) as database:
            usage = CreditUsage(database, config.flightradar_api_key, config.api_daily_limit)
            # Reuse fresh persisted hourly verification rather than generating
            # another startup check while the running board is using this key.
            previous = database.credit_check(usage.key)
            if previous:
                usage.session = previous[4] or ''
            checked_before = previous[0] if previous else None
            transport = ApiTransport(database, config.api_hourly_limit, config.api_daily_limit,
                                     credit_usage=usage)
            providers = FlightProviders(config.flightradar_api_key, None,
                                        AirportCodeResolver(None, database, transport), transport)
            def progress(callsign, report):
                print(f'{callsign}: {report["updated"]} updated, {report["no_number"]} without a number',
                      file=sys.stderr, flush=True)
            report = run_backfill(database, flights, providers, transport,
                                  interval_seconds=args.interval_seconds,
                                  retry_rate_limited=args.retry_rate_limited, progress=progress)
            checked_after = database.credit_check(usage.key)
            report['usage_checks'] = int(bool(checked_after and checked_after[0] != checked_before))
            print(json.dumps(report))
            return 1 if report['stopped_reason'] else 0
    except (OSError, sqlite3.Error) as error:
        parser.exit(1, f'Backfill failed ({type(error).__name__}); existing flight expiry is unchanged.\n')


if __name__ == '__main__':
    raise SystemExit(main())
