# feederboard

Display nearby ADS-B aircraft on a full-screen flight board, a 128×64 RGB LED matrix,
or in a terminal.
Feederboard reads a BaseStation/SBS-1 feed. The LED and terminal views rotate
through flight details, a map, and a nearby-flight list. Python 3.11 or newer
is required.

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

## Full-screen flight board (Raspberry Pi)

The browser board uses the same `feederboard.yaml` receiver, location, filters,
priority flights, and SQLite cache as the LED app. Run the local server:

```sh
.venv/bin/python -m feederboard.screen --config feederboard.yaml
```

Open `http://127.0.0.1:8081/` on the Pi. The dark departure-style board adapts to
screen size, with priority flights first and remaining flights nearest first.
It shows cities and airport names, flight numbers, altitude (ft), ground speed
(knots), and distance (NM). Pages advance every 12 seconds
(`screen_page_seconds`), restarting at page one each time the list returns.
Drag left or right to slide between pages; the list follows your finger and
short swipes settle back. After a completed swipe,
automatic paging resumes after a full page interval. Flight numbers use the
same airline colors as the map. Routes render cached metadata immediately and
update in the background when
`list_api_lookups` or `map_api_lookups` is enabled for the active view. Both use
the configured provider enable flags, result quotas, and spending limits. Unknown
endpoints stay labeled as unknown. Flight labels use the same custom airline
abbreviations as the LED list, such as `SW123` and `JB456`. `screen_port` changes
the local server port.

With `scene: auto`, the screen alternates a full-screen map and the flight list,
using `map_duration_seconds` and `list_duration_seconds`. Each map visit advances
through `map_zoom_levels`, with radius `map_radius_miles / zoom` (statute miles).
Use `scene: map` or `scene: list` to hold a view; a zero duration disables it.
The north-up map uses dim terrain/road tiles, airline-colored aircraft icons,
dim trails, a location dot, and major U.S. airport runways. Cached helicopter
types get a helicopter icon; unknown types use a plane.
Spread two fingers on the map to zoom in, or pinch them together to zoom out.
Drag empty map space with one finger to pan. Manual pan and zoom last for the
current map visit; the next visit restores the configured center and zoom cycle.
Dragging and pinching keep the selected-flight panel open.
Swipe horizontally with two fingers to change modes: left for the next view,
right for the previous view. Keep the fingers the same distance apart to swipe;
spread or pinch them to zoom the map. Views with zero duration are skipped.

Touching the display pauses automatic mode rotation and list paging for
60 seconds after your last touch. Manual swipes, map gestures, and live flight
updates continue. Configuration touches do not start or extend this pause.

Tap an aircraft icon or flight row to open its live details in a compact panel
at the bottom of the screen. The panel fits its content with a small margin. The panel follows that aircraft across map/list changes
and list pages. The map keeps its scale and moves its current center into
the remaining space; the list shows fewer rows. Tap another flight to switch,
or tap empty space, the panel background, or × to close. The panel also closes
when the aircraft's position expires. Keyboard users can select a focused row
with Enter/Space and close with Escape.

Tap the top center of the screen to reveal the menu icon, then tap it again
to open configuration. Adjust display, map, timing, location, and flight filters
using the built-in touch keyboard. The overlay stays open while views rotate
behind it. **Save and apply** writes the YAML settings and applies them immediately;
× closes without saving remaining edits. **Reload** restores the saved settings.

Selecting a flight also requests a background FR24 refresh when its route cache
is missing, expired, or incomplete. Complete, unexpired routes are reused.
This explicit refresh bypasses local hourly/daily result limits and the FR24
credit ceiling, while still respecting `flightradar_enabled` and counting usage.
It does not use FlightAware. Automatic lookups retain their configured limits.

Map tiles download as needed and are cached in `screen_map_cache_file`, separate
from the flight cache. Tiles stay fresh for 365 days (`screen_map_cache_seconds`),
with room for 16,384 tiles (`screen_map_cache_max_tiles`); older unused tiles are
evicted when full. Previously viewed tiles remain available during an
outage; areas not yet cached need internet. Tune `screen_map_brightness` to dim
the basemap. `map_details` controls trails and position-age fading. The map has
no flight labels or status text; its provider credit remains in the corner.
See the [example configuration](feederboard.example.yaml) for tile-source and
attribution settings.

For startup at boot, stop any manually launched server or old kiosk launcher
(Ctrl+C in its terminal), then install the Python backend as a system service:

```sh
sudo systemd/install-feederboard-screen-service.sh
```

The backend starts immediately and runs without desktop login. After editing
YAML, apply changes with `sudo systemctl restart feederboard-screen`. Check logs
with `journalctl -u feederboard-screen -f`.

For fullscreen Chromium under Wayland/labwc, run from a desktop terminal:

```sh
scripts/screen-kiosk.sh
```

To launch the browser automatically at desktop login, run without `sudo`:

```sh
scripts/screen-install-autostart.sh
```

Enable desktop autologin in Raspberry Pi configuration for unattended startup
at boot. Chromium must be installed (`sudo apt install chromium`). The installer
preserves your labwc configuration. The browser launcher connects to the
systemd backend and restarts Chromium if it exits. Disable browser startup by
removing `~/.config/autostart/feederboard-screen.desktop`; disable backend startup
with `sudo systemctl disable --now feederboard-screen`. See the
[screen reference](docs/DEVELOPMENT.md#full-screen-flight-board) for logs,
launcher overrides, and operational details.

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

The installer creates `~/Applications/Feederboard Flighty.app`. In **System
Settings → Privacy & Security**, allow this app in **Full Disk Access** and
**Local Network**. Use ⌘⇧G in the app picker to enter `~/Applications`; select
**Feederboard Flighty.app**. Then request a fresh run with `macos run-now`.
Terminal/Python permissions alone do not establish this background app's access.
Existing installations can run `.venv/bin/python -m feederboard.flighty.macos repair`
to update their launcher. First-time app builds need the Xcode Command Line Tools
(`xcode-select --install` if missing). See [background troubleshooting](docs/DEVELOPMENT.md#macos-background-operation).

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

## Share caches between boards

Enable sharing on each trusted board and give them the same dedicated secret:

```yaml
peer_enabled: true
peer_token: "REPLACE_WITH_THE_SAME_RANDOM_SECRET_ON_EACH_BOARD"
```

Generate a secret with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
Restart the boards after editing YAML. Discovery is automatic on the same LAN;
allow TCP 8787 and mDNS (UDP 5353). If multicast is blocked, set
`peer_addresses: ["192.168.1.42:8787"]`. Use different `peer_port` values if
running multiple front ends on one host.

Boards query each other's cached flight routes, verified aircraft details, and
airport codes/names before paid lookups. With sharing enabled, the cache server
remains available when gathering is off or outside operating hours, while the
app is running. Sharing is off by default. Messages are
authenticated but not encrypted: only enable this on a trusted LAN. Every board
holding the secret is trusted to supply metadata; keep that secret private.
For a one-time pull of all cached flights, aircraft, and airports:

```sh
.venv/bin/python -m feederboard.sync --config feederboard.yaml
```

It can run alongside the flightboard. To target one board, add
`--peer 192.168.1.42:8787`; for large caches, increase `--timeout 600` (seconds per
peer; the default is 300). Update and restart supplying boards first so they support bulk sync.
The command reports imported counts and makes no external API calls.
[Protocol and trust details](docs/DEVELOPMENT.md#lan-peer-cache-sharing).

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
