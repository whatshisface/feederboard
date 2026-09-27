"""One validated configuration shared by JSON, CLI, and the runtime."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, fields
import json
import math
import os
from pathlib import Path
import re


def parse_overview_zoom_levels(value: object) -> tuple[float, ...]:
    values = value.split(',') if isinstance(value, str) else value
    try:
        levels = tuple(float(level) for level in values)
        if not levels or any(not math.isfinite(level) or level <= 0 for level in levels):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError('zoom levels must be finite positive numbers') from error
    return levels


@dataclass(frozen=True)
class AppConfig:
    display: str = 'terminal'
    latitude: float = 38.85644
    longitude: float = -77.18697
    host: str = '10.0.1.230'
    port: int = 30003
    closest_count: int = 5
    dwell_seconds: float = 10
    stale_seconds: float = 120
    position_stale_seconds: float = 60
    flightradar_api_key: str = ''
    flightaware_api_key: str = ''
    flightradar_enabled: bool = True
    flightaware_enabled: bool = True
    cache_database_file: str = 'feederboard-cache.sqlite3'
    flight_cache_seconds: float = 900
    metadata_retry_seconds: float = 30
    api_hourly_limit: int = 0
    api_daily_limit: int = 0
    overview_interval_seconds: float = 60
    overview_duration_seconds: float = 20
    list_duration_seconds: float = 20
    list_page_seconds: float = 5
    list_api_lookups: bool = False
    overview_radius_miles: float = 200
    overview_zoom_levels: tuple[float, ...] = (1.0, 2.0, 3.0)
    brightness: float = 100
    night_enabled: bool = False
    night_brightness: float = 20
    night_start: str = '22:00'
    night_end: str = '07:00'
    airborne_only: bool = False
    min_altitude_ft: int | None = None
    max_altitude_ft: int | None = None
    max_distance_nm: float | None = None
    pin: str = ''
    scene: str = 'auto'
    map_details: bool = True
    trail_points: int = 64
    trail_duration_seconds: float = 120
    status_file: str = 'feederboard-status.json'
    log_level: str = 'WARNING'
    replay: str = ''
    replay_interval: float = 0.2
    replay_speed: float = 1
    replay_loop: bool = False
    once: bool = False
    diagnose: bool = False
    config: str = 'feederboard.json'

    def __post_init__(self) -> None:
        integer_keys = {'port', 'closest_count', 'api_hourly_limit', 'api_daily_limit',
                        'trail_points', 'min_altitude_ft', 'max_altitude_ft'}
        optional = {'min_altitude_ft', 'max_altitude_ft', 'max_distance_nm'}
        float_keys = {'latitude', 'longitude', 'max_distance_nm', 'brightness',
                      'night_brightness', 'replay_interval', 'replay_speed'}
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name in optional and value is None:
                continue
            if field.name == 'overview_zoom_levels':
                object.__setattr__(self, field.name, parse_overview_zoom_levels(value))
            elif field.name in integer_keys:
                if type(value) is not int:
                    raise ValueError(f'{field.name} must be an integer')
            elif field.name in float_keys or field.name.endswith('_seconds') or field.name == 'overview_radius_miles':
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError(f'{field.name} must be a finite number')
            elif type(field.default) is bool:
                if type(value) is not bool:
                    raise ValueError(f'{field.name} must be true or false (without quotes)')
            elif not isinstance(value, str):
                raise ValueError(f'{field.name} must be a string')
        if self.display not in {'terminal', 'panel'}:
            raise ValueError('display must be terminal or panel')
        if self.scene not in {'auto', 'flight', 'overview', 'list'}:
            raise ValueError('scene must be auto, flight, overview, or list')
        if self.log_level not in {'DEBUG', 'INFO', 'WARNING', 'ERROR'}:
            raise ValueError('log_level must be DEBUG, INFO, WARNING, or ERROR')
        if not -90 <= self.latitude <= 90 or not -180 <= self.longitude <= 180:
            raise ValueError('latitude/longitude are outside geographic bounds')
        if not 1 <= self.port <= 65535:
            raise ValueError('port must be within 1..65535')
        positive = ('closest_count', 'dwell_seconds', 'stale_seconds', 'position_stale_seconds',
                    'flight_cache_seconds', 'metadata_retry_seconds', 'overview_interval_seconds',
                    'list_page_seconds', 'overview_radius_miles', 'replay_speed', 'replay_interval',
                    'trail_duration_seconds')
        for name in positive:
            if getattr(self, name) <= 0:
                raise ValueError(f'{name} must be positive')
        for name in ('overview_duration_seconds', 'list_duration_seconds', 'api_hourly_limit', 'api_daily_limit', 'trail_points'):
            if getattr(self, name) < 0:
                raise ValueError(f'{name} must be nonnegative')
        if self.trail_points > 64:
            raise ValueError('trail_points must be within 0..64')
        if self.max_distance_nm is not None and self.max_distance_nm <= 0:
            raise ValueError('max_distance_nm must be positive')
        if self.min_altitude_ft is not None and self.max_altitude_ft is not None and self.min_altitude_ft > self.max_altitude_ft:
            raise ValueError('min_altitude_ft must not exceed max_altitude_ft')
        for name in ('brightness', 'night_brightness'):
            if not 0 <= getattr(self, name) <= 100:
                raise ValueError(f'{name} must be within 0..100')
        for name in ('night_start', 'night_end'):
            if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', getattr(self, name)):
                raise ValueError(f'{name} must use 24-hour HH:MM')
        if not self.host.strip() or not self.cache_database_file.strip():
            raise ValueError('host and cache_database_file must not be empty')


CONFIG_KEYS = frozenset(field.name for field in fields(AppConfig))


def validate_values(values: dict) -> dict:
    unknown = set(values) - CONFIG_KEYS
    if unknown:
        raise ValueError('Unknown configuration keys: ' + ', '.join(sorted(unknown)))
    normalized = asdict(AppConfig(**values))
    return {key: normalized[key] for key in values}


def load_config(path: str, *, required: bool = False) -> dict:
    config_path = Path(path)
    if not config_path.exists() and not required:
        return {}
    try:
        contents = json.loads(config_path.read_text(encoding='utf-8'))
        if not isinstance(contents, dict):
            raise ValueError('must contain a JSON object')
        return validate_values(contents)
    except (OSError, ValueError, argparse.ArgumentTypeError) as error:
        raise SystemExit(f'Unable to read configuration {config_path}: {error}') from error


def build_parser(config: dict | None = None, config_path: str = 'feederboard.json') -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='Display nearby SBS aircraft. Use --diagnose for health and API usage.')
    defaults = asdict(AppConfig())
    defaults.update(flightradar_api_key=os.getenv('FR24_API_TOKEN', ''),
                    flightaware_api_key=os.getenv('FLIGHTAWARE_API_KEY', ''), config=config_path)
    integer_keys = {'port', 'closest_count', 'api_hourly_limit', 'api_daily_limit',
                    'trail_points', 'min_altitude_ft', 'max_altitude_ft'}
    for field in fields(AppConfig):
        name = field.name
        kwargs = {'default': defaults[name]}
        if type(field.default) is bool:
            kwargs['action'] = argparse.BooleanOptionalAction
        elif name == 'overview_zoom_levels':
            kwargs['type'] = parse_overview_zoom_levels
        elif name in integer_keys:
            kwargs['type'] = int
        elif name.endswith('_seconds') or name in {'latitude', 'longitude', 'overview_radius_miles', 'brightness', 'night_brightness', 'max_distance_nm', 'replay_interval', 'replay_speed'}:
            kwargs['type'] = float
        else:
            kwargs['type'] = str
        parser.add_argument('--' + name.replace('_', '-'), **kwargs)
    if config:
        try:
            validated = validate_values(config)
        except (ValueError, argparse.ArgumentTypeError) as error:
            parser.error(str(error))
        parser.set_defaults(**{key: value for key, value in validated.items()
                               if key not in {'flightradar_api_key', 'flightaware_api_key'} or value})
    return parser
