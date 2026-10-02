# feederboard

`feederboard` listens to a BaseStation/SBS-1 receiver, ranks aircraft by their
great-circle distance from a configured location, and simulates the rotating
128×64 RGB LED display in a terminal or on two daisy-chained 64×64 LED panels.
Requires Python 3.11 or newer. Terminal mode uses only Python's standard library.
The simulator maintains a native 128×64 RGB canvas and renders each LED as two
ANSI true-color terminal cells (256 columns by 64 rows), compensating for the
roughly 2:1 height-to-width ratio of typical monospace terminal cells so pixels
appear square.

## Run

```sh
python3 -m feederboard
```

## Start on boot (Raspberry Pi)

This checkout includes a systemd unit at
[`systemd/feederboard.service`](systemd/feederboard.service). It runs Feederboard
as the current Pi user, `adamp`, from this repository and restarts it after an
unexpected exit. It waits for the network-online target so the receiver and
optional API checks have networking available.

Before enabling it, configure `feederboard.json` for the installed panel. In
particular, use `"display": "panel"` for the LED hardware. Install panel
dependencies into the existing virtual environment if they are not already
present:

```sh
cd /home/adamp/src/myfeederboard
.venv/bin/pip install -r requirements-panel.txt
```

Install and start the service:

```sh
cd /home/adamp/src/myfeederboard
chmod +x systemd/install-feederboard-service.sh
sudo systemd/install-feederboard-service.sh
```

The installer copies the unit to `/etc/systemd/system/`, reloads systemd,
enables the service for boot, and starts it immediately. Check its state and
live logs with:

```sh
systemctl status feederboard
journalctl -u feederboard -f
```

After changing `feederboard.json`, apply the change with:

```sh
sudo systemctl restart feederboard
```

To stop it from starting on boot, run `sudo systemctl disable --now feederboard`.
The process also writes its normal status to `feederboard-status.json`; if the
web panel is enabled, it remains available at its configured host and port.

The installed location defaults to `38.85644, -77.18697`. Override it for a
different display or test site:

```sh
python3 -m feederboard --latitude 40.7128 --longitude -74.0060
```

## Configuration file

Copy [`feederboard.example.json`](feederboard.example.json) to
`feederboard.json` for installed defaults, including empty API-key fields.
Edit it for persistent changes; use `--config
path/to/file.json` to select a different file. Command-line options take
precedence over file values.

The receiver defaults to `10.0.1.230:30003`. Override it, or tune the display
rotation, when needed:

```sh
python3 -m feederboard --latitude 40.7128 --longitude -74.0060 \
  --host 10.0.1.230 --port 30003 --closest-count 5 --single-dwell-seconds 10
```

Use `--once` to render one frame, which is useful for smoke tests. Aircraft
without a current latitude and longitude are retained but cannot be ranked or
shown. Records not updated for 120 seconds expire by default; change that with
`--stale-seconds`. Positions expire independently after 60 seconds
(`--position-stale-seconds`), even if identification or altitude messages continue.
Expired positions are removed from ranking, pinned views, lists, and maps.

## Flight metadata and marketed-carrier logos

Set `flightradar_api_key` in `feederboard.json`, `FR24_API_TOKEN` in the
environment, or pass `--flightradar-api-key`. The primary lookup uses
Flightradar24's Flight Summary Light endpoint, filtered by the current callsign
over the previous 24 hours, then checks the returned Mode S hex against the
observed aircraft. When available, a verified aircraft-cache registration or an
observed N-number callsign also narrows the query using `registrations`. An explicit
registration supplied by another source takes precedence. The first query uses
`limit=1`; if a successful response has no active flight matching the observed hex,
one retry requests up to 10 records (capped by the remaining result budget), keeping
the same callsign, registration, and time window. HTTP failures and budget denials
do not trigger expansion; with no observed hex there is no expansion.

