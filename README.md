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

Flight Summary Light supplies four-letter ICAO airport codes. The app converts
each new airport through Flightradar24's Airports Light endpoint and saves the
IATA result permanently in the database's `airport_codes` table. Cached
airports never expire, so each ICAO code requires at most one successful
Airports Light request. When the SQLite database is first created, valid
entries in the former `marketed_carriers.json` and `airport_codes.json` caches
are imported automatically. See the
[Airports API documentation](https://fr24api.flightradar24.com/docs/endpoints/airports).

FlightAware AeroAPI remains available as a fallback through
`flightaware_api_key`, `FLIGHTAWARE_API_KEY`, or `--flightaware-api-key`. It is
only called when the FlightRadar24 lookup fails or returns no matching summary.
Without either key or a successful lookup, the app uses its local unambiguous
parent-carrier mapping and leaves multi-partner operators unchanged. Map view
never initiates API calls; it only reuses metadata already in the cache.

## Timed traffic overview

Every 60 seconds by default, the display switches to a 20-second north-up map
of all currently tracked aircraft. Dots are colored by advertised carrier, and
simplified Natural Earth coastline and US state outlines are drawn beneath
them. The
full display spans a default ±200 statute miles horizontally and ±100 miles
vertically. Configure these values with
`overview_interval_seconds`, `overview_duration_seconds`, and
`overview_radius_miles` / `overview_vertical_radius_miles` in `feederboard.json`
(or their corresponding CLI options).

## Verify

```sh
python3 -m unittest discover -s tests -v
```

## Display adapter

Both `TerminalDisplay` and `PanelDisplay` use the same native 128×64 renderer
for aircraft details, logos, bearing arrows, and overview maps. Panel mode
also shows a waiting screen when no aircraft positions are available and
clears the panels on normal exit or Ctrl+C.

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
Those logos remain the property of their respective owners and are included for
airline identification in this flight-tracking display. See the source
repository's [usage notice](https://github.com/Jxck-S/airline-logos).

After cloning this repository, initialize its logo source with:

```sh
git submodule update --init --recursive
```
