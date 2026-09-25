# feederboard

`feederboard` listens to a BaseStation/SBS-1 receiver, ranks aircraft by their
great-circle distance from a configured location, and simulates the rotating
128×64 RGB LED display in a terminal or on two daisy-chained 64×64 LED panels.
Terminal mode uses only Python's standard library.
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
`--stale-seconds`.

## Flight metadata and marketed-carrier logos

Set `flightradar_api_key` in `feederboard.json`, `FR24_API_TOKEN` in the
environment, or pass `--flightradar-api-key`. The primary lookup uses
Flightradar24's Flight Summary Light endpoint, filtered by the current callsign
over the previous 24 hours. Its `painted_as` carrier, route, and aircraft type
are saved for one year in the `flight_metadata` table of
`feederboard-cache.sqlite3` (change the path with `cache_database_file`). See the
[Flight Summary documentation](https://fr24api.flightradar24.com/docs/endpoints/flight-summary).

When normal enrichment supplies an aircraft type or registration, the app also
stores it permanently in `aircraft_metadata`, keyed by the aircraft's Mode S
ICAO hex code. Future sightings can use those values before metadata for the
current callsign is available. This aircraft cache never initiates API calls.

Flight Summary Light supplies four-letter ICAO airport codes. The app converts
each new airport through Flightradar24's Airports Light endpoint and saves the
IATA result permanently in the database's `airport_codes` table. Cached
airports never expire, so each ICAO code requires at most one successful
Airports Light request. When the SQLite database is first created, valid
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
This may issue one paid lookup for every uncached callsign prepared for display.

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

When the effective map radius is 60 miles or less, the map also draws subdued
runway layouts for nearby major U.S. commercial airports. Runway centerlines use
their real positions and orientations but are rendered at 1.6× geographic length
for visibility on the LED matrix. The airport and runway data is stored in
`feederboard/assets/major_airport_runways.json`, so this layer does not make API
requests.

Map dots use the same airline accent chosen for list rows. Each color is scaled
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
first available aircraft frame and clears the panel; omit it for continuous
physical display.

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