The carrier, route, aircraft type, and provider flight ID
are cached **by callsign** for 30 days by default
(`flight_cache_seconds: 2592000`) in the `flight_metadata` table of
`feederboard-cache.sqlite3` (change the path with `cache_database_file`). See the
[Flight Summary documentation](https://fr24api.flightradar24.com/docs/endpoints/flight-summary).

Only enrichment whose returned Mode S hex matches the observed aircraft can
store permanent type/registration attributes in `aircraft_metadata`. Transmitted
N-number callsigns can also supply registration directly. Future sightings reuse
verified attributes before flight enrichment arrives. Responses without a
verifiable hex can supply a route and carrier, but cannot teach aircraft identity.
This aircraft cache never initiates API calls. Registration and aircraft ICAO/Mode S
hex are stored only with aircraft metadata, never in the flight table. A fresh
flight-cache hit is reused when another aircraft operates the same flight number,
without another flight API lookup. A known type for the current aircraft takes
precedence; otherwise the flight's cached type is displayed. That fallback may be
stale and is never copied into the permanent aircraft cache.

Change `flight_cache_seconds` in JSON, the web configuration editor, or with
`--flight-cache-seconds` to choose another lifetime in seconds. New lookups use
that lifetime; existing entries retain their original expiry. Airport label
normalization does not renew flight expiry. On the next startup, older databases
are migrated automatically: duplicate flight numbers retain the entry with the
latest expiry, registration/aircraft ICAO columns are removed, and verified
identity details are retained in the aircraft table. Airport caches and API
usage counters are preserved.

Flight Summary Light supplies four-letter ICAO airport codes. The app converts
each new airport through Flightradar24's Airports Light endpoint and saves its
IATA code and name permanently in the database's `airport_metadata` table.
Cached airports never expire, so each ICAO code requires at most one successful
Airports Light request. Existing `airport_codes` tables are migrated
automatically. When the SQLite database is first created, valid
entries in the former `marketed_carriers.json` and `airport_codes.json` caches
are imported automatically. See the
[Airports API documentation](https://fr24api.flightradar24.com/docs/endpoints/airports).

Set `flightradar_enabled` or `flightaware_enabled` to `false` to disable that
provider globally while retaining its API key in the configuration. Disabling
Flightradar24 also disables Airports Light requests. Existing SQLite cache data
remains available when either provider is disabled. The equivalent command-line
switches are `--no-flightradar-enabled` and `--no-flightaware-enabled`.

FlightAware AeroAPI remains available as a fallback through
`flightaware_api_key`, `FLIGHTAWARE_API_KEY`, or `--flightaware-api-key`. It is
only called when the FlightRadar24 lookup fails or returns no matching summary.
Without either key or a successful lookup, the app uses its local unambiguous
parent-carrier mapping and leaves multi-partner operators unchanged. Map view
never initiates API calls; it only reuses metadata already in the cache.

## Rotating display scenes

By default, the display rotates through single flights for 60 seconds, then shows
a 20-second north-up map of all currently tracked aircraft. Dots are colored by advertised carrier, and
simplified Natural Earth coastline and US state outlines are drawn beneath
them. The map is followed by a 20-second table of the five closest current
flights. Its `IDENT`, `ROUTE`, `NM`, and `KFT` columns show the callsign (then
registration or Mode S hex code when a callsign is unavailable), known IATA
route, distance from the configured center in nautical miles, and altitude in
thousands of feet. Each row uses the top-line accent color from that airline's
single-flight display. Airline callsign prefixes are changed to the cached
marketing ICAO code when available, with local unambiguous regional mappings as
a fallback. The table only reads cached metadata; it never starts a paid API
lookup by default. Set `list_api_lookups` to `true` to resolve uncached flight
metadata for the current and following list pages. All API enrichment runs on a
background worker: single-flight and list views render cached data immediately,
then redraw as results arrive. During each single-flight dwell it queues the next
rotation candidate; during each list page it queues the following five rows.
Each uncached aircraft/callsign prepared for display may require a paid lookup.
Lookups refresh after expiration and retry temporary failures with exponential
backoff, starting at `metadata_retry_seconds` (30 seconds) and capped at 300
seconds. Active requests are deduplicated; request and retry queues are bounded.
FR24 identity matching considers up to ten returned summaries, so a request may
consume multiple provider credits.

The map's configured radius defaults to ±200 statute miles horizontally. Each
new map scene cycles through `map_zoom_levels`, which defaults to
`[1, 2, 3]`: 1× uses the configured radius, 2× uses half that radius, and 3×
uses one third. Its vertical range follows the 128×64 display aspect ratio and
uses the same geographic scale per pixel in both directions.

Automatic rotation follows **single → map → list → single**:

- `single_duration_seconds` (default 60): total time spent rotating single flights.
- `single_dwell_seconds` (default 10): time per aircraft during that phase.
- `map_duration_seconds` (default 20): time displaying the map.
- `list_duration_seconds` (default 20): total time paging through the list.
- `list_page_count` (default 4): maximum number of five-flight list pages. The
  list duration is divided equally across the available pages, up to this count.
  For example, 20 seconds and 4 pages means 5 seconds per page; if only 2 pages
  contain aircraft, each receives 10 seconds. No empty padding pages are shown.

Set any phase duration to `0` to skip it immediately. All three at zero blanks
all display scenes while gathering and the web panel remain available. Phase
boundaries take precedence over an individual aircraft's dwell. Configure map
range/zoom with `map_radius_miles` and `map_zoom_levels`. Every setting has a
corresponding CLI option and web form field. Old JSON `overview_*` names and
`dwell_seconds` load as aliases; saving uses the new names. The old map interval
value becomes the single-phase duration. Both supplied configuration files use
the new names. Legacy `list_page_seconds` converts to a page count by dividing
the list duration by that interval and rounding up (at least one page).

At the start of list mode, all positioned aircraft are sorted by
distance and that order is frozen for the display interval. Callsign, altitude,
distance, and metadata continue to refresh in place as ADS-B and background
enrichment updates arrive. Each five-row page receives
an equal share of `list_duration_seconds`, showing at most `list_page_count` pages.

Major U.S. commercial airports appear as single full-intensity white pixels when
the effective map radius is greater than 60 miles. At 60 miles or less, those
pixels are replaced by subdued runway layouts. Runway centerlines use their real
positions and orientations but are rendered at 1.6× geographic length for
visibility on the LED matrix. The airport and runway data is stored in
`feederboard/assets/major_airport_runways.json`, so this layer does not make API
requests.

Map dots use the same airline accent chosen for list rows. Before age fading, each color is scaled
without changing its hue until its brightest RGB channel reaches full intensity.

| ICAO | Airline | Map RGB | Appearance |
| --- | --- | --- | --- |
| `AAL` | American Airlines | `(255, 47, 61)` | Red |
| `DAL` | Delta Air Lines | `(146, 164, 255)` | Pale blue |
| `UAL` | United Airlines | `(0, 196, 255)` | Cyan-blue |
| `SWA` | Southwest Airlines | `(255, 195, 0)` | Gold |
| `ASA` | Alaska Airlines | `(0, 255, 231)` | Turquoise |
| `JBU` | JetBlue | `(99, 185, 255)` | Light blue |
| `FFT` | Frontier Airlines | `(165, 255, 96)` | Light green |
| `NKS` | Spirit Airlines | `(255, 255, 255)` | White |
| `FDX` | FedEx | `(255, 95, 30)` | Orange |
| `UPS` | UPS | `(255, 197, 65)` | Amber |
| `GTI` | Atlas Air | `(255, 195, 38)` | Gold |
| `CKS` | Kalitta Air | `(255, 255, 255)` | White |

## Verify

```sh
python3 -m unittest discover -s tests -v
```

## Display adapter

Both `TerminalDisplay` and `PanelDisplay` use the same native 128×64 renderer
for aircraft details, logos, bearing arrows, overview maps, and the nearby-flight
table. Panel mode also shows a waiting screen when no aircraft positions are
available and clears the panels on normal exit or Ctrl+C. After the first
aircraft position has been received, returning to the waiting state forces the
SBS connection to reconnect. If the feed remains empty, it reconnects every 60
seconds until aircraft positions resume.

### Raspberry Pi panel mode

On the Raspberry Pi 5, install the optional hardware dependencies into a virtual
environment (or use the environment already running your working panel test):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-panel.txt
.venv/bin/python -m feederboard --display panel
```

The hardware configuration matches `/home/adamp/src/sign/test.py`: two 64×64
panels daisy-chained horizontally on the Adafruit Triple LED Matrix Bonnet,
128×64 geometry, five address lines, normal orientation, and `RGB888Packed`
colors. The physical panels swap red and blue, so panel mode uses PioMatter's
`Active3BGR` pinout variant to correct them; terminal RGB output is unchanged.
Keep the same wiring and hardware access permissions as
the working test. This uses the framebuffer API documented in
[Adafruit's panel initialization guide](https://learn.adafruit.com/adafruit-triple-led-matrix-bonnet-for-raspberry-pi-with-hub75/initialization-config).

To persist the mode, add `"display": "panel"` to `feederboard.json`.
Terminal remains the default, and the CLI overrides the config:

```sh
python3 -m feederboard --display terminal
```

Hardware libraries are imported only in panel mode. `--once` exits after the
first available aircraft frame (or first frame of an explicitly selected map/list
scene) and clears the panel; omit it for continuous physical display.

To inspect color-pin ordering and full-panel color uniformity, run the panel
test sequence:

```sh
.venv/bin/python -m feederboard.panel_color_test
```

It shows the labeled `RED`, `BLUE`, and `GREEN` channel swatches, followed by
full-screen, full-intensity red, blue, green, and white. Each scene remains on
the panels for five seconds. The labels describe the framebuffer channel being
energized, so a `RED` section that physically appears blue means the red and
blue channels are swapped. The panels clear after the sequence or on Ctrl+C.

## Airline-logo assets

The complete `Jxck-S/airline-logos` repository is vendored in
`feederboard/assets/airline-logos/`. The renderer uses all ICAO-named PNGs in
its `flightaware_logos/` directory, not just operators in the local registry.
When a flight has no airline logo, the renderer derives the aircraft
manufacturer from its ICAO type designator and shows a bundled corporate logo
or compact manufacturer wordmark in the same area. The bearing arrow remains
on the right, with the distance centered beneath it on the aircraft-type row.
Flights identified by distinctive U.S. military operator codes or callsigns
show the Air Force, Army, Navy, Marine Corps, Coast Guard, or Space Force mark
in that area before the manufacturer fallback is considered. The operator-code
mappings follow the FAA's
[Contractions order](https://www.faa.gov/regulations_policies/orders_notices/index.cfm/go/document.current/documentNumber/7340.2).
Those logos remain the property of their respective owners and are included
for operator and aircraft identification in this flight-tracking display. See
the source repository's
[usage notice](https://github.com/Jxck-S/airline-logos).

After cloning this repository, initialize its logo source with:

```sh
git submodule update --init --recursive
```


## Display controls

All options below work in JSON (underscores) and on the command line (hyphens).
CLI values override JSON; empty API-key placeholders preserve environment keys.
Configuration rejects unknown keys, quoted booleans, invalid types, non-finite
numbers, and invalid ranges before opening the display. An explicitly selected
missing `--config` file is an error.

| Setting | Default | Behavior |
| --- | --- | --- |
| `brightness` | `100` | Output intensity, 0–100 percent, for terminal and panel. |
| `night_enabled` | `false` | Enable a daily brightness schedule in the machine's local timezone. |
| `night_start`, `night_end` | `"22:00"`, `"07:00"` | 24-hour times; midnight-crossing schedules work. Equal times disable the night interval. |
| `night_brightness` | `20` | Intensity during the night interval. |
| `airborne_only` | `false` | Show only aircraft explicitly reporting airborne; excludes unknown ground state. |
| `min_altitude_ft`, `max_altitude_ft` | `null` | Optional altitude bounds; unknown altitude is excluded when a bound is active. |
| `max_distance_nm` | `null` | Optional distance limit shared by all scenes. |
| `pin` | `""` | Callsign or Mode S hex to hold in flight view while it remains fresh and passes filters. Missing targets resume normal selection. |
| `scene` | `"auto"` | `auto`, `single`, `map`, or `list`. A zero-duration scene is disabled even in fixed mode. |
| `map_details` | `true` | Trails at runway zoom levels, plus position-age fading at all zoom levels. |
| `trail_points` | `64` | Maximum trail samples per aircraft, 0–64; 0 disables trails. |
| `trail_duration_seconds` | `120` | Length of trail history; positions are sampled across this interval. |

Fixed list mode refreshes its ranking after each list-duration window.
Fixed map mode holds its chosen zoom. Automatic rotation retains the
configured map/list timing and zoom cycle. Positions fade as they age and are
removed at `position_stale_seconds`. Current positions are drawn above trails,
with trails below 25% of the current position's intensity.
Trails are shown only at an effective radius of 60 statute miles or less,
using the same threshold as runway layouts. History is collected at every zoom
level, so zooming in reveals the preceding two minutes by default. Sampling
keeps frequent ADS-B updates from replacing the entire trail within seconds.
Trails expire by age and are cleared when the aircraft's position becomes stale.
Map extent remains configured in statute
miles for compatibility. The map has no scale bar or compass label.
JSON file edits take effect on the next launch; web configuration saves apply immediately.

```sh
python3 -m feederboard --brightness 70 --night-enabled --night-brightness 15
python3 -m feederboard --airborne-only --max-distance-nm 40 --min-altitude-ft 1000
python3 -m feederboard --pin AAL123
python3 -m feederboard --scene map --map-radius-miles 60
```

## Health, diagnostics, and result budgets

The feed indicator is hidden when connected with recent valid messages.
Otherwise, a single pixel at the upper-right corner is amber for a connected feed
with no recent valid messages, or red for a disconnected feed. A separate magenta indicator marks
the latest enrichment error or exhausted result budget. Empty flight screens
distinguish an offline receiver, no aircraft, and aircraft excluded by filters.
The receiver preserves partial records across quiet periods and drops records
larger than 4096 bytes. SBS ground flags `-1` and `1` both mean ground.

The application writes credential-free health information once per second to
`feederboard-status.json`. Set `status_file` to an empty string to disable it.
`--diagnose` reads the status and database without opening hardware, contacting a
receiver, making API calls, or creating a database:

```sh
python3 -m feederboard --diagnose
python3 -m feederboard --log-level INFO
```

The report includes status age, feed connection/message counters, malformed
records, visible/tracked counts, worker errors, cache hits, provider fallback
attempts, and today's result/request/success/error/denial totals by provider and endpoint.
The final status marks a normal shutdown as stopped. Logs go to stderr.

`api_hourly_limit` and `api_daily_limit` budget **returned results across both
providers and airport conversion**, rather than HTTP calls. Defaults are `0`
(unlimited). Every returned flight record counts, including records discarded by
local aircraft/flight-status filtering. A returned airport record counts as one;
empty responses and failed requests count as zero results. Requests, successes,
errors, and budget denials are tracked separately.

In-flight result capacity is reserved atomically in SQLite; unused capacity is
released after the response arrives. Flightradar24's requested `limit` is reduced
to the remaining capacity. FlightAware responses are counted in full, but because
those requests do not specify a per-result limit, a single response can cross the
budget; subsequent requests are blocked. Limits use UTC hour/day windows based on
request start time. Pending reservations survive restarts conservatively until
their UTC windows expire if a process dies before recording its response.
Cached data remains available when a budget is reached. Counters last 90 days.
Existing request history is preserved during migration, but historical result
counts cannot be reconstructed; result accounting starts with this update.
These limits count records, not money or weighted provider credits.

```sh
python3 -m feederboard --api-hourly-limit 100 --api-daily-limit 1000
```

Flightradar24 credit usage is also verified through
[`GET /api/usage?period=24h`](https://github.com/Flightradar24/fr24api-sdk-python/blob/main/src/fr24sdk/resources/usage.py)
at application startup and hourly thereafter, even when all flights are cached
or no aircraft are arriving. The sum of the reported `credits` is compared with
`api_daily_limit`, which serves as the rolling 24-hour FR24 **credit ceiling** in
addition to the local daily result budget. `0` disables the ceiling but retains
usage monitoring. This does not infer a subscription allowance from your plan.
The provider report captures charges that result counts alone cannot represent,
including empty responses and differently priced historical records.

At or above that ceiling, FR24 flight and airport data requests pause until a
later check reports usage below it. Failed or malformed checks also pause those
requests until verification succeeds; they are retried on the hourly schedule.
Cached metadata, SBS reception, display, and FlightAware fallback remain usable.
The usage check bypasses the local result budget so exhaustion cannot prevent
recovery. It runs only when FR24 is enabled with an API key and gathering is on;
replay never contacts it.

The check schedule and last result are persisted per API credential without
storing the token in the cache. Configuration changes within the running process
do not trigger extra usage calls. Each new application process requests a fresh
startup check, waiting if necessary to respect the provider's one-call-per-minute
usage-endpoint rate limit. FR24 data requests wait for that startup verification.
The web panel and runtime status show credits over 24 hours, the configured
ceiling, last/next check times, and verification errors. These are hourly snapshots,
not a guarantee against crossing the credit ceiling between checks.


The cache migrates automatically. Old callsign-only flight entries are discarded
because they cannot identify the current aircraft. Existing aircraft rows are
retained but marked unverified until relearned; airport names and codes are
preserved. Airport-label normalization no longer extends a flight's expiry.

## Offline replay

Replay never connects to the receiver and automatically disables both API
providers, even when keys are configured. Use a temporary cache for isolated
experiments:

```sh
python3 -m feederboard --config feederboard.example.json --display terminal \
  --replay examples/demo.sbs --replay-loop --replay-speed 2 \
  --cache-database-file /tmp/feederboard-demo.sqlite3 \
  --status-file /tmp/feederboard-demo-status.json
```

Raw SBS files play at `replay_interval` seconds per record (default 0.2), divided
by `replay_speed`. For recorded timing, use JSONL with one object per line:

```json
{"offset": 0.0, "line": "MSG,..."}
{"offset": 1.5, "line": "MSG,..."}
```

Offsets are nonnegative seconds from the beginning, in increasing order. Replay
assigns current observation timestamps so historical records can be displayed.
Without `replay_loop`, the app renders the final state and exits at EOF; malformed
replay input exits with an error. Ctrl+C and SIGTERM stop workers and clear panels.

## Development and installation

```sh
git submodule update --init --recursive
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m unittest discover -s tests -v
```

`feederboard` and `feederboard-panel-test` console commands are installed with the
package. Wheels include map and logo assets; initialize the logo submodule before
building. CI runs the suite on Python 3.11, 3.12, and 3.13, checks installed assets,
and exercises offline replay. Panel-driver calls are mocked in automated tests.

`requirements-panel.txt` uses `constraints-panel.txt`, which records the versions
from the existing Raspberry Pi virtual environment, including transitive hardware
dependencies. Use these together for panel installs. Updating constraints requires
rerunning the suite and the physical panel color test; software tests cannot
verify wiring, brightness, or driver timing on real hardware.

Code responsibilities:

- `app.py`: application composition and display loop.
- `config.py`: typed configuration and CLI validation.
- `receiver.py`: bounded SBS transport, health, and replay.
- `tracker.py`, `selection.py`, `scenes.py`: freshness, filters, and scene scheduling.
- `enrichment.py`: background requests, retries, and shutdown.
- `marketing.py`, `providers.py`, `cache.py`: enrichment policy, provider adapters, and persistence/budgets.
- `canvas.py`, `identity.py`, `display.py`: pixel primitives, identities/assets, and scene/output rendering.
- `preferences.py`, `diagnostics.py`: brightness schedules and operational reports.

## Web control panel

Enable the built-in panel with `"web_enabled": true` in `feederboard.json`, or
start with `python3 -m feederboard --web-enabled`. Open
`http://127.0.0.1:8080` on the board. `web_port` changes the port; it is separate
from the SBS receiver's `port`. The panel requires no additional packages.

For access from another device on your local network, set `web_host` to
`"0.0.0.0"` (or the board's IPv4 address) and set a long, private `web_token`.
Open `http://BOARD_IP:8080` and enter that token. A token is required for any
non-loopback bind. After a successful sign-in, the browser receives an HttpOnly,
same-site session cookie that expires after 30 days; changing `web_token`
invalidates existing sessions. This is a local HTTP service; use an SSH tunnel for access
across untrusted networks. API keys and the saved token are never returned by
the settings API. Password fields keep their existing value when left blank;
use **Clear saved value** to remove one.

The panel includes:

- Independent **Screen** and **Data gathering** switches, each offering **On**,
  **Off**, and **Follow schedule**. Turning the screen off renders a fully black
  frame. Turning gathering off disconnects SBS/replay and stops queued enrichment
  work and new API requests; an already-running HTTP request may finish. The web
  panel stays running while either is off.
- A form for every configuration field. **Save and apply** validates and atomically
  writes the complete effective settings (including CLI overrides) to `config`,
  with owner-only file permissions, then restarts the data workers in-process.
  Current tracked aircraft and scene rotation reset; session observation totals
  survive. Edits from a stale browser tab are rejected until settings are reloaded.
  Unwritable files and invalid values leave the active settings unchanged.
- Session message counts, unique aircraft and flight callsigns, maximum observed
  altitude, recent sightings, current tracked/visible counts, feed health, and
  API result/request/success/error/budget-denial counts by provider and endpoint for the
  current UTC day. Unique counters cap at 65,536 each to bound memory. API counters
  persist in the selected cache database; observation totals reset on process restart.

Changing web host/port/token requires reconnecting at the new address with the new
credentials. Disabling `web_enabled` closes the server; to enable it again, edit
JSON and restart. `once` and `diagnose` are command-line/launch conveniences;
`diagnose` takes effect on the next process launch. A replay with the panel enabled
keeps the process available after the recording finishes.

### Operating hours

```json
{
  "screen_enabled": true,
  "gathering_enabled": true,
  "schedule_enabled": true,
  "schedule_start": "07:00",
  "schedule_end": "22:00"
}
```

Hours repeat daily in the board's local timezone. Start is inclusive and end
exclusive. Overnight windows such as `22:00`–`07:00` are supported; equal times
mean all day. Outside the window, both gathering and display turn off. Within
it, `screen_enabled` and `gathering_enabled` determine their default states.
Disabling the schedule uses these defaults all day.

The web switches override both the schedule and their default enable flags.
Overrides last until **Follow schedule** is selected or the process restarts;
they are deliberately not written into the configuration file. Each switch can
follow the schedule independently.

### Priority flights

Set `priority_flights` to a list such as `["AAL123", "UAL456", "DL789"]`.
Use the exact SBS/ICAO operating callsign, particularly for regional airlines
whose operating callsign differs from the ticketed flight number. Common IATA
prefixes AA, DL, UA, WN, AS, B6, F9, NK, FX, BA, AF, LH, AC, and KL are also
recognized. Matching ignores case and spaces; it does not make API calls.

Fresh, positioned priority flights sort ahead of ordinary aircraft in single
flight rotation and list mode, with real distance still displayed. Single rotation includes all eligible
priority flights even when there are more than `closest_count`; the list still
respects its `list_page_count` cap.
Multiple priorities sort by actual distance. Altitude/airborne/distance filters
still apply, and stale flights disappear normally. A new priority sighting
refreshes the list ranking; flight rotation keeps the current dwell before
advancing. Explicit `pin` selects that aircraft during the single phase without interrupting the map/list cycle. Map positions and
map coverage are unchanged.
