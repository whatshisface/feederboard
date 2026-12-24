# Developer and detailed operational reference

This document preserves the detailed implementation, operational, and historical
context formerly kept in the README. It is intended primarily for Codex and
other developers. For normal installation and operation, use the
[user README](../README.md). Commands here assume the repository root.

Read the sections relevant to a change; the cache migrations and manual repair
procedures describe existing installations and are not normal setup steps.
Current source code is authoritative when historical notes conflict with it.

- [Metadata, identity, and cache behavior](#flight-metadata-and-marketed-carrier-logos)
- [Legacy Jazz cache repair](#legacy-jazz-cache-repair)
- [LED scenes and rendering](#rotating-display-scenes)
- [Hardware details](#raspberry-pi-panel-mode)
- [Usage budgets and spending guards](#health-diagnostics-and-result-budgets)
- [Development and shared-core architecture](#development-and-installation)
- [Browser controls, schedules, and priorities](#web-control-panel)


`feederboard` listens to a BaseStation/SBS-1 receiver, ranks aircraft by their
great-circle distance from a configured location, and simulates the rotating
128×64 RGB LED display in a terminal or on two daisy-chained 64×64 LED panels.
Requires Python 3.11 or newer. Terminal mode needs only the core package dependencies; hardware libraries are optional.
The simulator maintains a native 128×64 RGB canvas and renders each LED as two
ANSI true-color terminal cells (256 columns by 64 rows), compensating for the
roughly 2:1 height-to-width ratio of typical monospace terminal cells so pixels
appear square.

## Run

```sh
python3 -m feederboard
```

## Start on boot (Raspberry Pi)

The [LED unit template](../systemd/feederboard.service.in) runs Feederboard from
its checkout under an unprivileged service account and restarts it after an
unexpected exit. It waits for the network-online target so the receiver and
optional API checks have networking available.

Before enabling it, configure `feederboard.yaml` for the installed panel. In
particular, use `display: panel` for the LED hardware. Install panel
dependencies into the existing virtual environment if they are not already
present (see [panel mode](#raspberry-pi-panel-mode) for native build prerequisites):

```sh
.venv/bin/pip install -r requirements-panel.txt
```

Install and start the service:

```sh
sudo systemd/install-feederboard-service.sh
```

Both service installers fill in the unit template with the checkout's absolute
path and the user invoking `sudo`. Pass a local username as the first argument
to select a different service account. This argument is required when running
directly as root. The service uses that user's primary group. The account needs
access to the checkout, writable runtime paths, and any panel devices it uses.
The installer writes the unit to `/etc/systemd/system/`, reloads systemd,
enables startup, and restarts the service immediately. Check its state and live
logs with:

```sh
systemctl status feederboard
journalctl -u feederboard -f
```

After changing `feederboard.yaml`, apply the change with:

```sh
sudo -n systemctl restart feederboard
```

To stop it from starting on boot, run `sudo systemctl disable --now feederboard`.
The process also writes its normal status to `feederboard-status.json`; if the
web panel is enabled, it remains available at its configured host and port.

The installed location defaults to `38.8512, -77.0402`. Override it for a
different display or test site:

```sh
python3 -m feederboard --latitude 40.7128 --longitude -74.0060
```

### Passwordless service restart

Both service installers also install a narrow sudoers rule for the unit's
`User=` account. The service continues to run as that unprivileged user. Only
`sudo -n /usr/bin/systemctl restart feederboard` (or `feederboard-screen` for the
screen installer) is authorized without a password; the `.service` spelling is
also accepted. Stop, enable/disable, edits to units, other services, and extra
systemctl arguments retain normal authorization. Plain `systemctl restart`
still follows systemd/Polkit authorization; use `sudo -n` for this rule.

For an existing install, grant permission without restarting or reinstalling the
service, running on the board itself:

```sh
sudo sh systemd/install-feederboard-restart-permission.sh feederboard
# For the screen backend instead:
sudo sh systemd/install-feederboard-restart-permission.sh feederboard-screen
```

These installation commands require administrator privileges once. By default
the standalone installer grants the user invoking sudo; an optional second
argument selects another existing local username (required when invoked
directly as root). It accepts only these two unit names and simple lowercase
local usernames (avoiding sudoers aliases), refuses UID zero, validates the
fragment with `visudo -cf`, and atomically installs it with mode 0440. Repeating
installation replaces the same
rule. It does not restart the service or change its unit/configuration.

Rules live at `/etc/sudoers.d/feederboard-restart-feederboard-USERNAME` and
`/etc/sudoers.d/feederboard-restart-feederboard-screen-USERNAME`. Remove the
appropriate file with administrator privileges to revoke this grant; reinstalling
the corresponding service grants it again. Grants to other usernames persist
until removed. The root-owned systemd unit must keep an unprivileged `User=`;
the supplied units reference a user-writable checkout and are not suitable for
running as root with delegated restart access. No rule is installed merely by
updating the checkout: an administrator must run an installer on each board.

Validate the privilege boundary and generated fragments without changing `/etc`:

```sh
.venv/bin/python -m unittest discover -s tests -p test_service_restart_permission.py -v
```

These checks use the real `visudo` parser when sudo/systemd are installed and
otherwise skip; all installation destinations are redirected to a temporary directory.

## Configuration file

Copy [the starter](../feederboard.starter.yaml) to `feederboard.yaml` for a
new installation. [The complete example](../feederboard.example.yaml) lists
all user settings with their built-in defaults. The SBS receiver defaults to
`127.0.0.1:30003`. Set `host` for a remote receiver and replace the example
coordinates with the observer's location. For example, to override YAML for
a receiver on the LAN, run

```sh
python3 -m feederboard --latitude 40.7128 --longitude -74.0060 \
  --host receiver.local --port 30003 --closest-count 5 --single-dwell-seconds 10
```

`core.config.parse_config_args()` handles the LED, screen and panel test
launchers. The default file is optional. An explicit `--config PATH` must
exist. The selected path takes precedence over any embedded `config` field
from older saves. `--help` shows common flags for the command, and
`--help-all` describes all shared CLI flags. Both work without reading the
local YAML and never print environment or saved values. Advanced flags are
accepted even when absent from short help. Keep the groups and short lists in
`core/cli_help.py` in sync with `AppConfig`. The YAML and browser setting
`map_background_brightness` deliberately has no CLI flag.

Use `--once` to render one frame, which is useful for smoke tests. Aircraft
without a current latitude and longitude are retained but cannot be ranked or
shown. Records not updated for 120 seconds expire by default; change that with
`--stale-seconds`. Positions expire independently after 60 seconds
(`--position-stale-seconds`), even if identification or altitude messages continue.
Expired positions are removed from ranking, pinned views, lists, and maps.

## Flight metadata and marketed-carrier logos

Airframes is the first external flight provider when `airframes_enabled` is
true and a key is configured. Set `airframes_api_key` in YAML or
`AIRFRAMES_API_KEY` in the environment. The enrichment worker matches all
non-stale SBS aircraft against a shared [Airframes live snapshot](https://api.airframes.io/api/docs/),
including aircraft filtered out of the display or missing a position. Both
front ends use this worker, regardless of the scene or screen state. The
snapshot refreshes on demand at most every 30 seconds during live gathering
and is shared with the selection worker. Airframes uses no local result or
credit budget. Gathering pauses and replay suppress its network requests.
After a refresh timeout, the worker can use the last successful snapshot for
up to five minutes from receipt. Each record must still meet the observation
age limit when matched. Timeouts remain in the service log. A timeout appears
in the enrichment status when the worker no longer has a usable snapshot.

Airframes route matches require the observed Mode S address and callsign.
Without a callsign, a hex match can supply verified type and registration for
the aircraft cache. Active records with a recent observation are eligible.
Airframes saves incomplete routes for the normal short lifetime and can
upgrade an incomplete cached route when it supplies a better one. A complete
unexpired route stays in the cache. Airframes endpoints must match the bundled
airport reference or the permanent airport cache. The same rule applies to
Airframes routes imported from peers. Unknown endpoints are treated as missing
and can trigger paid fallback when eligible. On startup, the cache clears
unverified endpoints from existing Airframes routes while preserving verified
endpoints, flight identity, and timestamps.

Set `flightradar_api_key` in `feederboard.yaml`, `FR24_API_TOKEN` in the
environment, or pass `--flightradar-api-key`. The FR24 lookup uses
Flightradar24's Flight Summary Light endpoint, filtered by the current callsign
over the previous 24 hours, then checks the returned Mode S hex against the
observed aircraft. When available, a verified aircraft-cache registration or an
observed N-number callsign also narrows the query using `registrations`. An explicit
registration supplied by another source takes precedence. The first query uses
`limit=1`; if a successful response has no active flight matching the observed hex,
one retry requests up to 10 records (capped by the remaining result budget), keeping
the same callsign, registration, and time window. HTTP failures and budget denials
do not trigger expansion; with no observed hex there is no expansion.

The carrier, complete commercial flight number (when supplied), codeshare aliases,
identity-selection source, route, aircraft type, and provider flight ID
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
without another flight API lookup when both route endpoints are known. A known type for the current aircraft takes
precedence; otherwise the flight's cached type is displayed. That fallback may be
stale and is never copied into the permanent aircraft cache.

Change `flight_cache_seconds` in YAML, the web configuration editor, or with
`--flight-cache-seconds` to choose another maximum lifetime in seconds. Flight
and airport tables store `updated_at` as Unix seconds,
like the aircraft table. Startup adds missing timestamp columns and initializes
untimestamped rows to the migration time. Existing expiries and timestamps are
preserved. Airport-label normalization leaves the flight timestamp and expiry
as stored. An earlier migration collapsed duplicate flight numbers by latest
expiry and moved verified aircraft identity into the aircraft table.

New entries save the shortest applicable lifetime directly in `expires_at`.
The five-hour cap applies when an endpoint is missing or blank, both endpoints
identify the same airport, or the callsign identifies an aircraft registration
or military flight. Recognized registration patterns cover U.S., Canadian,
Mexican, and German callsigns. Any callsign that matches the provider's aircraft
registration also qualifies. Military recognition uses the U.S. service rules
and the international designators in `core/identity.py`. Flights identified as
NetJets (`EJA`), Flexjet (`LXJ`), Vista America (`VJA`), or Wheels Up (`WUP`) have
a 24-hour cap. A shorter configured `flight_cache_seconds` takes precedence.

Lookups, peer exports, and normal pruning all use the saved `expires_at`.
The runtime applies the policy to new provider results and new peer imports.
Existing SQLite rows keep their expiry. `updated_at` records when metadata was
saved and guards against overwriting a newer row during an early repair. Expired
routes use the same provider and retry policy as other cache misses.

The Airframes pass only calls Airframes. On flights eligible for paid
enrichment, a missing, incomplete, or same-airport Airframes result can trigger
FR24, then FlightAware if FR24 cannot supply a complete route. A result can
replace an incomplete cached route when it improves the available endpoints.
Providers supply whole routes, with no endpoint merging across responses. Paid
fallback follows the scene or selection rules, provider enable flags, and
applicable quota and spending limits. With Airframes disabled or unconfigured,
ordinary lookups use the existing FR24-first policy and call FlightAware only
on an FR24 miss. Airframes enrichment appears in cache-only list/map views
without enabling paid lookups.

The added commercial-identity fields do not invalidate existing cache entries or
trigger replacement lookups. Older entries retain their operating callsign until
their next normal enrichment. Aircraft type may remain stale within the 30-day
flight-cache period; this is intentional. No monthly limit is imposed; existing
hourly/daily settings and provider usage monitoring are unchanged.

### Legacy Jazz cache repair

To repair legacy Jazz (`JZA`) cache entries missing their complete commercial
number, preview with `python3 -m feederboard.backfill --config feederboard.yaml`.
Add `--apply` to make the one-time paid FR24 lookups. Each unexpired, unattempted
entry gets at most one latest-summary request (`limit=1`, previous 24 hours).
Only airline/flight-identity fields change; route, aircraft data, provider leg ID,
and original expiry remain intact. No FlightAware fallback or airport requests
are made. Misses/errors are remembered per cache entry, so rerunning does not
repeat paid attempts. Budget/credit denials consume no flight lookup and remain
eligible for a later manual run. Errors or denials stop the batch. Entries with
no matching recent summary keep their operating callsign until ordinary expiry
or a future explicitly requested repair. The display never runs this backfill
automatically; existing hourly/daily budgets and credit verification still apply.
The command reports flight requests separately from any usage-verification calls.
Flight requests are paced ten seconds apart by default (`--interval-seconds`,
1–60 seconds). An HTTP 429 stops the batch; after at least 60 seconds, explicitly
rerun with `--retry-rate-limited --apply` to include that rejected entry. Other
errors and misses are not retried. This pacing affects only the manual backfill,
not normal display enrichment or monthly allowances.

### Airport reference and provider fallback

Flight providers must supply three- or four-character airport identifiers.
AeroAPI can return a coordinate string for a location without a known airport.
The decoder treats that endpoint as missing and uses another airport-code
field if one is available. Startup clears malformed cached endpoints while
preserving the other airport, flight identity, and existing cache timestamps.

Flight Summary Light supplies four-letter ICAO airport codes. The app converts
them using permanent cached mappings or a bundled public-domain OurAirports
reference covering more than 8,000 airports. Familiar codes such as `DCA`, `JFK`, and `LHR`
and airport names therefore need no paid lookup. Airports outside the reference
still use Flightradar24's Airports Light endpoint and save the returned code and
name permanently in `airport_metadata`. Cached airports never expire. Airports
without an IATA code retain their full ICAO code. Existing `airport_codes` tables are migrated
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
`flightaware_api_key`, `FLIGHTAWARE_API_KEY`, or `--flightaware-api-key`.
Without a successful lookup, the app uses its local unambiguous
parent-carrier mapping and leaves multi-partner operators unchanged unless a
flight-specific translation is cached. Known marketed carriers are used across
single-flight, list, map, and web flight views even when a cached entry lacks a
complete marketed number. Verified complete numbers take precedence:
`RPA1234` with a verified `DAL4567` codeshare uses `4567` (`DL4567` in the list).
With only a cached `DAL` translation, it uses the existing `1234` number under
the Delta brand (`DL1234` in the list), never the `RPA` prefix. This carrier-only
fallback is identified in web diagnostics and is not saved as a verified
marketed flight number. Matching priorities and pins uses the displayed identity
as well as the original callsign and cached codeshares. Multiple plausible
marketed carriers retain the operating identity; a known single-parent rule can
select a matching codeshare. If multiple numbers remain for that parent, only
the carrier is selected. Map and list enrichment remain opt-in.

Jazz is included in the regional codeshare rules, with Air Canada as its default
scheduled-service brand. A verified `AC` flight number takes precedence over
`JZA` operating numbers; verified `QK` charter numbers retain Jazz's identity.
See [Jazz's operations](https://flyjazz.com/en/operations/) for its Air Canada
Express partnership.

## Rotating display scenes

Design for a glance across the room. Keep identities intact, give each number
a stable position and leave missing information blank. Zero is a valid reading.
Keep diagnostic placeholders in tools and logs, separate from the public display.

By default, the display rotates through single flights for 60 seconds, then shows
a 20-second north-up map of all currently tracked aircraft. Dots are colored by advertised carrier, and
simplified Natural Earth coastline and US state outlines are drawn beneath
them. The map is followed by a 20-second list of nearby flights,
five per page. Its `IDENT` column uses the marketed flight number when available, with
a two-character IATA prefix from the bundled reference or a local display alias.
When an airline flight lacks both, the list shows its registration or Mode S hex.
Military callsigns and registration-based identities retain their usual format.
The other columns, `ROUTE`, `NM`, and `KFT`, show the known IATA
route, distance from the configured center in nautical miles, and altitude in
thousands of feet. Each row uses the top-line accent color from that airline's
single-flight display. All views share one carrier selection rule, including
map colors and single-flight logos. Single-flight and list views select the same
number, but format it differently: single-flight view omits the airline prefix
when its displayed logo identifies that carrier and uses large 2× text for up
to four characters, including suffixes. All identifiers use the 5×7 font
at 2× whenever the entire identifier fits. Otherwise the board uses single-pixel
strokes, switching to 3×5 only if regular 5×7 text is still too wide. Without a logo
or service mark the identifier can use the full space left of the arrow,
centered vertically when neither type nor route is available. Telemetry
has four fixed positions with right-aligned values. Each label disappears
with its reading. Without a matching airline logo, the prefix stays
visible; manufacturer/service logos do not conceal the flight's identity. A
known marketed-carrier logo also hides the translated prefix for carrier-only
cache entries. The list keeps its marketed airline prefixes because it has no
per-row logos. These display translations do not refetch or rewrite the cache.

The single-flight aircraft type line uses
[`aircraft_type_labels.json`](../feederboard/core/assets/aircraft_type_labels.json).
`core.presentation.aircraft_type_label()` looks up the complete designator
in a table loaded once per process. Missing types stay blank. Familiar codes
such as `C172` and `A321` pass through, and `B738`, `CRJ9` and `GA7C` display as
`737-800`, `CRJ-900` and `G700`. These are model or family labels. A designator
can include several variants. Keep the raw code in frames, metadata, diagnostics
and manufacturer selection. Only the LED and terminal single-flight renderer
substitutes the label. Nine-character names start at x=43 to leave two dark
columns before a three-digit NM reading. If a wider reading leaves too little
space, try the original designator without clipping. Exact manufacturer
matches precede family prefixes so the Boeing `C17` and Cessna `C172`
remain distinct, as do Gulfstream `GA7C` and Bombardier `GL7T`.

The local [airline list-code table](../feederboard/core/assets/airline_list_codes.json)
maps less intuitive IATA prefixes to custom two-letter labels: Southwest
`WN` → `SW`, JetBlue `B6` → `JB`, Frontier `F9` → `FR`, Spirit `NK` → `SP`,
Lufthansa `LH` → `LU`, Virgin Atlantic `VS` → `VA`, and Jazz `QK` → `JZ`.
Other IATA codes appear as assigned, including alphanumeric codes such as
Allegiant's `G4`. The [offline airline reference](../feederboard/core/assets/airline_iata_codes.json)
adds coverage for operators outside the built-in branding table. See the
[asset sources and update instructions](../feederboard/core/assets/README.md#airline-designators).
To add a local alias, edit the list-code table and restart. Keys can be IATA
codes or three-letter ICAO designators. An ICAO alias takes precedence over an
IATA alias, and can supply a label for an operator with no IATA designator.
Aliases can coincide with official IATA codes outside the built-in branding
table. Shared `core.presentation.list_flight_ident()`
applies this table to LED list text and touchscreen flight labels, including the
selected-flight panel. Airline logos/colors, LED single-flight formatting, LED
control-panel diagnostics, and cached/provider identities retain their normal
behavior. Pins and priorities
accept both list labels and official IATA/ICAO identities. Flight-number digits
and suffixes are never changed by this table.
LED routes use whole airport labels. A single known endpoint reads `DCA→`
or `→JFK`, a return reads `DCA↩`, and no endpoints leave a blank. For pairs
wider than seven characters the list shows only the three-character endpoint
with its direction, or a blank if neither fits. Single view has room for both
four-character codes. List identifiers use the normal font through seven
characters, compact text through ten, then fall back to registration or hex.
Right-aligned NM and KFT readings sit beneath cool white headers. Before
scheduled dimming, primary text peaks at 255, telemetry at 204 and list
headers at 230. Single-flight accents and ordinary list rows with a nonzero
peak below 217 scale proportionally to that level. Friend and priority
highlights, logo artwork and the map retain their own colors.
The table only reads cached metadata; it never starts a paid API
lookup by default. Set `list_api_lookups` to `true` to resolve uncached or incomplete-route flight
metadata for the current and following list pages. Set `map_api_lookups` to
`true` to enrich up to `closest_count` eligible aircraft within the current map
viewport through the same bounded queue. Both flags default to `false`; cached
metadata is always reused. All API enrichment runs on a
background worker: single-flight and list views render cached data immediately,
then redraw as results arrive. During each single-flight dwell it queues the next
rotation candidate; during each list page it queues the following five rows.
Each uncached aircraft/callsign prepared for display may require a paid lookup.
Routes follow the [flight cache lifetime rules](#flight-metadata-and-marketed-carrier-logos).
Uncached lookups retry temporary failures with exponential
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
range/zoom with `map_radius_miles` and `map_zoom_levels`. Set
`map_background_brightness: 100` in YAML to adjust state boundaries and
coastlines: `100` keeps the current appearance, `0` hides them, and `1000`
is ten times brighter. Aircraft, airports, and the location marker are unaffected.
This setting has no CLI flag; other settings have corresponding CLI options. Legacy `overview_*` names and
`dwell_seconds` load as aliases; saving uses the new names. The old map interval
value becomes the single-phase duration. Both supplied configuration files use
the new names. Legacy `list_page_seconds` converts to a page count by dividing
the list duration by that interval and rounding up (at least one page).

At each single-flight dwell boundary the LED board ranks locally cached
candidates after applying the usual filters. Friends and priorities keep
their order, and an explicit pin bypasses rotation. Among ordinary flights
a callsign, passenger number or registration takes precedence over a bare
hex ID. Bare hex IDs rotate only if there are no better candidates.
For ranking only, each of a logo or service mark, a type, an origin and a
destination reduces distance by 5%, at most 20% in total. The panel always
shows real distance. Stop reading the cache when more distant flights cannot
make the top `closest_count`. Prefetch uses the next candidate from that
ranking while it remains eligible. Ranking itself makes no provider calls.

At the start of list mode, friends and priorities lead, followed by flights
with a displayable list identifier in distance order. Hex-only rows fill spare
slots. Apply the page cap after preferring identified flights. Surviving
flights retain their order within each group for the display interval.
Stale or filtered flights are removed before paging, and vacancies use the
same preference for identified flights.
Callsign, altitude, distance, and metadata continue to refresh as ADS-B and
background enrichment updates arrive. The last page overlaps preceding rows
when needed so every page has five distinct flights whenever at least five are
eligible; fewer than five flights occupy a single shorter page. Page timing
adjusts to the live page count without extending the list phase, showing at
most `list_page_count` pages. Reconciliation only reads local tracking/cache data.

Major U.S. commercial airports appear as single full-intensity white pixels when
the effective map radius is greater than 60 miles. At 60 miles or less, those
pixels are replaced by subdued runway layouts. Runway centerlines use their real
positions and orientations but are rendered at 1.6× geographic length for
visibility on the LED matrix. The airport and runway data is stored in
`feederboard/core/assets/major_airport_runways.json`, so this layer does not make API
requests.

Map dots use the same airline accent chosen for list rows. Before age fading, each color is scaled
without changing its hue until its brightest RGB channel reaches full intensity.

| ICAO | Airline | Map RGB | Appearance |
| --- | --- | --- | --- |
| `AAL` | American Airlines | `(255, 47, 61)` | Red |
| `DAL` | Delta Air Lines | `(155, 110, 255)` | Blue-violet |
| `UAL` | United Airlines | `(24, 24, 255)` | Logo blue |
| `SWA` | Southwest Airlines | `(255, 195, 0)` | Gold |
| `ASA` | Alaska Airlines | `(0, 255, 231)` | Turquoise |
| `JBU` | JetBlue | `(99, 185, 255)` | Light blue |
| `FFT` | Frontier Airlines | `(165, 255, 96)` | Light green |
| `NKS` | Spirit Airlines | `(255, 216, 0)` | Yellow |
| `FDX` | FedEx | `(255, 95, 30)` | Orange |
| `UPS` | UPS | `(255, 197, 65)` | Amber |
| `GTI` | Atlas Air | `(255, 195, 38)` | Gold |
| `CKS` | Kalitta Air | `(255, 255, 255)` | White |

Display colors are generally chosen separately from dark logo/background brand colors for
LED readability. United uses the bundled logo's dominant background blue,
RGB `(20, 20, 210)`, for its primary and accent colors. British Airways, Air France, Lufthansa, Air Canada, KLM, and
Virgin Atlantic also have explicit airline identities and distinct display
colors. Override row, stripe, arrow, and map-dot colors locally without modifying
brand logos; map dots still scale their brightest channel to full intensity.
Airport overrides accept ICAO or IATA keys and literal three/four-character
labels, apply to cached endpoints too, and never overwrite permanent cache data:

```yaml
airport_overrides:
  KDCA: DCA
airline_color_overrides:
  DAL:
  - 230
  - 55
  - 80
```

The web form accepts JSON objects for both overrides. CLI equivalents are
`--airport-overrides '{"KDCA":"DCA"}'` and
`--airline-color-overrides '{"DAL":[230,55,80]}'`.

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

Panel mode uses the Python bindings from
[hzeller/rpi-rgb-led-matrix](https://github.com/hzeller/rpi-rgb-led-matrix), not
PioMatter/Blinka. The dependency is pinned to upstream commit
`14464b3ad8974665f75a3c82355cf872311fec21`, which includes Raspberry Pi 5 support.
Install its native build prerequisites and optional dependencies on the Pi:

```sh
sudo apt-get install git build-essential cmake python3-dev python3-venv
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-panel.txt
.venv/bin/python -m feederboard --display panel
```

The bindings compile from source using upstream's isolated CMake/Cython build.
`pip install '.[panel]'` installs the same pinned driver; `requirements-panel.txt`
additionally constrains Pillow. No NumPy, Blinka, or PioMatter packages are needed.
Existing installations may leave those packages installed to allow switching
back to the original branch; this app no longer imports them.

The default wiring remains two 64×64 panels daisy-chained horizontally from the
first output of the Adafruit Triple LED Matrix Bonnet: `rows=64`, `cols=64`,
`chain_length=2`, `parallel=1`, direct ABCDE addressing, and normal orientation.
This board uses the driver's `regular` GPIO mapping, **not** `adafruit-hat` (which
is for the single-panel HAT/Bonnet). The tested channel order with this driver
is `RGB`; carrying over PioMatter's BGR correction swaps red and blue. See
[Adafruit's mapping guidance](https://learn.adafruit.com/adafruit-triple-led-matrix-bonnet-for-raspberry-pi-with-hub75/testing-install).

Rendered frames are bulk-copied through Pillow into an offscreen canvas and
presented with `SwapOnVSync`; the returned canvas is reused for the next frame.
The native driver continuously scans the LEDs independently of the app's scene
update rate. Brightness/night schedules remain in the shared renderer, so driver
brightness stays at 100% and dimming is not applied twice. Shutdown blanks both
buffers directly and releases the matrix, whose destructor stops the refresh
thread, sends a final blank frame, and releases GPIO. Shutdown skips a final
VSync swap because a stalled refresh thread cannot complete it. Mode or
LED-setting changes close the old adapter before creating a new one. Other
settings reuse it.

LED options work in YAML, CLI, and the web configuration editor:

| Setting | Default | Purpose |
| --- | --- | --- |
| `led_hardware_mapping` | `"regular"` | GPIO layout: `regular`, `adafruit-hat`, `adafruit-hat-pwm`, or `classic`. |
| `led_rgb_sequence` | `"RGB"` | Any permutation of `RGB`; corrects physical channel order. |
| `led_gpio_slowdown` | `2` | GPIO timing adjustment, 0–60; tune for the Pi/panel combination. |
| `led_pwm_bits` | `10` | Color depth, 1–11; lower values can improve scan rate. |
| `led_pwm_dither_bits` | `2` | Temporal dithering, 0–2; not equivalent to PioMatter's temporal-plane count. |
| `led_rp1_pio` | `true` | Pi 5: PIO by default; `false` selects the RIO backend. |
| `led_show_refresh_rate` | `false` | Print the native driver's measured scan rate for tuning. |

For example, measure scan rate while experimenting with color depth:

```sh
.venv/bin/python -m feederboard --display panel --led-show-refresh-rate --led-pwm-bits 8
```

PIO is the app's default on Pi 5 and uses less CPU; RIO favors speed. Use
`--no-led-rp1-pio` (or `led_rp1_pio: false` in YAML) to opt into RIO. Actual refresh rate and visual
quality must be tested on the installed panels; these defaults are a starting
point, not a measured refresh-rate guarantee. Upstream documents the Pi 5
backends and tuning in its [README](https://github.com/hzeller/rpi-rgb-led-matrix).

#### GPIO access for RIO

RIO needs read and write access to `/dev/gpiomem0`. On Raspberry Pi OS, check
that the service user belongs to `gpio` and that the device is writable by
that group. A local `/etc/udev/rules.d/99-com.rules` can shadow the packaged
rule that normally grants access. If the device is root-only, install the
Feederboard rule from the repository root:

```sh
sudo install -m 0644 systemd/99-feederboard-rio.rules /etc/udev/rules.d/99-feederboard-rio.rules
sudo udevadm control --reload
sudo udevadm trigger --action=add --subsystem-match=gpiomem0 --sysname-match=gpiomem0 --settle
```

The rule can stay installed while PIO is active. Select the backend in
`feederboard.yaml` and restart the service to apply the selection.

#### Pi 5 restarts with PIO DMA errors

On the Raspberry Pi 5 with kernel `6.18.50+rpt-rpi-v8-rt`, stopping the PIO
display could leave its DMA channel stuck. The kernel journal reported
`dma2chan0 failed to stop`, `is non-idle`, and `DMA bounce interrupted`. The
replacement process stalled in the panel driver until systemd killed it on
the next stop. A five-second delay after stopping reproduced the same failure.
Raspberry Pi tracks the failure in [issue #7642](https://github.com/raspberrypi/linux/issues/7642)
and added DMA channel abort support in [PR #7654](https://github.com/raspberrypi/linux/pull/7654).

Keep `led_rp1_pio: true` for panels that flicker with RIO. If affected, install
a Raspberry Pi OS kernel containing the fix and reboot. On the Pi that uses
the real-time kernel package `linux-image-rpi-v8-rt`, the `6.18.60` package is
newer than the fix's first firmware build (`6.18.54`). After boot, check
`uname -r`, then verify two service restarts by looking for fresh panel frames
in `feederboard-status.json` and no new DMA errors in the kernel journal. A
service can be active while still stalled in the panel driver.

Verified on this Pi with `6.18.60+rpt-rpi-v8-rt` and PIO enabled. Two
consecutive manual restarts stopped cleanly, rendered new frames, and logged
no new DMA errors. The service used its standard unit without a stop delay.

Do not run two panel processes at once: stop the existing service before running
diagnostics or a second instance. Hardware access permissions and real-time
scheduling requirements differ from PioMatter. Keep the service under an
unprivileged user with access to the panel devices.
If initialization reports insufficient permissions, check upstream's setup notes
and device permissions before restarting it. An interactive `sudo` invocation
may be needed on some systems, but **Feederboard retains the launching user's
privileges** (`drop_privileges=False`) to keep cache/config access intact. Thus
launching the full app as root also runs its web/API/file operations as root;
prefer a suitably configured unprivileged service account.

To persist the mode, add `display: panel` to `feederboard.yaml`.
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
.venv/bin/python -m feederboard.panel_color_test --config feederboard.yaml --led-show-refresh-rate
```

It shows the labeled `RED`, `BLUE`, and `GREEN` channel swatches, followed by
full-screen, full-intensity red, blue, green, and white. Each scene remains on
the panels for five seconds. The labels describe the framebuffer channel being
energized, so a `RED` section that physically appears blue means the red and
blue channels are swapped. The panels clear after the sequence or on Ctrl+C.
The diagnostic reads the same LED settings as the app, including CLI overrides;
it does not start the receiver, web server, or API workers. Its swatches remain
full-intensity regardless of configured brightness/night schedules.

## Airline-logo assets

The complete `Jxck-S/airline-logos` repository is vendored in
`feederboard/core/assets/airline-logos/`. The renderer uses all ICAO-named PNGs in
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

All options below work in YAML (underscores) and on the command line (hyphens).
CLI values override YAML; empty API-key placeholders preserve environment keys.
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
| `pin` | `""` | Operating callsign, cached commercial/codeshare number, or Mode S hex to hold in flight view while fresh and eligible. Missing targets resume normal selection. |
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
YAML file edits take effect on the next launch; web configuration saves apply immediately.

```sh
python3 -m feederboard --brightness 70 --night-enabled --night-brightness 15
python3 -m feederboard --airborne-only --max-distance-nm 40 --min-altitude-ft 1000
python3 -m feederboard --pin AAL123
python3 -m feederboard --scene map --map-radius-miles 60
```

## Health, diagnostics, and result budgets

The feed indicator is hidden when connected with recent valid messages.
Otherwise, a single pixel at the upper-right corner is amber for a connected feed
with no recent valid messages, or red for a disconnected feed. A separate magenta
indicator marks the latest enrichment error or exhausted result budget. The
LED renderer uses one pixel for timeouts, connection failures, HTTP rate limits,
and retryable server errors. Authentication failures, exhausted budgets, and
other errors use a 2×2 marker. Empty flight screens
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
python3 -m feederboard --log-level DEBUG
```

The report includes status age, feed connection/message counters, malformed
records, visible/tracked counts, worker errors, cache hits, provider fallback
attempts, and today's result/request/success/error/denial totals by provider and endpoint.
The final status marks a normal shutdown as stopped. Logs go to stderr.

`DEBUG` logging records the sanitized startup configuration, effective screen
and gathering state, receiver connection attempts, every scene that is actually
submitted to the display, and a 30-second health heartbeat. The runtime status
file also includes a `display` section with the active backend, render count,
lit-pixel count, and brightness. This makes an intentional blank screen
(schedule/controls/brightness) distinguishable from a receiver, renderer, or
panel-driver problem. If terminal mode is launched without a TTY (for example,
under systemd), its ANSI frames are written to the journal rather than a visible
terminal; use panel mode for the physical matrix.

`api_hourly_limit` and `api_daily_limit` budget **returned FR24 and FlightAware
results, including airport conversion**, rather than HTTP calls. Defaults are `0`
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
Explicit touchscreen selections have the conditional quota-bypass exception
documented under [touch-selected flight details](#touch-selected-flight-details).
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

### FlightAware USD spending limits

When FlightAware is enabled with an API key and gathering is on, the background
worker queries `/account/usage` at startup and periodically, even with no flights
or when paid calls are blocked. It asks for `all_keys=true` for both the current
UTC calendar day and UTC calendar month, using gross `total_cost` in USD (not
discounts, free-credit deductions, or the local result count).
Startup reuses a fresh persisted report for the same periods when one is available.

| Setting | Default | Meaning |
| --- | --- | --- |
| `flightaware_daily_limit_usd` | `1.0` | Daily spending ceiling; zero blocks paid calls. |
| `flightaware_monthly_limit_usd` | `9.5` | Monthly spending ceiling, independent of daily headroom; zero blocks paid calls. |
| `flightaware_usage_check_seconds` | `600` | Check interval, 60–3600 seconds. |
| `flightaware_request_cost_usd` | `0.005` | Cost allowance reserved before each one-page `/flights/{ident}` request. Adjust upward if provider pricing changes. |

These settings work in YAML, the web editor, and equivalent CLI flags such as
`--flightaware-monthly-limit-usd 9.5`. No new monthly limit is added to FR24.
FlightAware currently lists `/account/usage` as free and `/flights/{ident}` as
$0.005 per result set; requests explicitly use `max_pages=1` and do not follow
pagination. See [FlightAware pricing](https://www.flightaware.com/commercial/aeroapi/).

Account usage is delayed by about ten minutes, according to
[FlightAware's usage notes](https://support.flightaware.com/hc/en-us/articles/32551385660055-How-Do-I-Check-My-API-Usage).
Before every paid call, the app atomically checks both ceilings against the
reported costs **plus** locally reserved calls since ten minutes before that
report. It reserves the next call's full configured allowance before sending it.
This deliberately may double-count recent calls; it is safer than relying only
on delayed account snapshots. Errors/timeouts keep their allowances because the
provider may still bill the request. No USD allowance is consumed when an
existing result budget or gathering pause prevents a request from being sent.

Checks and reservations persist in SQLite across workers, restarts, and
configuration changes. Reports are separated by hashed credentials; recent
local reservations are shared, so switching keys does not reset that protection.
Missing, stale, malformed, failed, or incomplete verification blocks FlightAware
paid calls until both periods can be verified. Period rollover requires fresh
reports. Usage checks bypass local result/credit limits so they can recover after
a limit is hit; disabled FlightAware, gathering-off, and replay make no checks.
The web panel and runtime status expose reported/guarded costs, limits, check
times, and blocking reasons. FR24, SBS reception, and cached flights remain usable.
Reaching a FlightAware spending limit is a normal pause and does not trigger the
on-screen API-error indicator. The spend status still shows the reason; actual
usage-verification, authentication, and network failures continue to report errors.

This is an app-side spending guard, not a provider-enforced billing cap. It
cannot stop other applications from spending on the account, guarantee the
provider's reporting delay, control subscription minimums/taxes, or compensate
for an incorrect request-cost allowance. For a strict account-wide billing
guarantee, also use any available provider-side spending controls. Usage reports
exclude subscription minimums; this guard limits API usage cost, not the final bill.


The cache migrates automatically. Old callsign-only flight entries are discarded
because they cannot identify the current aircraft. Existing aircraft rows are
retained but marked unverified until relearned; airport names and codes are
preserved. Airport-label normalization no longer extends a flight's expiry.

## Offline replay

Replay never connects to the receiver and disables aircraft metadata
providers and peer sharing, even when keys are configured. The browser
map may still fetch visible tiles. Use `--scene list` for an offline demo.
To isolate the cache and status files, run

```sh
python3 -m feederboard --config feederboard.example.yaml --display terminal \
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

The package installs `feederboard`, `feederboard-screen`,
`feederboard-panel-test` and `feederboard-sync`. Wheels include map and logo
assets. Initialize the logo submodule before building. CI runs the suite
on Python 3.11, 3.12, and 3.13, checks installed assets,
and exercises offline replay. Panel-driver calls are mocked in automated tests.

`requirements-panel.txt` uses `constraints-panel.txt`, which records the versions
from the existing Raspberry Pi virtual environment, including transitive hardware
dependencies. Use these together for panel installs. Updating constraints requires
rerunning the suite and the physical panel color test; software tests cannot
verify wiring, brightness, or driver timing on real hardware.

Code responsibilities:

- `core/`: shared tracking, geometry, filtering, airline/airport identities,
  enrichment, API budgets, SQLite persistence, configuration and controls.
- `core/runtime.py`: `FlightTrackingSession`, the UI-independent worker lifecycle
  and cached flight query API.
- `core/assets/`: shared airport/geographic references and original logo assets.
- `led/`: 128×64 canvas, frame models, scene rotation, paging, LED-specific label
  formatting, terminal/panel adapters, brightness policy and browser controls.
- `led/app.py`: LED application composition and scene-specific enrichment policy.
- `core/backfill.py`: explicit, one-time FR24 repair of legacy Jazz flight identities.

### Building another front end

The distribution includes `feederboard.core`, `feederboard.led`, and
`feederboard.screen`. The core has no dependency on the LED package, `rgbmatrix`,
Pillow, or a UI toolkit. The existing `feederboard` and `feederboard-panel-test`
commands and `python -m feederboard` still launch the LED front end. You can also
run it explicitly with `python -m feederboard.led`. The old backfill and panel-test
module commands remain available as compatibility entry points; Python imports
of implementation modules now use their `core` or `led` paths.

A front end creates a tracking session on its own owner thread:

```python
from feederboard.core import AppConfig, FlightTrackingSession, load_config

config = AppConfig(**load_config("feederboard.yaml"))
with FlightTrackingSession(config) as tracking:
    generation = tracking.tracker.generation()
    while True:  # Replace with the front end's shutdown/event loop.
        tracking.poll()
        flights = tracking.flights()  # Fresh, filtered, priority-first snapshots.
        for flight in flights:
            print(flight.aircraft.label, flight.distance_nm, flight.bearing_deg)
        # Optional: tracking.enrich([flight.aircraft for flight in flights])
        # Enrichment can incur API charges and is bounded by shared budgets.
        generation = tracking.wait_for_change(generation, timeout=0.5)
```

`TrackedFlight` includes an aircraft snapshot, cached metadata, distance in
nautical miles, bearing clockwise from true north, and priority status. Metadata
queries use cached/fallback airline identities and permanent aircraft details;
only explicit `enrich()` queues external lookups. The session owns SBS/replay,
tracking, enrichment, feed reconnect policy and cleanup. `poll()` drains completed
lookups and checks feed recovery; `snapshot()` reports feed/worker health and
API usage. Rendering, touch input, selection dwell, map viewports and pagination
belong to each front end. The full-screen browser frontend is described below.

Pass a shared `ControlState` to a session for runtime controls. Screen changes do
not interrupt collection. If `needs_restart()` becomes true after configuration
or gathering changes, close the session and create another from
`control.settings()`. Use `shutdown` to inhibit new requests during shutdown.
Exit the context to stop and join workers and close database connections,
including when rendering raises an exception. The LED app follows this lifecycle;
its web server remains part of the LED front end.

All front ends can read the existing flat YAML file and use the same
`cache_database_file`; no cache schema migration is required by this
refactor. Keep frontend settings in that shared configuration even when a front
end does not use them. Shared SQLite caches, API result counters and spending
reservations coordinate through the database. Original assets live in one place;
front ends can reuse those with suitable resolution, or provide their own.

Separate processes have independent live trackers, enrichment queues, runtime
control overrides and configuration revisions. Sharing a cache does not make
them one tracking service or eliminate every duplicate API request. A YAML save
is atomic but does not notify other processes to reload, and concurrent saves
can overwrite one another; use one configuration editor and restart/reload the
other process after edits. Give each process a different `status_file` and,
if applicable, web port. A later daemon/IPC layer could share a single live
tracking session without changing the tracking/rendering boundary.

## Full-screen flight board

`python -m feederboard.screen` / `feederboard-screen` runs a loopback-only HTTP
server on `screen_port` (8081). The browser assets are bundled with the package;
there are no external fonts, JavaScript dependencies, or runtime city-data
requests. The map basemap uses online raster tiles with a separate local cache. `feederboard.screen` imports core directly and never imports LED
rendering. It is intended for landscape displays near 16:10 / 16:9 and was
initially targeted at 1920×1200. The development Pi reports a 1200×1920 DSI panel
with a 90-degree compositor transform, yielding a 1920×1200 desktop.

The main thread owns `FlightTrackingSession`, drains metadata updates, and
publishes immutable JSON bytes twice per second. HTTP threads only read those
bytes; tracking SQLite/session access stays on the owner thread. `/`, `/api/board`,
`/map.js`, `/detail.js`, `/detail.css`, `/settings.js`, `/settings.css`, bundled
`/logos/ICAO.png`, and validated `/tiles/z/x/y.png` paths are served without arbitrary
file access. `/api/settings` supports allowlisted configuration edits through shared
core validation and persistence. The Wi-Fi menu uses separate loopback endpoints
to manage the Pi's NetworkManager connections. A token-protected same-origin `POST /api/selection` enqueues explicit
selected-flight refreshes; HTTP threads never call the tracking session. Logo
paths accept exactly three uppercase ICAO letters and reject
symlinks escaping the bundled logo directory. Tile HTTP workers use a separate locked cache.
The existing receiver/location/filter/priority/cache settings are reused. Screen
and gathering schedules remain effective; collection follows core session
restart semantics. The shared `scene` selects automatic map/list rotation or
fixed `map` / `list`. The LED-only `single` value falls back to automatic rotation;
the touch-selected detail panel is independent of the rotation mode. LED brightness, web control, and pin
settings do not select the browser scene.
It does not write the LED status file or start the LED control server.

Provider enable flags and all result/spending limits pass unchanged into
`FlightTrackingSession`; core owns provider fallback, usage maintenance, shared
SQLite reservations, cache lifetime, partial-route refreshes, retries, and request
deduplication. The screen queues background enrichment in list mode when
`list_api_lookups` is true, using eligible flights in priority/nearest order
(including later list pages). Map mode uses `map_api_lookups`, bounding candidates
to the current effective radius in statute miles and `closest_count`. This is a
radius bound, not a viewport rectangle; some candidates can lie beyond the
viewport's shorter vertical extent. Core's 128-entry queue bounds pending work.
Fresh snapshots reconcile candidates before submission. Screen-off, gathering-off,
replay, and disabled phases do not submit requests. Replay also retains core's
provider-disable policy. Cached data renders immediately and updates after
background results arrive, without blocking the browser. Cached routes,
passenger-facing marketed identities, and permanent aircraft details remain available. The touchscreen list and selected-flight panel use the same custom airline
abbreviations as the LED list via `core.presentation.list_flight_ident()`. The
formatter and mapping table live entirely in core; no browser translation table
is maintained. In the browser list and swipe previews, ordinary hex-only
rows move to the end. All other rows retain core's priority and distance order.
The map snapshot and enrichment queue keep their original order.
City labels come from the bundled OurAirports municipality field; airport names
come from the existing reference. Missing city names fall back to airport names;
unmapped endpoints show their known code. Missing endpoints and readings
leave empty list cells. The detail panel removes absent endpoints, metric
labels and units, duplicate registrations and empty sections. A lone endpoint
retains its From or To label. Airline subtitles require a recognized name.
No city is guessed from airport-name text.

The browser polls once per second. Page capacity follows available viewport
height with 82-pixel rows on wide displays (72/64 pixels on narrower viewports),
12-pixel bottom padding, and 8 pixels above the page indicator, with `screen_page_seconds` (12 by default,
1–300 allowed) per page in both fixed and automatic modes. A page keeps its aircraft identities stable until its
boundary while live values update. Horizontal swipes on the list advance left
to the next page or right to the previous page, wrapping at either end. Rows
follow horizontal finger movement directly and reveal an adjacent-page preview
inside a clipped list viewport; headings, footer, and flight details stay fixed.
Release completes the slide with a 220 ms ease, or returns to the original page
for an insufficient/canceled swipe. Reduced-motion preferences disable the
settling transition. Preview rows are inert and hidden from accessibility APIs.
The outgoing rows stay stable during settling, then the latest live data renders
on completion. Mode changes, resizing, and stale snapshots cancel the motion.
Swipes reset the page deadline to a full `screen_page_seconds` interval; automatic
paging then continues once the 60-second interaction hold expires. The carousel
phase timer is independent of paging but shares the interaction hold. Automatic page changes wait during
a list gesture and its settling animation so the swipe cannot skip a page. Swipes preserve the selected
flight and never act as row taps. Flight-number text uses the map color supplied
by core, including priority rows; the priority border remains amber.
Departed or stale aircraft are removed
immediately; ordering and newly arriving aircraft take effect at the next
boundary. The footer shows only the page indicator, without branding or sorting
explanations. Receiver disconnection and quiet feeds have explicit status labels.
After five seconds without a fresh local snapshot, the browser clears the old
flight rows and reports unavailable data, retrying automatically. Screen-off
schedules blank the board while collection can continue.

Every non-configuration touch pauses automatic modes and list pages until 60
seconds after the latest touch activity. Taps on aircraft/rows, empty space,
the detail panel and its close button, list swipes, map drags and pinches all
count. Pointer-down and pointer-up send authenticated `POST /api/interaction`
with an empty JSON object. Active pointer movement extends the browser hold
immediately and sends at most one backend update per second. Configuration menu,
overlay and keyboard input neither start nor extend a hold, including the events
that open/close the overlay. An existing hold can expire while configuration is
open. Manual paging and map manipulation, telemetry, selection refreshes, stale
cleanup and schedule blanking retain their existing behavior.

The browser uses a monotonic deadline and retains the displayed scene during
the hold, covering backend request/polling latency. Automatic paging is gated
on the same deadline; an overdue page advances on the next render after expiry.
`BoardServer` coalesces interaction times into one locked value. The tracking
owner drains it and calls `ScreenRotation.pause()`; HTTP threads never access
tracking or SQLite. Rotation shifts its epoch by only the actual held interval,
then resumes the remaining phase time without skipping configured zoom visits.
The pause survives in-process tracking-session restarts, but a process restart
clears it. No provider work is triggered by the pause endpoint. HTTP tests check
Host/origin/token validation and bounded coalescing; browser and rotation tests
check resumption, repeated touches, manual gestures and configuration exemptions.

Two-finger horizontal swipes navigate modes, left forward and right backward,
from the map, list or selected-flight panel. Both fingers must travel at least
80 CSS pixels in the same horizontal direction and at least 1.5 times their
vertical travel. Separating/closing the fingers by more than 20% (with a 24-pixel
minimum tolerance) classifies the gesture as a pinch for its entire lifetime.
Sampling on animation frames coalesces the two pointer updates so parallel
movement does not appear to be a momentary pinch. Short, vertical, canceled,
three-finger and configuration gestures never select a new mode. Both pointers
are consumed through release, preventing row selection or one-finger paging.
Existing map pinch zoom still receives its pointer updates; changing modes
cancels its active gesture when the swipe finishes. No aircraft lookup is
requested by a mode swipe, and the selected-flight panel follows the new view.

`POST /api/mode` accepts only a map/list target and a ±1 direction under the same
Host/origin/token checks. A 16-command queue preserves request order with
monotonic IDs. The tracking owner applies `ScreenRotation.choose()`, publishes
the last applied ID in `scene.manual_request_id`, and starts the chosen phase at
its beginning under the 60-second interaction hold. The browser adopts the new
scene only after its request ID is acknowledged in a snapshot; stale responses
cannot overwrite a newer request, and pending acknowledgments time out after
five seconds. Manual map visits advance/reverse the configured zoom cycle and
reset manual map zoom/pan through the usual scene transition. Zero-duration
views remain disabled. A fixed `scene: map/list` setting can be overridden during
the interaction hold and resumes afterward; swipes do not rewrite YAML. Tests
cover forward/backward rotation, cycle wrapping, fixed/disabled views, bounded
authenticated HTTP commands and browser gesture arbitration.

Mode transitions follow the mean horizontal finger displacement once both
fingers travel more than 16 CSS pixels in parallel. The actual source scene slides
with an inert neighboring scene beside it; the selected-flight panel and menu
remain fixed. `ScreenRotation.neighbors()` uses copies of the rotation state to
provide forward/backward destinations, including their correct map zoom, in
each snapshot. Previewing does not change the backend phase or pause deadline.
The browser isolates preview IDs/styles inside a shadow root, copies map canvas
pixels and cached tile nodes, and fills list previews from the current flight
snapshot at page one. Map previews fetch only the tiles needed for that view.

Release uses the same 220 ms easing as list paging. A committed slide finishes
only once both its animation and backend mode acknowledgment are ready, avoiding
a flash of the old scene. Short/canceled swipes slide back. Failed/timed-out mode
requests also return to the source. Pinching, configuration, stale data, viewport
changes and schedule blanking remove previews and restore transforms. Reduced
motion disables the settling transition while retaining direct finger tracking.
Chromium tests check preview contents, finger distance, fixed detail-panel
position, commit/snap-back cleanup and existing pinch behavior.

### Touchscreen configuration

An invisible 112×56 CSS-pixel button at the top center reveals a menu icon on
the first tap. The second tap opens configuration; the icon hides again after
eight seconds if unused. Keyboard focus also reveals the entry point. The modal
overlay lives outside the rendered scenes and above the selected-flight panel.
Background polling and telemetry continue while it is open. Map/list rotation
and paging continue unless a prior flight-screen touch hold is still active;
configuration input itself does not pause them. Background elements become inert; pointer, click and key handlers
exclude configuration events, including the final event that closes the overlay.
Opening configuration cancels any in-progress list/map gesture without clearing
the selected flight. Edits and the active category survive scene changes.

`screen/settings.py` defines a credential-free allowlist grouped into display,
map, timing, observer location and flight filters. It excludes API, receiver,
network listener, file-path and LED hardware settings. GET `/api/settings` returns
only these values, form descriptors, a revision and a process-instance identifier.
POST requires the existing loopback Host, same-origin and token checks, a bounded
16 KiB JSON object, and an allowlisted partial patch. A stale revision or prior
server instance returns 409. The process identifier also prevents a tab loaded
before a backend restart from overwriting newer settings at revision zero.
No credentials are sent to this form. A failed write leaves saved and active
settings unchanged; validation errors keep the user's draft visible.

Both front ends use `core.control.ControlState.update_config()` for strict
`AppConfig` validation and atomic, owner-only, comment-preserving YAML saves.
The screen keeps one ControlState across tracking sessions and rereads its
configuration/revision for every restart. Successful saves restart tracking
workers in-process, preserving observation totals and the rotation epoch;
tracked aircraft rebuild from the feed. The configuration overlay stays open
and reports success. No systemd/browser restart is needed for these settings.
The loopback port and tile-cache resources stay fixed for the process lifetime
and cannot be edited in this overlay.

Text/number fields open a bundled touch keyboard: coordinates and numbers use
a numeric pad, times include a colon, zoom lists include a comma, and priority
flights use letters/digits. Hardware keyboard editing also works. Save submits
only changed values; Reload discards the draft and fetches current values.
Closing discards remaining edits. Escape hides the keyboard first, then closes
the overlay. Focus stays within the dialog while it is open. The menu remains
accessible while the scheduled display is blank so local configuration can be
recovered without a keyboard. Browser tests use temporary YAML and local fixture
tiles to check two-tap entry, keyboard editing, save/error/reload, touch isolation,
scene/paging continuity and viewport fit without provider requests.

### GPS and Ultrafeeder

The screen's **Location** category saves the source and the manual latitude and
longitude in YAML. `screen_location_source: gps` reads GPSD on
`127.0.0.1:2947` in a background thread. It accepts valid two- or
three-dimensional fixes and falls back to the saved coordinates after 12 seconds
without a fix. It uses the effective location for the map, distance, bearing,
and nearby-flight ranking. Small GPS movement within 10 metres of the current
position keeps the existing map centre. Live fixes stay out of YAML.
The screen leaves GPSD on loopback and works with hotplug when GPSD manages the
attached device.

To share the effective coordinates with Ultrafeeder on the same host, create a
dedicated location directory owned by the screen service user. In Feederboard
YAML, set `screen_receiver_location_file` to the absolute path of
`location.json` inside it. The screen atomically publishes a position report to
that file when the location changes. Configure the Ultrafeeder service with
read-only mounts for the location directory and the bundled relay:

```yaml
environment:
  READSB_EXTRA_ARGS: "--net-connector 127.0.0.1,2948,gpsd_in"
volumes:
  - /path/to/location:/receiver-location:ro
  - /path/to/feederboard/scripts/ultrafeeder-location:/etc/services.d/receiver-location:ro
```

Append the connector if `READSB_EXTRA_ARGS` already contains other options.
Keep `READSB_LAT` and `READSB_LON` as the decoder's startup location before
the first shared report. Restart the screen service after setting the path and
recreate the Ultrafeeder container after changing Compose. Subsequent edits in
the Location menu apply to both without a container restart. Ultrafeeder
continues to decode with the last shared coordinates while the screen backend
is down. The relay listens on container loopback and the mount exposes only the
location report. See the [readsb connector reference](https://github.com/wiedehopf/readsb/blob/dev/help.h).

### Wi-Fi setup

The touchscreen Wi-Fi menu uses NetworkManager and the distribution's
`python3-dbus` package. On Raspberry Pi OS with NetworkManager already enabled,
install the Python binding if needed:

```sh
sudo apt install python3-dbus
```

When running `feederboard-screen.service`, install the optional Polkit rule from
the checkout with administrator privileges:

```sh
sudo install -o root -g root -m 0644 systemd/50-feederboard-screen-wifi.rules /etc/polkit-1/rules.d/
```

The rule grants the screen service the NetworkManager scan, network control,
and system connection profile permissions. When Polkit supplies the service
identity, the rule uses it directly. For NetworkManager requests that carry
only a Unix process identity, the rule checks the process's account and systemd
unit using `ps` from the `procps` package.
Polkit reloads rules automatically. Remove the installed rule to revoke the
grant. A board started manually in a local desktop session uses the launching
account's NetworkManager permissions. See the
[Polkit subject properties](https://polkit.pages.freedesktop.org/polkit/polkit.8.html)
for service-scoped rules.

`POST /api/wifi/scan` and `POST /api/wifi/connect` use the local Host, Origin,
and token checks. The server serializes Wi-Fi operations independently of the
tracking session and uses opaque IDs from the latest scan. The system Python
client rechecks the selected access point before joining. It receives the
password over a pipe and sends it to NetworkManager over D-Bus. Passwords are
omitted from responses, application YAML, and application logs.
The password field starts masked and can be revealed while editing. The form
clears and masks it when selecting a network, scanning, connecting, or leaving
the Wi-Fi tab.

For a new connection, NetworkManager activates a volatile profile and persists
it for autoconnect after successful activation. An unsuccessful attempt cleans
up the temporary profile. The menu can reuse an existing saved profile with a
blank password. Supplying a password creates a new profile, allowing a retry
with a different password while preserving existing profiles. A scan groups
access points by SSID and security, preferring a connected access point or the
strongest signal. Hidden and enterprise networks require OS configuration.
See the [NetworkManager D-Bus reference](https://networkmanager.dev/docs/api/latest/gdbus-org.freedesktop.NetworkManager.html)
for connection activation and persistence.

### Touch-selected flight details

The browser owns one selection by aircraft Mode S hex in `screen/detail.js`.
Tapping a flight row or map icon opens a content-sized panel at the bottom,
with 8 CSS pixels of padding above and below. Its measured height is reserved
for the panel; the list and map use all remaining space. A ResizeObserver keeps
the reservation in sync when text wraps, logos load, or the viewport changes.
Selecting another aircraft replaces the panel contents. Selection is independent
of page identities, scene visits, priority settings, and LED pins, and does not
reset the carousel or send any mutation to the backend. It remains visible even
if that aircraft is on another page or outside the current map viewport, while
core still has a fresh position. A separate `detail_flights` pool provides
positioned aircraft excluded by display filters; it does not add them to the
map/list or enrichment candidates. Only loss of the fresh tracked position
closes the panel automatically. Losing fresh local snapshots for five
seconds also closes it; stale values are not retained as current telemetry.

The panel shows the marketed carrier's bundled logo when available, prefixed
flight number using the shared display abbreviation, airline, cities and airport names, cached aircraft type
and registration, altitude (ft), ground speed (knots), distance (NM), ground track,
vertical rate (ft/min), and bearing from the observer with a directional arrow.
Values use the same snapshot as the map/list; unknown values remain explicit.
Logo absence/failure falls back to the airline text. Military flights retain
core's service identity/colors and do not display an unrelated airline logo.
An actual flight selection (row, map icon, or keyboard) posts its hex to
`/api/selection`. Swipes, pinches, automatic mode/page changes, panel updates,
and closing do not submit a request. The loopback server validates Host and
same-origin headers, an ephemeral token embedded in its page, a small JSON body,
and a fresh displayed aircraft. Polling `/api/board` refreshes the token from a
response header so backend restarts do not require a browser reload. Requests are deduplicated in a bounded 32-entry
queue; the owner thread drains them into `FlightTrackingSession.refresh_selected`.
Unknown/stale/off-screen-for-filtering targets cannot be newly requested.

The core reuses complete, unexpired local routes. For missing or expired entries
and incomplete routes, the dedicated selection worker checks enabled LAN peers
first, then configured Airframes. Peer lookup works without a provider key. If
the route still needs a refresh, FR24 is the only paid fallback and requires both
the enable flag and an API key. FR24 uses the same observed-hex and registration
matching and provider error handling as ordinary lookups. The worker respects
gathering and screen controls, shutdown, and replay suppression. Periodic usage
checks run through the ordinary enrichment worker.

FR24 fallback from Airframes respects the hourly/daily result limits and
rolling-credit gate. Without configured Airframes, explicit taps retain the
legacy exemption from these local limits and can fill missing endpoints while
preserving existing route information and expiry. Paid requests, returned
results, and errors are still recorded in the common SQLite usage counters.
The tap path uses a bounded background queue with deduplication and backoff.
Successful replacement lookups save an expiry under the current category cap.
Updates flow back through the regular snapshot polling without blocking touch.


The map camera initially centers on the configured observer. Its zoom is derived
from width, not height, so opening the panel clips the vertical field without
changing ground scale. The current map center moves from the full viewport center to the
center of the remaining space above the panel, preserving any manual pan offset. Tile, runway, trail, icon and hit-test
coordinates all use the resulting camera. A thin carrier-colored ring marks the
selected icon; rows also highlight the selection. Map icon touch targets extend
24 CSS pixels from icon centers and choose the nearest target in overlaps.
Hidden, off-map, layout-invalidated and stale targets cannot be selected.

Document-level pointer handling remembers the aircraft identity at touch-down,
so replacing live rows before touch-up does not lose or change the tapped
flight. Horizontal list gestures travel at least 48 CSS pixels and at least
1.5 times their vertical travel to page. Pointer capture on the stable list
container survives live row replacement, and native horizontal panning is
disabled with `touch-action: pan-y`. Canceled/multi-touch gestures and other
drags longer than 16 CSS pixels do not select/close anything. Swipes starting
on the detail panel or map do not page the list. Tapping anywhere without an aircraft/row closes the panel,
including its background; the × button has a 48-pixel touch target. A tap on the
same aircraft keeps it selected. Enter/Space on a focused row selects it, and
Escape closes. Selection is browser-local and ends on page reload. Operating
schedules hide the panel along with the display.

`tests/test_screen_browser.py` runs Chromium when installed, using local tile
fixtures and mocked snapshots with no provider requests. It checks touch and
keyboard input, reduced list capacity, the content-sized panel reservation, unchanged map scale,
scene/page persistence, live telemetry, and blank/close/stale dismissal. Backend
tests verify extra fields, marketed logos and safe static/PNG routes.

CI requires `chromium` on `PATH` and checks its version before running the suite
so browser coverage cannot silently skip. The test step sets
`FEEDERBOARD_TEST_NO_SANDBOX=1` to add `--no-sandbox` only to these local-fixture
browser probes: Ubuntu runners can restrict the user namespaces Chromium needs
for sandbox startup. Leave this variable unset for normal local tests. It has
no effect on the kiosk launcher or application browser settings. Browser startup
failures and timeouts include full stderr to preserve the original fatal error.
Each probe allows 60 seconds of wall time for cold browser startup on hosted
runners; the UI still runs with a five-second virtual-time budget.

### Browser map and rotation

`screen/scenes.py` owns monotonic map → list timing independently of LED
rendering. Automatic mode reuses `map_duration_seconds` and
`list_duration_seconds`, skips zero durations, and advances exactly one configured
`map_zoom_levels` entry per map visit. All-zero durations blank the display.
Fixed map mode holds the first configured zoom, as on the LED display; fixed
list mode retains `screen_page_seconds` browser paging. Automatic mode uses the
same page duration and restarts at page one on every list visit. The list phase
can end before all pages are shown; later visits still restart from the first
page. `single_duration_seconds` does not add
an unimplemented third mode. The rotation epoch survives schedule-driven core
session restarts; refreshing the browser does not restart the cycle.

`screen/map.js` uses raster XYZ tiles and Web Mercator for both tiles and
all overlays, avoiding map/aircraft alignment drift. `map_radius_miles / zoom`
is the horizontal half-width in statute miles at the observer's latitude;
vertical extent follows viewport aspect. The tile zoom is capped at 17 and
Mercator latitude at ±85.0511°. Ground scale varies away from the center as
expected for Mercator. Longitude wrapping handles the antimeridian.
There is no map library or CDN dependency.

Two-finger touch gestures set a browser-local effective radius for the current
map visit: spreading reduces radius (zooms in), pinching increases it (zooms
out). Zoom preserves the current map center in the available area, including
when the detail panel is open. A single touch starting on empty map space pans
after 16 CSS pixels of travel; a touch starting on an aircraft retains tap
selection and cannot start a pan. Pan offsets use zoom-zero Mercator coordinates
relative to the observer, with wrapped longitude and clamped Mercator latitude.
They shift tiles, runways, trails, aircraft, hit targets and the location dot
together without changing zoom or ground scale. The radius is clamped to Web Mercator tile zooms 0–17.
Manual pan and zoom survive incoming snapshots and selected-panel changes, then reset
when the map is hidden or a new map visit/configured radius begins. It never
rewrites YAML, changes the carousel timing, or alters flight-enrichment bounds.

`map.js` tracks touch pointer IDs using capture on the stable map container.
`touch-action: none` keeps native browser page zoom from consuming the gesture.
The shared document handlers let the map consume both fingers through final
release; neither panning nor pinching can select a flight, queue a lookup, or
close the existing detail panel.
A single tap retains normal aircraft selection/dismissal behavior. Blur, pointer
cancellation, hiding, and resizing clear gesture tracking. Plane/runway/trail
positions and hit tests use the effective radius immediately.

Pan and pinch redraws run through requestAnimationFrame. During the gesture the
current tile layer is translated/scaled with the camera while overlays redraw
at the new center/scale, without requesting intermediate tile viewports. Once all fingers
lift, the visible final-zoom tiles are requested through the existing bounded
cache. This preserves smooth interaction and avoids a burst of intermediate
map downloads. Aircraft icons and the detail panel retain their normal sizes.

The default basemap is [OpenTopoMap](https://github.com/der-stefan/OpenTopoMap),
which combines OpenStreetMap roads/place labels with SRTM terrain. A grayscale,
inverted, dimmed presentation keeps it behind the aircraft. `screen_map_brightness`
(0–100, default 45) affects only tiles. The provider's visible credit is retained
on the map. The raster service is maintained externally and is transitioning
toward vector tiles; `screen_map_tile_url` supports replacing the HTTPS XYZ source
without code changes. Update `screen_map_attribution` for the chosen source's
licence. Provider URLs are trusted local configuration and never sent in the
public board snapshot. Only currently visible tiles are requested; there is no
bulk download, viewport prefetch, or tile traffic while list mode is active.

`screen/tiles.py` lazily opens `screen_map_cache_file`, a separate SQLite database
with namespaces derived from the tile template. Requests have an identifying
User-Agent, at most four upstream downloads, deduplication, and a 512 KiB image
limit. Persistent storage retains the `screen_map_cache_max_tiles` most recently
used images (16,384 by default, previously 2,048), across all source namespaces.
`screen_map_cache_seconds` overrides provider max-age/Expires/Age freshness for
365 days (31,536,000 seconds) from download or successful revalidation, rather
than from the last read. Zero restores provider freshness headers with a seven-day
fallback when absent. The override still honors no-store and no-cache;
must-revalidate/proxy-revalidate restrict stale-on-error after local expiry.
ETag/Last-Modified conditional validation occurs when the local lifetime expires.
The configured lifetime is also returned to Chromium as the remaining max-age.
Changing either cache setting requires a backend restart; these process-lifetime
resources are excluded from the touchscreen overlay.

The tile database now stores `fetched` timestamps so lifetime changes apply to
existing images without downloading them again or extending their age on reads.
On first access, older schemas gain this column automatically. Their fetch time
is recovered from the former provider expiry minus its HTTP freshness lifetime;
Expires-only entries conservatively use the earlier of last access and expiry.
This preserves the existing tiles and source namespaces. Lowering capacity prunes
least-recently-used rows at open and after successful tile writes. This limits
row count rather than byte size; eviction permits SQLite to reuse freed pages
without requiring a file compaction step. A failed tile cools down for a
minute; stale cached tiles may be served during an outage when their policy
allows. Uncached unavailable tiles leave the dark background visible, without
map status text. This is a cache of viewed tiles, not a complete offline map.
Map tile requests do not invoke any flight provider or flight result budget;
optional flight enrichment uses the shared provider limits independently.

Aircraft icons rotate with reported ground track clockwise from north (SBS
provides track, not nose heading). Unknown track points north. The cached ICAO
type selects a helicopter for a conservative explicit allowlist; other/missing
types use a plane. `screen/presentation.py` uses the same marketed carrier,
military-service override, configured airline colors, and brightest-channel
normalization as the LED map, without importing the LED package. All fresh,
filtered flights in the viewport are drawn, rather than only `closest_count`.

With `map_details`, core trail samples from `trail_points` and
`trail_duration_seconds` draw as 2.25-pixel airline-colored paths at 55% opacity
beneath the icons, and icons fade
with position age. Browser trails are shown at every zoom, unlike the LED's
close-range trail threshold. Core removes stale positions. A stale local board
snapshot clears aircraft and trails after five seconds while keeping the
basemap. A small center dot marks the configured observer. There are no aircraft
labels, clocks, status banners, compass, zoom text, or page numbers on the map.

Major runway overlays use the same bundled OurAirports runway endpoints as LED
maps, currently 49 major U.S. airports. They draw at actual projected positions
and length with a bright 3-pixel stroke and 6-pixel dark outline above the dim tiles;
coverage outside that set depends on the basemap. Runway names and labels are not added.

The [screen unit template](../systemd/feederboard-screen.service.in) starts the
Python screen backend at `multi-user.target`, after `network-online.target`.
It uses `.venv/bin/python` and `feederboard.yaml` from the installed working
directory so relative cache paths retain their meaning. It restarts after
unexpected exits and allows 45 seconds for core worker cleanup on shutdown.
The backend continues tracking without a desktop login. The LED backend runs
as the separate `feederboard.service`.

`sudo systemd/install-feederboard-screen-service.sh` installs the unit, reloads
systemd, enables startup, and restarts the backend immediately. Stop any older
combined kiosk launcher or manually launched Python server first to free the
port. For an existing desktop kiosk migration, stop the old launcher (which
also stops its children), install the service, then launch the updated browser
script from the graphical session. Reinstalling updates the unit and restarts
it. The installer grants its service user passwordless restart; YAML changes
require `sudo -n systemctl restart feederboard-screen`. Existing installs can
add the grant with the [restart permission installer](#passwordless-service-restart).
Backend output goes to the journal: `journalctl -u feederboard-screen -f`.
Use `sudo systemctl disable --now feederboard-screen` to disable backend startup.

`scripts/screen-kiosk.sh` is now browser-only. It runs from the graphical user's
Wayland session, waits for the backend's HTTP endpoint, and launches Chromium
with `--ozone-platform=wayland --kiosk`. The launcher never starts or stops a
Python tracking session. It retains the graphical environment instead of
guessing compositor/D-Bus credentials, and uses a session lock to avoid duplicate
launchers. If Chromium exits, the launcher waits for the backend and relaunches
it. If the backend restarts while Chromium remains open, the page reconnects
automatically. Ctrl+C or SIGTERM stops the browser, leaving the backend running.

The browser uses an isolated profile at `~/.config/feederboard-screen/chromium`,
the basic password store to avoid keyring prompts during unattended login,
and disabled background networking. Closing Chromium alone causes its launcher
to reopen it. To exit persistently, stop the launcher and remove its autostart
file. Desktop screen blanking and power management remain compositor settings.

The browser launcher reads `screen_port` from the shared YAML; `SCREEN_PORT`
overrides the browser destination only. `SCREEN_PYTHON` selects the interpreter
used for configuration/readiness checks and `SCREEN_CONFIG` selects its YAML.
Backend configuration and extra Python options belong in YAML or a systemd unit
override, rather than arguments to the browser script. Browser overrides do
not change the service. The browser logs append to
`~/.local/state/feederboard-screen/{chromium,launcher}.log`; historical `server.log`
files from the combined launcher are no longer updated. XDG directory overrides
are respected. Separate LED and screen backends still own independent live
trackers even when sharing the metadata cache.

`scripts/screen-install-autostart.sh` installs the browser's XDG desktop autostart
entry for the current user without modifying labwc configuration or starting
anything immediately. Desktop autologin is needed for unattended browser
startup, while the backend boots independently under systemd. Removing
`~/.config/autostart/feederboard-screen.desktop` disables browser autostart only.

Tests in `tests/test_screen.py` cover core projection (priority order, marketed
flight identity, city lookup, missing telemetry), settings validation, and the
local HTTP boundary. `test_screen_scenes.py`, `test_screen_tiles.py`, and
`test_screen_map_presentation.py` cover rotation, zoom progression, cache policies,
HTTP failures, and exact LED color parity. Replay can be exercised without paid calls using
`python -m feederboard.screen --replay examples/demo.sbs --replay-loop
--cache-database-file /tmp/feederboard-screen.sqlite3`.

## Web control panel

Enable the built-in panel with `web_enabled: true` in `feederboard.yaml`, or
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
- **Save and apply** validates and atomically writes the
  [settings](#yaml-configuration-and-comment-preservation) to the selected
  file with owner-only permissions, then restarts the data workers in-process.
  Current tracked aircraft and scene rotation reset; session observation totals
  survive. Edits from a stale browser tab are rejected until settings are reloaded.
  Unwritable files and invalid values leave the active settings unchanged.
- A cache-only nearby-flight table with passenger flight number, airline, route,
  airport names, original operating callsign, and identity-selection explanation.
- Session message counts, unique aircraft and flight callsigns, maximum observed
  altitude, recent sightings, current tracked/visible counts, feed health, and
  API result/request/success/error/budget-denial counts by provider and endpoint for the
  current UTC day. Unique counters cap at 65,536 each to bound memory. API counters
  persist in the selected cache database; observation totals reset on process restart.

The authenticated `GET /api/state` response's `status.flights` rows also expose
cached telemetry for remote companions. Existing identity fields remain unchanged.
`hex_id` is the stable aircraft key; `list_flight` uses the display list alias,
and `airline_icao`, `logo_key`, `manufacturer_key`, and `service_key` identify
the same local artwork choices used by the display. Logo keys are bare identifiers,
not download URLs; the LED control server does not serve artwork. Rows include
`aircraft_type`, `registration`, raw `origin`/`destination`, `latitude`/`longitude`,
`altitude_ft`, `speed_kts`, `track_deg`, `vertical_rate_fpm`, `on_ground`,
`distance_nm`, `bearing_deg`, and ISO-8601 `last_seen`/`position_seen` timestamps.
Unknown or non-finite telemetry is JSON null. Bearings and tracks are degrees
clockwise from true north. `color` is the three-channel RGB display accent,
including local overrides. Serialization performs no provider lookups; nearest
selection supplies distance and bearing from the configured receiver location.

Selected-flight trails use authenticated `GET /api/flights/{hex_id}/trail` with
an optional opaque `cursor` query parameter. `status.trail_api_version: 1`
advertises support. Ordinary state responses never contain trail coordinates.
The first request, an expired cursor, a different aircraft cursor, or a restarted
process returns `reset: true` and all available cached points (at most 64).
Responses contain `cursor`, `reset`, `remove_prefix`, `remove_suffix`, and
`points` (latitude/longitude pairs). For a delta, remove the indicated prefix,
then suffix, then append points. Suffix removal replaces an unsampled moving
endpoint without retransmitting earlier history. Unchanged responses reuse their
cursor and have empty points and zero removals. The service retains 128 cursor
snapshots globally; an expired cursor safely resets. Trails include all positions
still cached by the tracker, independent of map-details and display filtering,
and initiate no metadata or provider requests. Untracked aircraft return 404;
the companion should retain its last trail. Malformed queries return 400.

Changing web host/port/token requires reconnecting at the new address with the new
credentials. Disabling `web_enabled` closes the server; to enable it again, edit
YAML and restart. `once` and `diagnose` are command-line/launch conveniences;
`diagnose` takes effect on the next process launch. A replay with the panel enabled
keeps the process available after the recording finishes.

### Operating hours

```yaml
screen_enabled: true
gathering_enabled: true
schedule_enabled: true
schedule_start: 07:00
schedule_end: 22:00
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
Use the SBS/ICAO operating callsign or a commercial/codeshare number already
present in the cache. Unknown marketed numbers require ordinary enrichment
before they can match; priority and pin matching never initiate API calls. Common IATA
prefixes AA, DL, UA, WN, AS, B6, F9, NK, FX, BA, AF, LH, AC, KL, and VS are also
recognized. Matching ignores case and spaces.

Fresh, positioned priority flights sort ahead of ordinary aircraft in single
flight rotation and list mode, with real distance still displayed. Single rotation includes all eligible
priority flights even when there are more than `closest_count`; the list still
respects its `list_page_count` cap.
At the start of each single-flight phase, if any eligible priority flights are
present, the rotation restarts at the front of that priority-first ranking.
Without eligible priorities, the rotation cursor continues from the preceding
phase. Multiple priorities sort by actual distance. Altitude/airborne/distance filters
still apply, and stale flights disappear normally. A new priority sighting
refreshes the list ranking; flight rotation keeps the current dwell before
advancing. Explicit `pin` selects that aircraft during the single phase without interrupting the map/list cycle. Map positions and
map coverage are unchanged.

### Friends flights

`friends_flights` maps flight identifiers to integer UTC Unix expiration
seconds. The board checks expiration during selection, including while it
is running offline. Expired entries can remain stored until the owner or user
removes them. Active friends rank ahead of standing priorities, with distance
breaking ties within each group. A flight on both lists uses friends styling
until it expires, then returns to its standing priority. Both lists use the
same cached alias matching.

LED and browser lists distinguish friends in blue and standing priorities in
amber. An optional `friends_logo` names an RGBA PNG beside the config file
(at most 512×512 and 1 MiB). It replaces carrier art on the single-flight LED
view and browser details. When the local file is unavailable, displayed art
follows the usual flight identity rules. The LED friends underline spans the
rendered identifier.

## Flighty priority companion

The Mac companion lives in the separate
[feederboard-remotes repository](https://github.com/whatshisface/feederboard-remotes), under
`feederboard_remotes.flighty`. It has no Python dependency on this repository.
Source mapping, ownership recovery, and macOS background-operation details are
maintained in that repository's `docs/DEVELOPMENT.md`.

### Remote priority API contract

The companion authenticates with the board's `web_token` using a Bearer token.
GET `/api/state` exposes `config.friends_flights`, `config.priority_flights`,
and an integer `revision`. POST `/api/config` accepts a revision-checked
`friends_flights` patch containing up to 256 identifiers and their expirations.
The standing-list field remains separately editable. Flighty's first successful
sync can update both lists atomically to migrate entries it previously owned.
The normal configuration save briefly restarts tracking workers. Later
expiration happens in selection and requires no save or restart. Stale
revisions return HTTP 400 containing `Configuration changed`; invalid
authentication returns HTTP 401.

Existing installations must retain their ownership state when moving to the
new repository; otherwise the companion loses knowledge of priorities it owns.
Stop the old login agent before copying runtime files. The new module is
`feederboard_remotes.flighty`; the command remains `feederboard-flighty` and the
macOS app identity and launchd label remain `local.feederboard.flighty`.

## YAML configuration and comment preservation

Use `--config` to select the YAML file, including in systemd units. Earlier
installations used JSON. There is no automatic discovery of older JSON files.
Status reports, HTTP payloads, assets, and CLI/browser override objects stay JSON.

`core.config` uses ruamel.yaml in round-trip mode (YAML 1.2). It normalizes parser
scalar wrappers before strict `AppConfig` validation, rejects duplicate keys and
non-mapping documents, and redacts syntax diagnostics that could include API keys.
`ControlState` retains its atomic, owner-only save and publish-after-success
behavior. Saves retain comments, key order, quoted values and untouched
nested structures. New and starter files stay short because omitted defaults
are left out unless explicitly edited. Nondefault CLI settings persist on
save. Legacy setting aliases normalize to their current names and the launch
path is no longer embedded in the file.

Provider credentials are an exception. CLI keys override nonempty YAML keys,
which override environment values. Both browser front ends use the submitted
field names to decide which provider keys may be written. A key omitted
from a save keeps its on-disk value, including
an empty or absent field. Explicit replacement or clearing is supported in
the LED controls. Clearing a saved key allows an environment fallback at the
next start. Disable the provider to stop all calls while retaining its key.

Maintain the short parameter comments in the example when adding or changing
settings. Keep credentials out of both tracked examples. The YAML parser is a
runtime dependency; install or update the package before launching after this
change. See the [parser API reference](https://yaml.dev/doc/ruamel.yaml/api/).


## LAN peer cache sharing

`core/peer_cache.py` owns a separate cache-only HTTP server, mDNS discovery,
and bounded parallel clients. `core/peer_protocol.py` authenticates exact wire
bytes; `core/peer_records.py` validates DTOs and imports with parameterized SQL
inside one transaction. The shared `FlightTrackingSession` owns the service,
so both LED and touchscreen front ends use it. There is no shared database file
over the network and no peer endpoint for writes, configuration, or provider calls.

The `_feederboard._tcp.local.` service keeps its cache port and version/node TXT
fields. When web controls are enabled on a non-loopback bind, it also publishes
`web_port` and, for a specific bind address, `web_host`. For `0.0.0.0`, clients
use the service's resolved addresses with `web_port`. Disabled or loopback-only
web controls publish neither field. API clients must not use the cache port or
assume a default API port when these fields are absent. No tokens are published.
Configuration changes recreate the tracking session and its advertisement.

### Lookup and data policy

Normal enrichment and touch-selected refresh consult peers before external
providers, including when provider keys are absent or their budgets are blocked.
Any provider fallback follows the enable flags and the quota policy for that
lookup, including the [FR24 exception for flight taps](#touch-selected-flight-details).
Free usage monitoring remains independent. Owner-thread `metadata()`, rendering,
and cache-only list/map views never contact peers. Disabled gathering inhibits
outbound peer requests/imports, SBS reception, API requests, and usage checks.
Read-only cache serving and mDNS discovery/advertising remain enabled during
manual gathering pauses and outside operating hours while the app is running.
Replay still starts no peer server or discovery sockets.

Serving has a separate permission callback from outbound enrichment: it checks
session stop, application shutdown, and configuration revision, without checking
gathering or screen state. A configuration revision revokes the old listener
before settings such as peer enable/token/cache path are reapplied. Gathering
transitions still restart the tracking session, briefly reopening its listener;
the replacement paused session serves the same persistent cache. Peer sharing
remains opt-in and stops when the application exits. Regression tests exercise
both query and bulk-scan endpoints during manual/scheduled pauses, verify that
receiver/provider/usage workers make no requests, and check shutdown/revision
revocation.

A query asks for at most one callsign, one Mode S hex, and four airport codes.
Clients query up to eight endpoints in parallel with four workers. Requests use
numeric unicast LAN IPv4 addresses; no DNS names, URL paths, proxies or redirects
are accepted. Each body is limited to 32 KiB, connection/body waits are bounded,
and the server admits at most eight handler threads. Peer failures fall through
to existing lookup policy without becoming API-error pixels. Missing peer
flight/aircraft information is retried at most once per 30 seconds per resolver
key; the enrichment worker retains its normal bounded queues/backoff.

- Flights retain carrier, commercial number, codeshares, route and provider
  attribution. A new import keeps the earliest of the supplier's expiry, the
  configured local lifetime, and the local category cap. A partial local route
  may gain nonconflicting endpoints and keep its existing identity and earlier
  expiry. Imports of flight and airport records set the local update time when
  they add or change data.
- Aircraft metadata is requested by exact Mode S hex. Only records in the
  supplier's verified aircraft cache are exported. Imports preserve the original
  aircraft timestamp and fill missing fields without overriding conflicting
  verified local values. The group secret makes peer assertions trusted; this is
  not independent cryptographic proof that a provider verified an aircraft.
  Flight-cache records cannot inject registration or hex into this permanent
  cache. Observed/local provider aircraft updates retain normal precedence.
- Airports share canonical ICAO keys, IATA labels and bounded printable names.
  Queries can use either ICAO or IATA; imports retain canonical keys. Missing
  names can be filled only if labels agree. Local overrides are never exported.
  Aircraft and airport entries retain the existing permanent-cache policy.

Additive SQLite tables hold a stable random node ID per cache database and
`peer_provenance` (kind/key, origin node, receipt time). Shared cache files share
that identity. Relays preserve the original origin node, flight expiry and
aircraft timestamp; re-sharing cannot rejuvenate data. Provenance for an entry
is cleared when ordinary provider/observed writes replace that cache record.
API credentials, web/peer secrets, accounting, provider budgets and map tiles
are never included in exports. Peer hits do not consume paid API accounting.
Two front ends on the same host need separate peer ports if both enable sharing.

### Authentication and trust boundary

The protocol is version 1 at `POST /v1/cache/query` and `POST /v1/cache/scan`. Both directions use separate
HMAC-SHA256 keys derived from the dedicated `peer_token` with distinct request
and response domain labels. Authentication covers protocol domain, role, method,
endpoint path, status, fresh timestamp, random 128-bit request nonce, and SHA256 of
the exact body. Responses must match the requesting nonce. Comparison is constant
time. The token is never sent or advertised; responses without valid
signatures are discarded before parsing or database access.

A 60-second clock-skew window and bounded, locked nonce cache reject live request
replays. Unexpired nonces are not evicted to make room; the service refuses new
requests at capacity. Restart loses this in-memory replay history, but requests
are read-only and response replay still requires the new client's nonce. Boards
should keep system clocks synchronized. JSON rejects duplicate keys/nonfinite
numbers, and schema validation rejects extra fields, unsolicited identities,
wrong versions, invalid timestamps, executable values and oversized strings.
Entire response batches are validated before import; a malformed aircraft or
airport cannot cause a partial flight write.

This is a deliberately fixed signed-message protocol, not an implementation of
the general RFC 9421 grammar. It authenticates data but does not encrypt it or
hide callsigns/routes from other LAN users. Discovery (`_feederboard._tcp.local.`)
is an untrusted source of candidates, not authorization; TXT records contain
only protocol version and public node ID. `peer_addresses` supports networks
without multicast. Discovery failure leaves static queries usable.

Every token holder can sign data or impersonate a group member. Authentication
and validation prevent outsider forgery and SQL/code injection, but cannot
prove that a plausible route or registration is true. A compromised trusted
board can supply plausible false data and requires group-token rotation. Use
per-node certificates/revocation and an encrypted transport if that trust model
is insufficient. Never reuse `web_token` or provider credentials as `peer_token`.
The peer token is redacted from control snapshots and absent from touchscreen
settings. Existing authenticated LED web controls may change it but never read
its stored value. Configuration defaults remain opt-in, without a preset secret.

There is no cross-node lookup lease: boards that miss simultaneously may still
make duplicate paid calls, and offline or partitioned boards remain independent.
Automatic sharing pulls positive cached records on demand; explicit one-time
synchronization can enumerate those caches as described below.
Status snapshots expose peer counts and served/query/import/failure counters,
without payloads or authentication material. Tests in `test_peer_cache.py` cover
real two-node exchanges, no-provider cache hits, tamper/wrong-token/replay,
transactional rejection, provenance/expiry, and conflict handling.


### Board discovery name

`board_name` defaults to `Feederboard`. Remote apps can save it through
`POST /api/config`. The next tracking session advertises the new name using
Bonjour. Names are trimmed and may contain 1–63 UTF-8 bytes without control
characters. Bonjour resolves duplicate names while the node TXT field keeps
each board's cache identity stable.

### One-time cache synchronization

`python -m feederboard.sync --config feederboard.yaml` (or the installed
`feederboard-sync` command) runs `core/sync.py`. It is a pull-only maintenance
operation: it opens the local cache and a discovery/client session without
binding a server port or advertising itself. It can run while either front end
serves the same cache and uses that database's existing node ID. A one-time run
requires a valid dedicated `peer_token` but may be invoked with automatic
`peer_enabled` or gathering turned off; it never changes persistent settings.
It does not create receiver, provider, credit-check, or enrichment workers.

Configured addresses and mDNS candidates are used by default. `--peer IPv4:port`
is repeatable and replaces that selection, disabling discovery for the command.
`--discovery-seconds` controls the initial mDNS wait (default 3, range 0-30).
`--timeout` sets each peer's total budget (default 300 seconds, range 0.1-3600).
An additional 10,000-page cap prevents unbounded scans. Requests are paced no
faster than one per 50 ms per peer, leaving replay-cache room for normal traffic.
Each network request retains an absolute deadline of at most two seconds.

The authenticated `/v1/cache/scan` operation accepts only `kind`, `after` and
`limit`, for one of flights/aircraft/airports. SQL tables and conditions are
selected from fixed internal mappings; cursor values use bound parameters and
strict identifier validation. Pages use ascending unique keys, at most 16 rows,
and a continuation cursor equal to the last enumerated key. Flights must be
unexpired/current-version and aircraft verified. Invalid local records may be
omitted while enumerated keys still advance the cursor. Each page has its own
read-only SQLite snapshot; this is a best-effort traversal, not a frozen snapshot
of the entire changing database. New keys inserted behind a cursor may require
a later run. Unicode-heavy pages shrink further to fit the 32 KiB wire limit.

Both request and response signatures cover the actual endpoint path, preventing
query/scan substitution. The prior query signing format remains unchanged, so
on-demand lookup interoperates with older boards. Older services do not support
bulk scans: update and restart suppliers before invoking the command. Responses
must keep the same authenticated node ID throughout each peer traversal;
duplicate addresses for a successfully synced node are skipped.

Every page is fully validated before import, with strict key order, continuation,
record count, category and canonical airport-key checks. Imports use the existing
transactional conflict/expiry/provenance rules. No known conflicting local
metadata is overwritten and flight expiry is never extended. Empty tables and
already-present records complete successfully. Each page commits independently;
if a later request fails, prior imports remain and rerunning safely fills gaps.
The command does not upload local records, synchronize deletions, share budgets,
or make any external API calls.

JSON output reports endpoint/node, completion/error/duplicate status, page counts,
received/imported counts by category, and discovery errors. Payloads and secrets
are not printed. Exit status is 0 when at least one peer completed and there were
no peer failures, 1 for missing peers or failed/partial sync, 2 for invalid
configuration/arguments, and 130 for Ctrl+C. Large or busy peers may need an
increased timeout or a later retry. Tests in `test_cache_sync.py` exercise real
localhost pagination, concurrent-server/client-only use, no-provider CLI runs,
wire limits, path-bound signatures/replay rejection, conflicts, and partial
failure recovery.


### Sync deadline diagnostics

The original 60-second per-peer sync budget was too short for a measured LAN
cache of roughly 6,800 flights, 10,200 aircraft, and 660 airports: 1,175 pages took
about 82 seconds at the deliberately paced request rate. The final request used
the remaining fraction of the overall budget and its transport timeout was
reported as an authentication failure. The default is now 300 seconds; existing
`--timeout` overrides retain their per-peer, whole-transfer meaning.

Explicit sync fetches raise sanitized `PeerRequestError` categories while normal
on-demand lookups retain their nonthrowing provider-fallback behavior. Reports
include `error_code`: `peer_timeout` means the total transfer budget expired,
`timeout` means one request stalled, `connection` covers transport failures,
`http` includes the non-200 status, `authentication` means response signature
verification failed, and `protocol`/`validation` mean message/schema rejection.
A request interrupted by the overall deadline is classified as `peer_timeout`,
even if it failed as a truncated body or connection error. The message explains
how to increase the timeout and that completed pages are retained. No response
payloads, shared secrets, or authentication headers enter these diagnostics.

Regression tests use a simulated clock to cover successful transfers longer
than a minute and shrinking final-request deadlines without lengthy test sleeps.
Existing nonce/signature/schema protections and normal lookup failure semantics
are unchanged.
