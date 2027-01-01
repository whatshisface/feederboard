"""Help for the shared configuration flags. Never interpolate runtime defaults."""

COMMANDS = {
    'led': ('feederboard', 'Show nearby aircraft in a terminal or on a 128×64 LED panel.'),
    'screen': ('feederboard-screen', 'Serve the flight board on http://127.0.0.1:8081/ by default.'),
    'panel-test': ('feederboard-panel-test', 'Test physical panels at full brightness. Stop the board first.'),
}

COMMON = {'config', 'host', 'port', 'latitude', 'longitude', 'scene', 'replay', 'replay_loop'}
QUICK = {
    'led': COMMON | {'display', 'brightness', 'web_enabled', 'once', 'diagnose'},
    'screen': COMMON | {'screen_port', 'screen_page_seconds', 'screen_location_source'},
    'panel-test': {'config', 'led_hardware_mapping', 'led_rgb_sequence', 'led_gpio_slowdown',
                   'led_pwm_bits', 'led_pwm_dither_bits', 'led_rp1_pio', 'led_show_refresh_rate'},
}

# All three launchers share one configuration schema.
# The full reference identifies settings specific to a particular frontend.
GROUPS = {
    'Configuration and receiver': {
        'config': 'Read YAML from PATH (default feederboard.yaml).',
        'host': 'SBS receiver address (default 127.0.0.1).',
        'port': 'SBS TCP port (default 30003).',
        'latitude': 'Observer latitude in decimal degrees, north positive.',
        'longitude': 'Observer longitude in decimal degrees, east positive.',
        'stale_seconds': 'Remove aircraft after this long without updates.',
        'position_stale_seconds': 'Hide positions older than this.',
    },
    'Display': {
        'display': 'terminal (default) or panel.',
        'scene': 'auto (default), single, map or list.',
        'brightness': 'Terminal or panel intensity, 0–100.',
        'web_enabled': 'Enable LED controls on port 8080 by default.',
        'screen_port': 'Local browser board port (default 8081).',
        'screen_page_seconds': 'Seconds per browser list page (default 12).',
        'screen_location_source': 'manual (default) or gps with manual fallback.',
    },
    'Replay and diagnostics': {
        'replay': 'Read SBS or JSONL instead of a live receiver.',
        'replay_loop': 'Repeat the recording.',
        'replay_speed': 'Playback multiplier, e.g. 2 for double speed.',
        'replay_interval': 'Seconds per raw SBS message (default 0.2).',
        'once': 'Exit after the first frame or board snapshot.',
        'diagnose': 'Print local LED health and API usage, then exit.',
        'status_file': 'LED status JSON path. An empty path disables it.',
        'log_level': 'DEBUG, INFO, WARNING (default) or ERROR.',
    },
    'Flight selection': {
        'airborne_only': 'Require a confirmed airborne state.',
        'min_altitude_ft': 'Minimum altitude in feet.',
        'max_altitude_ft': 'Maximum altitude in feet.',
        'max_distance_nm': 'Maximum distance in nautical miles.',
        'priority_flights': 'Comma-separated flight numbers, e.g. AA123,DL789.',
        'friends_flights': 'JSON object mapping flight IDs to Unix expiry times.',
        'friends_logo': 'RGBA PNG filename beside the YAML file.',
        'pin': 'Hold a callsign, flight number or hex ID in single view.',
        'closest_count': 'Nearby flights in rotation and map lookup limit.',
    },
    'Scenes and maps': {
        'single_dwell_seconds': 'Time per aircraft in single view.',
        'single_duration_seconds': 'Total single-flight phase. Zero skips it.',
        'map_duration_seconds': 'Time on the map. Zero skips it.',
        'list_duration_seconds': 'Time on the list. Zero skips it.',
        'list_page_count': 'Maximum number of five-row LED pages.',
        'map_radius_miles': 'Horizontal radius in statute miles before zoom.',
        'map_zoom_levels': 'Comma-separated zoom factors, e.g. 1,2,3.',
        'map_details': 'Show trails and fade older positions.',
        'trail_points': 'Trail samples per aircraft, 0–64.',
        'trail_duration_seconds': 'Trail history to retain.',
        'airport_overrides': 'JSON airport labels, e.g. {"KDCA":"DCA"}.',
        'airline_color_overrides': 'JSON ICAO colors, e.g. {"DAL":[230,55,80]}.',
    },
    'Hours and dimming': {
        'screen_enabled': 'Show the display during operating hours.',
        'gathering_enabled': 'Receive aircraft and allow configured lookups.',
        'schedule_enabled': 'Restrict display and gathering to daily hours.',
        'schedule_start': 'Local start of operating hours.',
        'schedule_end': 'Local end of operating hours.',
        'night_enabled': 'Dim the LED or terminal display at night.',
        'night_brightness': 'Night intensity, 0–100.',
        'night_start': 'Local start of dimming.',
        'night_end': 'Local end of dimming.',
    },
    'LED hardware': {
        'led_hardware_mapping': 'regular, adafruit-hat, adafruit-hat-pwm or classic.',
        'led_rgb_sequence': 'Physical channel order, e.g. RGB or BGR.',
        'led_gpio_slowdown': 'GPIO slowdown, 0–60.',
        'led_pwm_bits': 'Color depth, 1–11 bits.',
        'led_pwm_dither_bits': 'Temporal dithering, 0–2 bits.',
        'led_rp1_pio': 'Use PIO on a Pi 5. Disable for RIO.',
        'led_show_refresh_rate': 'Print the panel refresh rate.',
    },
    'LED browser controls': {
        'web_host': 'Bind address. Remote access requires a token.',
        'web_port': 'Control panel port (default 8080).',
        'web_token': 'Private control panel token.',
    },
    'Full-screen browser board': {
        'screen_receiver_location_file': 'Optional Ultrafeeder location.json path.',
        'screen_map_brightness': 'Basemap intensity, 0–100.',
        'screen_map_cache_file': 'Separate SQLite map tile cache.',
        'screen_map_cache_seconds': 'Tile freshness. Zero follows provider expiry.',
        'screen_map_cache_max_tiles': 'Maximum stored tiles.',
        'screen_map_tile_url': 'HTTPS template with {z}, {x} and {y}.',
        'screen_map_attribution': 'Visible credit for the map provider.',
    },
    'Optional providers and cache': {
        'airframes_enabled': 'Use Airframes when a key is available.',
        'flightradar_enabled': 'Allow FR24 when a key is available.',
        'flightaware_enabled': 'Allow FlightAware when a key is available.',
        'operator_name_lookups': 'Learn operator names via Airframes, FR24, then FlightAware (five paid requests per UTC day).',
        'airframes_api_key': 'Airframes key. Prefer AIRFRAMES_API_KEY.',
        'flightradar_api_key': 'FR24 token. Prefer FR24_API_TOKEN.',
        'flightaware_api_key': 'AeroAPI key. Prefer FLIGHTAWARE_API_KEY.',
        'list_api_lookups': 'Allow automatic paid list lookups.',
        'map_api_lookups': 'Allow automatic paid map lookups.',
        'api_hourly_limit': 'Paid results per UTC hour. Zero is unlimited.',
        'api_daily_limit': 'UTC-day results and rolling 24h FR24 credits. Zero is unlimited.',
        'flightaware_daily_limit_usd': 'FlightAware UTC-day budget. Zero blocks calls.',
        'flightaware_monthly_limit_usd': 'FlightAware UTC-month budget. Zero blocks calls.',
        'flightaware_request_cost_usd': 'Estimated cost per FlightAware request.',
        'flightaware_usage_check_seconds': 'FlightAware spend check interval, 60–3600.',
        'cache_database_file': 'SQLite flight cache path.',
        'flight_cache_seconds': 'Maximum lifetime for new cached flights.',
        'metadata_retry_seconds': 'Initial retry delay for failed lookups.',
    },
    'LAN cache sharing': {
        'board_name': 'Board name advertised on the LAN.',
        'peer_enabled': 'Enable cache sharing with trusted boards.',
        'peer_token': 'Dedicated shared secret, 32–256 characters.',
        'peer_host': 'IPv4 bind address for the peer server.',
        'peer_port': 'Peer TCP port (default 8787).',
        'peer_discovery': 'Discover and advertise peers via mDNS.',
        'peer_addresses': 'Comma-separated IPv4:port pairs.',
    },
}


def metavar(name):
    if name == 'display':
        return 'MODE'
    if name == 'scene':
        return 'VIEW'
    if name.endswith('brightness'):
        return 'PCT'
    if name == 'priority_flights':
        return 'ID,ID'
    if name in {'latitude', 'longitude'}:
        return 'DEG'
    if name in {'config', 'replay'} or name.endswith('_file'):
        return 'PATH'
    if name.endswith(('_start', '_end')):
        return 'HH:MM'
    if name.endswith('_seconds'):
        return 'SEC'
    if name.endswith(('_overrides', '_flights')):
        return 'JSON'
    unit = name.split('_')[-1]
    return unit.upper() if unit in {'host', 'port', 'usd', 'ft', 'nm', 'key', 'token', 'source', 'level', 'miles'} else 'VALUE'
