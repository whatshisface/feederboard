"""One validated configuration shared by YAML, CLI, and the runtime."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field, fields
import json
from io import StringIO

import math
import os
from pathlib import Path
import re
import sys
from string import Formatter
from urllib.parse import urlsplit

from ruamel.yaml import YAML, YAMLError

from .cache import DEFAULT_FLIGHT_CACHE_SECONDS
from .cli_help import COMMANDS, GROUPS, QUICK, metavar

PROVIDER_ENV = {
    'airframes_api_key': 'AIRFRAMES_API_KEY',
    'flightradar_api_key': 'FR24_API_TOKEN',
    'flightaware_api_key': 'FLIGHTAWARE_API_KEY',
}

INTEGER_KEYS = {'peer_port', 'port', 'web_port', 'screen_port', 'screen_map_brightness', 'screen_map_cache_max_tiles', 'closest_count', 'list_page_count',
                'api_hourly_limit', 'api_daily_limit', 'trail_points',
                'min_altitude_ft', 'max_altitude_ft', 'led_gpio_slowdown',
                'led_pwm_bits', 'led_pwm_dither_bits'}

PANEL_CONFIG_KEYS = ('led_hardware_mapping', 'led_rgb_sequence', 'led_gpio_slowdown',
                     'led_pwm_bits', 'led_pwm_dither_bits', 'led_rp1_pio', 'led_show_refresh_rate')


def parse_overrides(value, *, colors=False):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise ValueError('overrides must be a JSON object') from error
    if not isinstance(value, dict) or len(value) > 256:
        raise ValueError('overrides must be an object with at most 256 entries')
    result = {}
    for code, label in value.items():
        pattern = r'[A-Z]{3}' if colors else r'[A-Z0-9]{3,4}'
        if not isinstance(code, str) or not re.fullmatch(pattern, code.strip().upper()):
            raise ValueError('override keys must be airline ICAO or airport codes')
        if colors:
            if (not isinstance(label, (list, tuple)) or len(label) != 3
                    or any(type(channel) is not int or not 0 <= channel <= 255 for channel in label)):
                raise ValueError('airline color overrides must be RGB triples within 0..255')
            label = tuple(label)
        else:
            if not isinstance(label, str) or not re.fullmatch(r'[A-Z0-9]{3,4}', label.strip().upper()):
                raise ValueError('airport overrides must be three/four-character labels')
            label = label.strip().upper()
        result[code.strip().upper()] = label
    return result


def parse_map_zoom_levels(value: object) -> tuple[float, ...]:
    values = value.split(',') if isinstance(value, str) else value
    try:
        levels = tuple(float(level) for level in values)
        if not levels or any(not math.isfinite(level) or level <= 0 for level in levels):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError('zoom levels must be finite positive numbers') from error
    return levels


def parse_priority_flights(value):
    values = value.split(',') if isinstance(value, str) else value
    if not isinstance(values, (list, tuple)) or any(not isinstance(item, str) for item in values):
        raise ValueError('priority_flights must be a list of flight callsigns')
    flights = tuple(dict.fromkeys(item.strip().upper().replace(' ', '') for item in values if item.strip()))
    if len(flights) > 256 or any(not re.fullmatch(r'[A-Z0-9]{2,8}', item) for item in flights):
        raise ValueError('priority_flights must contain at most 256 callsigns of 2–8 letters/digits')
    return flights


def parse_friends_flights(value):
    """Normalize identifiers paired with absolute Unix expiration times."""
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict) or len(value) > 256:
        raise ValueError('friends_flights must map up to 256 callsigns to Unix expiration times')
    flights = {}
    for name, expires in value.items():
        names = parse_priority_flights([name])
        if len(names) != 1 or type(expires) is not int or not 0 < expires <= 253402300799:
            raise ValueError('friends_flights requires a callsign and a positive integer Unix expiration')
        if names[0] in flights:
            raise ValueError('friends_flights contains a duplicate callsign')
        flights[names[0]] = expires
    return flights


@dataclass(frozen=True)
class AppConfig:
    board_name: str = 'Feederboard'
    peer_enabled: bool = False
    peer_token: str = ''
    peer_host: str = '0.0.0.0'
    peer_port: int = 8787
    peer_discovery: bool = True
    peer_addresses: tuple[str, ...] = ()
    screen_port: int = 8081
    screen_location_source: str = 'manual'
    screen_receiver_location_file: str = ''
    screen_page_seconds: float = 12
    screen_map_brightness: int = 45
    screen_map_cache_file: str = 'feederboard-map-tiles.sqlite3'
    screen_map_cache_seconds: float = 31536000
    screen_map_cache_max_tiles: int = 16384
    screen_map_tile_url: str = 'https://tile.opentopomap.org/{z}/{x}/{y}.png'
    screen_map_attribution: str = '© OpenStreetMap contributors · SRTM | Map: OpenTopoMap (CC-BY-SA)'
    web_enabled: bool = False
    web_host: str = '127.0.0.1'
    web_port: int = 8080
    web_token: str = ''
    screen_enabled: bool = True
    gathering_enabled: bool = True
    schedule_enabled: bool = False
    schedule_start: str = '07:00'
    schedule_end: str = '22:00'
    priority_flights: tuple[str, ...] = ()
    friends_flights: dict[str, int] = field(default_factory=dict)
    friends_logo: str = ''
    display: str = 'terminal'
    led_hardware_mapping: str = 'regular'
    led_rgb_sequence: str = 'RGB'
    led_gpio_slowdown: int = 2
    led_pwm_bits: int = 10
    led_pwm_dither_bits: int = 2
    led_rp1_pio: bool = True
    led_show_refresh_rate: bool = False
    latitude: float = 38.8512
    longitude: float = -77.0402
    host: str = '127.0.0.1'
    port: int = 30003
    closest_count: int = 5
    single_dwell_seconds: float = 10
    stale_seconds: float = 120
    position_stale_seconds: float = 60
    airframes_api_key: str = ''
    flightradar_api_key: str = ''
    flightaware_api_key: str = ''
    airframes_enabled: bool = True
    flightradar_enabled: bool = True
    flightaware_enabled: bool = True
    flightaware_daily_limit_usd: float = 1.0
    flightaware_monthly_limit_usd: float = 9.5
    flightaware_usage_check_seconds: float = 600
    flightaware_request_cost_usd: float = .005
    cache_database_file: str = 'feederboard-cache.sqlite3'
    flight_cache_seconds: float = DEFAULT_FLIGHT_CACHE_SECONDS
    metadata_retry_seconds: float = 30
    api_hourly_limit: int = 0
    api_daily_limit: int = 0
    single_duration_seconds: float = 60
    map_duration_seconds: float = 20
    list_duration_seconds: float = 20
    list_page_count: int = 4
    list_api_lookups: bool = False
    map_api_lookups: bool = False
    airport_overrides: dict[str, str] = field(default_factory=dict)
    airline_color_overrides: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    map_background_brightness: float = 100
    map_radius_miles: float = 200
    map_zoom_levels: tuple[float, ...] = (1.0, 2.0, 3.0)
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
    config: str = 'feederboard.yaml'

    def __post_init__(self) -> None:
        optional = {'min_altitude_ft', 'max_altitude_ft', 'max_distance_nm'}
        float_keys = {'map_background_brightness', 'latitude', 'longitude', 'max_distance_nm', 'brightness',
                      'night_brightness', 'replay_interval', 'replay_speed'}
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name in optional and value is None:
                continue
            if field.name == 'peer_addresses':
                from .peer_protocol import endpoint
                addresses = value.split(',') if isinstance(value, str) else value
                if not isinstance(addresses, (list, tuple)) or len(addresses) > 8:
                    raise ValueError('peer_addresses must contain at most eight LAN IPv4:port addresses')
                if any(not isinstance(address, str) for address in addresses):
                    raise ValueError('peer_addresses must contain IPv4:port strings')
                addresses = tuple(dict.fromkeys(address.strip() for address in addresses))
                for address in addresses:
                    endpoint(address)
                object.__setattr__(self, field.name, addresses)
            elif field.name == 'friends_flights':
                object.__setattr__(self, field.name, parse_friends_flights(value))
            elif field.name == 'friends_logo':
                if not isinstance(value, str) or (value and not re.fullmatch(r'[A-Za-z0-9_-]+\.png', value)):
                    raise ValueError('friends_logo must be a PNG filename beside the configuration file')
            elif field.name == 'priority_flights':
                object.__setattr__(self, field.name, parse_priority_flights(value))
            elif field.name in {'airport_overrides', 'airline_color_overrides'}:
                object.__setattr__(self, field.name, parse_overrides(
                    value, colors=field.name == 'airline_color_overrides'))
            elif field.name == 'map_zoom_levels':
                object.__setattr__(self, field.name, parse_map_zoom_levels(value))
            elif field.name in INTEGER_KEYS:
                if type(value) is not int:
                    raise ValueError(f'{field.name} must be an integer')
            elif field.name in float_keys or field.name.endswith(('_seconds', '_usd')) or field.name == 'map_radius_miles':
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError(f'{field.name} must be a finite number')
            elif type(field.default) is bool:
                if type(value) is not bool:
                    raise ValueError(f'{field.name} must be true or false (without quotes)')
            elif not isinstance(value, str):
                raise ValueError(f'{field.name} must be a string')
        name = self.board_name.strip()
        if (not name or len(name.encode('utf-8')) > 63
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in name)):
            raise ValueError('board_name must contain 1-63 UTF-8 bytes without control characters')
        object.__setattr__(self, 'board_name', name)
        import ipaddress
        try:
            ipaddress.IPv4Address(self.peer_host)
        except ValueError as error:
            raise ValueError('peer_host must be an IPv4 bind address') from error
        if not 1 <= self.peer_port <= 65535:
            raise ValueError('peer_port must be within 1..65535')
        if self.peer_host != '0.0.0.0':
            from .peer_protocol import endpoint
            endpoint(f'{self.peer_host}:{self.peer_port}')
        if self.peer_enabled and self.cache_database_file == ':memory:':
            raise ValueError('peer sharing requires an on-disk cache_database_file')
        if self.peer_enabled and (len(self.peer_token) < 32 or len(self.peer_token) > 256):
            raise ValueError('peer_token must contain 32-256 characters when sharing is enabled')
        if any(ord(char) < 33 or ord(char) > 126 for char in self.peer_token):
            raise ValueError('peer_token must use printable ASCII without spaces')
        if self.peer_enabled and self.peer_token in {
            self.web_token, self.airframes_api_key, self.flightradar_api_key, self.flightaware_api_key,
        }:
            raise ValueError('peer_token must be different from web and provider tokens')
        if self.display not in {'terminal', 'panel'}:
            raise ValueError('display must be terminal or panel')
        for name in ('flightaware_daily_limit_usd', 'flightaware_monthly_limit_usd'):
            if not 0 <= getattr(self, name) <= 1_000_000:
                raise ValueError(f'{name} must be within 0..1000000; zero blocks paid calls')
        if not 0 < self.flightaware_request_cost_usd <= 1_000_000:
            raise ValueError('flightaware_request_cost_usd must be positive and at most 1000000')
        if not 60 <= self.flightaware_usage_check_seconds <= 3600:
            raise ValueError('flightaware_usage_check_seconds must be within 60..3600')
        if self.led_hardware_mapping not in {'regular', 'adafruit-hat', 'adafruit-hat-pwm', 'classic'}:
            raise ValueError('led_hardware_mapping must be regular, adafruit-hat, adafruit-hat-pwm, or classic')
        if sorted(self.led_rgb_sequence) != ['B', 'G', 'R']:
            raise ValueError('led_rgb_sequence must be a permutation of RGB')
        for name, low, high in [('led_gpio_slowdown', 0, 60), ('led_pwm_bits', 1, 11),
                                ('led_pwm_dither_bits', 0, 2)]:
            if not low <= getattr(self, name) <= high:
                raise ValueError(f'{name} must be within {low}..{high}')
        object.__setattr__(self, 'scene', {'flight': 'single', 'overview': 'map'}.get(self.scene, self.scene))
        if self.scene not in {'auto', 'single', 'map', 'list'}:
            raise ValueError('scene must be auto, single, map, or list')
        if self.log_level not in {'DEBUG', 'INFO', 'WARNING', 'ERROR'}:
            raise ValueError('log_level must be DEBUG, INFO, WARNING, or ERROR')
        if not -90 <= self.latitude <= 90 or not -180 <= self.longitude <= 180:
            raise ValueError('latitude/longitude are outside geographic bounds')
        if not 1 <= self.web_port <= 65535:
            raise ValueError('web_port must be within 1..65535')
        if not 1 <= self.screen_port <= 65535:
            raise ValueError('screen_port must be within 1..65535')
        if self.screen_location_source not in ('manual', 'gps'):
            raise ValueError('screen_location_source must be manual or gps')
        if not 1 <= self.screen_page_seconds <= 300:
            raise ValueError('screen_page_seconds must be within 1..300')
        if not 0 <= self.screen_map_brightness <= 100:
            raise ValueError('screen_map_brightness must be within 0..100')
        if self.screen_map_cache_seconds < 0:
            raise ValueError('screen_map_cache_seconds must be nonnegative; zero follows provider expiry')
        if self.screen_map_cache_max_tiles < 1:
            raise ValueError('screen_map_cache_max_tiles must be positive')
        if not self.screen_map_cache_file.strip() or not self.screen_map_attribution.strip():
            raise ValueError('screen_map_cache_file and screen_map_attribution must not be empty')
        try:
            parts = urlsplit(self.screen_map_tile_url)
            template = list(Formatter().parse(self.screen_map_tile_url))
            keys = {key for _, key, _, _ in template if key is not None}
            if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
                    or keys != {'z', 'x', 'y'} or any(spec or conversion for _, _, spec, conversion in template)):
                raise ValueError
        except ValueError:
            raise ValueError('screen_map_tile_url must be an HTTPS XYZ template with {z}, {x}, {y}') from None
        if self.web_token and not re.fullmatch(r'[!-~]+', self.web_token):
            raise ValueError('web_token must contain only printable ASCII characters without spaces')
        if not self.web_host.strip():
            raise ValueError('web_host must not be empty')
        if self.web_enabled and self.web_host not in {'127.0.0.1', 'localhost'} and not self.web_token:
            raise ValueError('web_token is required when exposing the web panel beyond localhost')
        if not 1 <= self.port <= 65535:
            raise ValueError('port must be within 1..65535')
        positive = ('closest_count', 'single_dwell_seconds', 'stale_seconds', 'position_stale_seconds',
                    'flight_cache_seconds', 'metadata_retry_seconds',
                    'list_page_count', 'map_radius_miles', 'replay_speed', 'replay_interval',
                    'trail_duration_seconds')
        for name in positive:
            if getattr(self, name) <= 0:
                raise ValueError(f'{name} must be positive')
        for name in ('single_duration_seconds', 'map_duration_seconds', 'list_duration_seconds', 'api_hourly_limit', 'api_daily_limit', 'trail_points'):
            if getattr(self, name) < 0:
                raise ValueError(f'{name} must be nonnegative')
        if self.trail_points > 64:
            raise ValueError('trail_points must be within 0..64')
        if self.max_distance_nm is not None and self.max_distance_nm <= 0:
            raise ValueError('max_distance_nm must be positive')
        if self.min_altitude_ft is not None and self.max_altitude_ft is not None and self.min_altitude_ft > self.max_altitude_ft:
            raise ValueError('min_altitude_ft must not exceed max_altitude_ft')
        if not 0 <= self.map_background_brightness <= 1000:
            raise ValueError('map_background_brightness must be within 0..1000')
        for name in ('brightness', 'night_brightness'):
            if not 0 <= getattr(self, name) <= 100:
                raise ValueError(f'{name} must be within 0..100')
        for name in ('night_start', 'night_end', 'schedule_start', 'schedule_end'):
            if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', getattr(self, name)):
                raise ValueError(f'{name} must use 24-hour HH:MM')
        if not self.host.strip() or not self.cache_database_file.strip():
            raise ValueError('host and cache_database_file must not be empty')


CONFIG_KEYS = frozenset(field.name for field in fields(AppConfig))


LEGACY_CONFIG_KEYS = {
    'overview_interval_seconds': 'single_duration_seconds',
    'overview_duration_seconds': 'map_duration_seconds',
    'overview_radius_miles': 'map_radius_miles',
    'overview_zoom_levels': 'map_zoom_levels',
    'dwell_seconds': 'single_dwell_seconds',
}


def normalize_config_keys(values: dict) -> dict:
    values = dict(values)
    if 'list_page_seconds' in values:
        seconds = values.pop('list_page_seconds')
        duration = values.get('list_duration_seconds', 20)
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('legacy list_page_seconds must be finite and positive')
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
            raise ValueError('list_duration_seconds must be finite and nonnegative')
        values.setdefault('list_page_count', max(1, math.ceil(duration / seconds)))
    for old, new in LEGACY_CONFIG_KEYS.items():
        if old in values:
            if new in values:
                raise ValueError(f'Use only {new}, not both {old} and {new}')
            values[new] = values.pop(old)
    return values


def validate_values(values: dict) -> dict:
    values = normalize_config_keys(values)
    unknown = set(values) - CONFIG_KEYS
    if unknown:
        raise ValueError('Unknown configuration keys: ' + ', '.join(sorted(unknown)))
    normalized = asdict(AppConfig(**values))
    return {key: normalized[key] for key in values}


def config_yaml():
    """Use YAML 1.2 round-trip parsing to retain user comments on saves."""
    parser = YAML(typ='rt')
    parser.preserve_quotes = True
    parser.allow_duplicate_keys = False
    return parser


def plain_values(value):
    """Remove round-trip scalar/container wrappers before strict validation."""
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError('configuration keys must be strings')
        return {str(key): plain_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain_values(item) for item in value]
    if isinstance(value, str):
        return str(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    raise ValueError('unsupported YAML value; use plain configuration values')


def load_config(path: str, *, required: bool = False) -> dict:
    config_path = Path(path)
    if not config_path.exists() and not required:
        return {}
    try:
        contents = config_yaml().load(config_path.read_text(encoding='utf-8'))
        if not isinstance(contents, dict):
            raise ValueError('must contain a YAML mapping')
        return validate_values(plain_values(contents))
    except (OSError, ValueError, YAMLError, argparse.ArgumentTypeError) as error:
        # YAML parser diagnostics can include source lines containing API keys.
        message = 'invalid YAML syntax or duplicate keys' if isinstance(error, YAMLError) else str(error)
        raise SystemExit(f'Unable to read configuration {config_path}: {message}') from error


def serialize_config(config, *, edited_keys=()) -> str:
    """Keep comments and ordering, and never infer a provider key from runtime state."""
    path = Path(config.config)
    parser = config_yaml()
    try:
        existing = parser.load(path.read_text(encoding='utf-8')) if path.exists() else {}
        if not isinstance(existing, dict):
            raise ValueError('configuration must contain a YAML mapping')
        # Validate the existing file before replacing it; malformed external edits
        # must not be silently overwritten by a browser save.
        validate_values(plain_values(existing))
    except YAMLError as error:
        raise ValueError('invalid YAML syntax or duplicate keys') from error
    for key in list(existing):
        if key not in CONFIG_KEYS:
            del existing[key]  # Remove normalized legacy setting names.
    values = asdict(config)
    # An effective key may be from the environment or command line. Leave the
    # file's original key (including an empty or absent field) alone unless edited.
    for key in PROVIDER_ENV:
        if key not in edited_keys:
            del values[key]
    # The launch path belongs to --config. Older saves embedded it in YAML.
    del values['config']
    existing.pop('config', None)
    # Keep new and starter files small without dropping explicit defaults.
    defaults = asdict(AppConfig())
    values = {k: v for k, v in values.items()
              if k in existing or k in edited_keys or v != defaults[k]}
    # Convert tuples to ordinary YAML sequences, without Python-specific tags.
    values = json.loads(json.dumps(values))
    for key, value in values.items():
        if key not in existing or plain_values(existing[key]) != value:
            existing[key] = value
    output = StringIO()
    parser.dump(existing, output)
    return output.getvalue()


def build_parser(config: dict | None = None, config_path: str = 'feederboard.yaml',
                 *, frontend='led', full_help=False) -> argparse.ArgumentParser:
    """Accept the shared CLI, showing just the relevant common flags by default."""
    prog, description = COMMANDS[frontend]
    if full_help:
        description += ' Shared options are listed for all displays. CLI values override YAML.'
    parser = argparse.ArgumentParser(prog=prog, description=description, usage='%(prog)s [options]')

    class FullHelp(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            build_parser(frontend=frontend, full_help=True).print_help()
            parser.exit()

    parser.add_argument('--help-all', action=FullHelp, nargs=0, default=argparse.SUPPRESS,
                        help='Show all configuration flags and exit.')
    defaults = asdict(AppConfig())
    defaults.update({name: os.getenv(env, '') for name, env in PROVIDER_ENV.items()})
    defaults['config'] = config_path
    parser.set_defaults(map_background_brightness=defaults['map_background_brightness'])
    for title, options in GROUPS.items():
        group = parser.add_argument_group(title)
        for name, description in options.items():
            if name == 'scene' and frontend == 'screen':
                description = 'auto (default), map or list.'
            if not full_help and name not in QUICK[frontend]:
                description = argparse.SUPPRESS
            kwargs = {'default': defaults[name], 'help': description}
            if type(defaults[name]) is bool:
                kwargs['action'] = argparse.BooleanOptionalAction
            elif name == 'peer_addresses':
                kwargs['type'] = lambda value: tuple(value.split(','))
            elif name == 'friends_flights':
                kwargs['type'] = parse_friends_flights
            elif name == 'priority_flights':
                kwargs['type'] = parse_priority_flights
            elif name == 'map_zoom_levels':
                kwargs['type'] = parse_map_zoom_levels
            elif name in INTEGER_KEYS:
                kwargs['type'] = int
            elif name.endswith(('_seconds', '_usd')) or name in {'latitude', 'longitude', 'map_radius_miles', 'brightness', 'night_brightness', 'max_distance_nm', 'replay_interval', 'replay_speed'}:
                kwargs['type'] = float
            else:
                kwargs['type'] = str
            if 'type' in kwargs:
                kwargs['metavar'] = metavar(name)
            group.add_argument('--' + name.replace('_', '-'), **kwargs)
    if config:
        try:
            validated = validate_values(config)
        except (ValueError, argparse.ArgumentTypeError) as error:
            parser.error(str(error))
        parser.set_defaults(**{key: value for key, value in validated.items()
                               if key != 'config' and (key not in PROVIDER_ENV or value)})
    return parser


def parse_config_args(argv=None, *, frontend='led') -> AppConfig:
    """Resolve the shared CLI without requiring a working configuration for help."""
    argv = sys.argv[1:] if argv is None else argv
    if any(arg in ('-h', '--help', '--help-all') for arg in argv):
        build_parser(frontend=frontend).parse_args(argv)
    preliminary = argparse.ArgumentParser(prog=COMMANDS[frontend][0], add_help=False)
    preliminary.add_argument('--config')
    known, _ = preliminary.parse_known_args(argv)
    path = known.config if known.config is not None else AppConfig.config
    parser = build_parser(load_config(path, required=known.config is not None), path, frontend=frontend)
    try:
        config = AppConfig(**vars(parser.parse_args(argv)))
    except (ValueError, argparse.ArgumentTypeError) as error:
        parser.error(str(error))
    if frontend == 'screen' and config.diagnose:
        parser.error('--diagnose reads LED status. Use the screen HTTP status or kiosk logs.')
    return config
