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
  --host 10.0.1.230 --port 30003 --closest-count 5 --dwell-seconds 10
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
observed aircraft. Its carrier, route, aircraft identity, and provider flight ID
are cached by callsign **and** observed Mode S hex for 15 minutes by default
(`flight_cache_seconds`) in the `flight_metadata` table of
`feederboard-cache.sqlite3` (change the path with `cache_database_file`). See the
[Flight Summary documentation](https://fr24api.flightradar24.com/docs/endpoints/flight-summary).

Only enrichment whose returned Mode S hex matches the observed aircraft can
store permanent type/registration attributes in `aircraft_metadata`. Transmitted
N-number callsigns can also supply registration directly. Future sightings reuse
verified attributes before flight enrichment arrives. Responses without a
verifiable hex can supply a route and carrier, but cannot teach aircraft identity.
This aircraft cache never initiates API calls.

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

Every 60 seconds by default, the display switches to a 20-second north-up map
of all currently tracked aircraft. Dots are colored by advertised carrier, and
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
new map scene cycles through `overview_zoom_levels`, which defaults to
`[1, 2, 3]`: 1× uses the configured radius, 2× uses half that radius, and 3×
uses one third. Its vertical range follows the 128×64 display aspect ratio and
uses the same geographic scale per pixel in both directions. Configure the scene
timing, map range, and zoom sequence with
`overview_interval_seconds`, `overview_duration_seconds`, and
`list_duration_seconds`, `list_page_seconds`, `overview_radius_miles`, and
`overview_zoom_levels` in `feederboard.json` (or their corresponding CLI
options). Set
`overview_duration_seconds` to `0` to disable the map or
`list_duration_seconds` to `0` to disable the nearby-flight list. When both are
zero, the display remains in single-flight rotation. A displayed single flight
always completes its configured dwell before an enabled map/list sequence
begins. At the start of list mode, all positioned aircraft are sorted by
distance and that order is frozen for the display interval. Callsign, altitude,
distance, and metadata continue to refresh in place as ADS-B and background
enrichment updates arrive. The list advances by five rows every
`list_page_seconds` and holds on the final page until list mode ends.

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
| `scene` | `"auto"` | `auto`, `flight`, `overview`, or `list`. A visible pinned aircraft takes precedence. |
| `map_details` | `true` | Trails at runway zoom levels, plus position-age fading at all zoom levels. |
| `trail_points` | `64` | Maximum trail samples per aircraft, 0–64; 0 disables trails. |
| `trail_duration_seconds` | `120` | Length of trail history; positions are sampled across this interval. |

Fixed list mode refreshes its ranking after all pages have had time to display.
Fixed overview mode holds its chosen zoom. Automatic rotation retains the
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
Changes to configuration take effect on the next launch.

```sh
python3 -m feederboard --brightness 70 --night-enabled --night-brightness 15
python3 -m feederboard --airborne-only --max-distance-nm 40 --min-altitude-ft 1000
python3 -m feederboard --pin AAL123
python3 -m feederboard --scene overview --overview-radius-miles 60
```

## Health, diagnostics, and request budgets

The feed indicator is hidden when connected with recent valid messages.
Otherwise, a single pixel at the upper-right corner is amber for a connected feed
with no recent valid messages, or red for a disconnected feed. A separate magenta indicator marks
the latest enrichment error or exhausted request budget. Empty flight screens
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
attempts, and today's request/success/error/denial totals by provider and endpoint.
The final status marks a normal shutdown as stopped. Logs go to stderr.

`api_hourly_limit` and `api_daily_limit` cap **outbound requests across both
providers and airport conversion**. Defaults are `0` (unlimited). Reservations
are atomic in SQLite and survive restarts, including unsuccessful requests.
Limits reset at UTC hour/day boundaries. Cached data continues to work when a
budget is reached. Counters are retained for 90 days. These are request limits,
not monetary or provider-credit limits: endpoint prices and results per request
vary.

```sh
python3 -m feederboard --api-hourly-limit 100 --api-daily-limit 1000
```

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
