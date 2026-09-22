# feederboard

`feederboard` listens to a BaseStation/SBS-1 receiver, ranks aircraft by their
great-circle distance from a configured location, and simulates the rotating
128×64 RGB LED display in a terminal. It uses only Python's standard library.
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
`feederboard.json` for installed defaults, including an empty
`flightaware_api_key` field. Edit it for persistent changes; use `--config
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

## Marketed regional-carrier logos

Set `FLIGHTAWARE_API_KEY` (or pass `--flightaware-api-key`) to resolve each
regional flight's marketed major carrier through FlightAware AeroAPI. Results
are saved in `marketed_carriers.json` for one year (change the path with
`marketing_cache_file`). Without a key or a successful lookup, the app uses
its local, unambiguous parent-carrier mapping and leaves multi-partner operators
unchanged.

The same single AeroAPI response also supplies origin, destination, and ICAO
aircraft type metadata; these values are retained with the cached carrier data
for future display layouts without creating additional API requests.

## Timed traffic overview

Every 60 seconds by default, the display switches to a 20-second north-up map
of all currently tracked aircraft. Dots are colored by advertised carrier. The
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

`TerminalDisplay` intentionally receives a `DisplayFrame` instead of reading
the receiver directly. Replacing it with an LED-matrix adapter later only
requires implementing `render(frame)`, with `frame.lines` ready for a compact
128×64 layout. The terminal renderer translates common three-letter ICAO
callsign prefixes (such as `AAL`, `DAL`, `UAL`, and `SWA`) into actual operator
logo assets; unrecognised or unavailable operators use a neutral color mark.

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
