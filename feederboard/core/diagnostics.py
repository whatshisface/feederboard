"""Credential-free runtime status and read-only diagnostic reports."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time


def write_status(path, payload):
    if not path:
        return
    target = Path(path)
    temporary = target.with_name(target.name + '.tmp')
    temporary.write_text(json.dumps(dict(payload, updated_at=time.time()), indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, target)


def diagnose(config):
    report = {'status': None, 'cache': {}, 'api_usage_today_utc': [],
              'budgets': {'results_per_utc_hour': config.api_hourly_limit,
                          'results_per_utc_day': config.api_daily_limit,
                          'flightaware_daily_limit_usd': config.flightaware_daily_limit_usd,
                          'flightaware_monthly_limit_usd': config.flightaware_monthly_limit_usd},
              'providers': {'airframes': config.airframes_enabled and bool(config.airframes_api_key),
                            'flightradar24': config.flightradar_enabled and bool(config.flightradar_api_key),
                            'flightaware': config.flightaware_enabled and bool(config.flightaware_api_key)}}
    try:
        status = json.loads(Path(config.status_file).read_text())
        report['status_age_seconds'] = max(0, time.time() - status['updated_at'])
        report['status'] = status
    except (OSError, ValueError, KeyError, TypeError):
        report['status_note'] = 'No valid runtime status file is available.'
    try:
        path = Path(config.cache_database_file).resolve()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
            tables = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ('flight_metadata', 'airport_metadata', 'aircraft_metadata'):
                if table in tables:
                    report['cache'][table] = database.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
            if 'api_usage' in tables:
                day = int(time.time() // 86400) * 24
                columns = {row[1] for row in database.execute('PRAGMA table_info(api_usage)')}
                results = 'SUM(results)' if 'results' in columns else '0'
                reserved = 'SUM(reserved)' if 'reserved' in columns else '0'
                report['api_usage_today_utc'] = [dict(zip(('provider', 'endpoint', 'requests', 'results', 'reserved', 'successes', 'errors', 'denied'), row))
                    for row in database.execute(f"""SELECT provider, endpoint, SUM(requests), {results}, {reserved},
                         SUM(successes), SUM(errors), SUM(denied)
                         FROM api_usage WHERE hour >= ? AND hour < ? GROUP BY provider, endpoint""", (day, day + 24))]
    except sqlite3.Error as error:
        report['cache_note'] = type(error).__name__
    return report
