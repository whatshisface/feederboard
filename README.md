# feederboard

Display nearby ADS-B aircraft on a 128×64 RGB LED matrix or in a terminal.
Feederboard reads a BaseStation/SBS-1 feed and rotates through flight details,
a map, and a nearby-flight list. Python 3.11 or newer is required.

## Install and run

From a checkout of this repository:

```sh
git submodule update --init --recursive
python3 -m venv .venv
.venv/bin/python -m pip install -e .
cp feederboard.example.yaml feederboard.yaml
```

Edit `feederboard.yaml` with your receiver address and display location:

```yaml
host: 10.0.1.230
port: 30003
latitude: 38.85644
longitude: -77.18697
display: terminal
```

Then run:

```sh
.venv/bin/python -m feederboard --config feederboard.yaml
```

Terminal mode needs a true-color terminal about 256 columns wide and 64 rows
high. Stop with Ctrl+C. To try it without a receiver or API access:

```sh
.venv/bin/python -m feederboard --replay examples/demo.sbs --replay-loop
```

## Raspberry Pi LED panels

The supported layout is two daisy-chained 64×64 panels, making one 128×64 display.
Install the native driver prerequisites and panel dependencies:

```sh
sudo apt-get install git build-essential cmake python3-dev python3-venv
.venv/bin/python -m pip install -r requirements-panel.txt
.venv/bin/python -m feederboard --display panel
```

Set `display: panel` in YAML to make this persistent. The default LED settings
use `regular` GPIO mapping, `RGB` channel order, and PIO on Raspberry Pi 5.
For different wiring or timing, adjust the `led_*` settings in the
[example configuration](feederboard.example.yaml); see the
[hardware reference](docs/DEVELOPMENT.md#raspberry-pi-panel-mode) for details.

Stop any running panel service before starting another panel process. Check
channel order and panel uniformity with:

```sh
.venv/bin/python -m feederboard.panel_color_test --config feederboard.yaml
```

## Configure

[`feederboard.example.yaml`](feederboard.example.yaml) briefly explains every
setting and its default. Your local `feederboard.yaml` is Git-ignored. YAML supports
`# comments`; quote times such as `"22:00"`. Edits take effect after restarting;
browser configuration saves apply immediately and retain comments.
Use `--config PATH` for a different file. CLI options override YAML values; run
`--help` to list them. YAML setting names use underscores and CLI names use hyphens.
`map_background_brightness` is configured through YAML or the browser, without a
CLI flag.

| Settings | What to change |
| --- | --- |
| `host`, `port`, `latitude`, `longitude` | SBS receiver and the location used for distance, bearing, and map center. |
| `scene` | `auto` rotates **single → map → list**; `single`, `map`, or `list` selects one view. |
| `single_duration_seconds`, `map_duration_seconds`, `list_duration_seconds` | Phase durations; defaults are 60, 20, and 20 seconds. Set a duration to `0` to skip that phase. |
| `single_dwell_seconds`, `closest_count` | Time per flight (default 10 seconds) and number of nearest flights to rotate through (default 5). |
| `list_page_count` | Maximum five-flight pages; default 4, sharing the list phase's duration. |
| `map_radius_miles`, `map_zoom_levels` | Horizontal map radius in statute miles (default 200); zoom multipliers default to `[1, 2, 3]`. |
| `brightness`, `night_enabled`, `night_brightness`, `night_start`, `night_end` | Output brightness, 0–100%, and optional local-time night dimming. |
| `map_background_brightness` | Outline brightness: `100` preserves the default, `0` hides outlines, `1000` is ten times brighter. |
| `airborne_only`, `min_altitude_ft`, `max_altitude_ft`, `max_distance_nm` | Optional filters; distances outside map configuration use nautical miles. |
| `priority_flights`, `pin` | Prioritize callsigns such as `["AAL123", "DL789"]`, or hold one flight in single view. Cached commercial numbers and codeshares also match. |
| `screen_enabled`, `gathering_enabled` | Independently enable display and data collection. |
| `schedule_enabled`, `schedule_start`, `schedule_end` | Daily operating hours in the Pi's local timezone; overnight ranges work. |
| `cache_database_file`, `flight_cache_seconds` | Cache path and flight-metadata lifetime; default lifetime is 30 days. |

Aircraft need a fresh position to appear. By default, positions expire after
60 seconds (`position_stale_seconds`) and aircraft after 120 (`stale_seconds`).

### Optional airline and route lookups

The app works without API keys. To add flight metadata, set `flightradar_api_key`
and/or `flightaware_api_key`. Environment variables `FR24_API_TOKEN` and
`FLIGHTAWARE_API_KEY` are also supported. FlightAware is the fallback provider.
Set either provider's `*_enabled` flag to `false` to disable it while keeping its
key and cached data.

Lookups can incur provider charges. Single-flight mode requests metadata as
needed; list and map modes use the cache unless `list_api_lookups` or
`map_api_lookups` is enabled.

- `api_hourly_limit` and `api_daily_limit` limit returned results across providers;
  `0` means unlimited. `api_daily_limit` also sets the rolling 24-hour FR24 credit
  ceiling; `0` disables that ceiling.
- FlightAware defaults to `flightaware_daily_limit_usd: 1.0` and
  `flightaware_monthly_limit_usd: 9.5`. Zero blocks paid calls. Verification runs
  every `flightaware_usage_check_seconds` (default 600).
- Spending guards depend on delayed provider reports and the configured request
  allowance; they are not provider-enforced billing caps. See the
  [detailed budget behavior](docs/DEVELOPMENT.md#health-diagnostics-and-result-budgets).

### Browser controls

Set `web_enabled: true` and open `http://127.0.0.1:8080` on the Pi.
For access from another device, set `web_host` to `"0.0.0.0"`, choose a private
`web_token`, and open `http://PI_ADDRESS:8080`. Use a trusted network or SSH tunnel.

The panel shows flights, feed health, and API usage, and lets you save settings
or switch display/data gathering on and off. Temporary switches override the
schedule until **Follow schedule** is selected or the app restarts. Saving settings
briefly restarts tracking workers. Changes to web host, port, or token require
reconnecting; disabling the panel requires YAML editing and a restart to re-enable.

### Flighty priority companion

The optional Mac companion can sync your and friends' flights departing in the
next seven days to the board's priority list. It reads `MainFlightyDatabase.db`
from Flighty's Documents folder using a built-in passenger/friend query. macOS
must allow source access; syncing also needs the board's `web_token`. See
[source details and permissions](docs/DEVELOPMENT.md#flighty-priority-companion).

```sh
cp flighty.example.yaml flighty.yaml
python3 -m feederboard.flighty inspect
python3 -m feederboard.flighty preview
python3 -m feederboard.flighty sync
```

Set the board token in `flighty.yaml` before syncing. The board address defaults
to `http://10.0.1.180:8888`. `inspect` and
`preview` do not contact the board. Use `watch` instead of `sync` to refresh every
five minutes. Existing manual priorities are preserved.

Manually added non-personal flights are included as friends. Set
`include_manually_tracked_flights: false` in `flighty.yaml` to include only your
passenger flights and flights shared by connected friends.

To preview a copied Documents folder without changing your live configuration:

```sh
python3 -m feederboard.flighty preview --source-root /path/to/flighty-copy
```

#### Run Flighty sync in the background on macOS

From the repository root, install the user login agent with the Python environment
that can already run `preview` successfully:

```sh
.venv/bin/python -m feederboard.flighty.macos install
.venv/bin/python -m feederboard.flighty.macos status
```

It syncs at login and every five minutes while your Mac is awake and you are
logged in. The installer starts the first sync immediately; no `sudo` is needed.
`healthy: true` means a recent sync succeeded. Check again after the first attempt
finishes. An idle launchd job between runs is normal.

```sh
# Read recent success/error logs
tail -n 20 ~/Library/Logs/FeederboardFlighty/{sync,error}.log
# Request a sync now
.venv/bin/python -m feederboard.flighty.macos run-now
# Stop and remove the login agent
.venv/bin/python -m feederboard.flighty.macos uninstall
```

Background Python may need its own macOS permission to read Flighty's container,
even when Terminal can read it. See [background operation and troubleshooting](docs/DEVELOPMENT.md#macos-background-operation)
if status reports an error.

## Start on boot

The supplied [systemd unit](systemd/feederboard.service) currently uses user/group
`boarduser` and checkout `/path/to/feederboard`. Edit its `User`, `Group`,
`WorkingDirectory`, and `ExecStart` for your installation. Set `display` to
`panel` in YAML, then install from the repository root:

```sh
sudo sh systemd/install-feederboard-service.sh
systemctl status feederboard
journalctl -u feederboard -f
```

After editing YAML, run `sudo systemctl restart feederboard`.
To stop and disable automatic startup: `sudo systemctl disable --now feederboard`.

## Troubleshooting

```sh
.venv/bin/python -m feederboard --diagnose
.venv/bin/python -m feederboard --log-level DEBUG
```

`--diagnose` reads local status/cache information without starting hardware or
network requests. Runtime status is saved to `feederboard-status.json`.
On the display, a red corner pixel means disconnected feed, amber means a quiet
feed, and magenta means an enrichment error or exhausted result budget. For a
blank screen, check `display`, brightness, operating hours, and browser overrides.

Developer architecture, tests, rendering rules, cache migrations, and historical
repair procedures are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
