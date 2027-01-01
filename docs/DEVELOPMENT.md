# Developer guide

Start with the [README](../README.md) to run the board. See [optional setup](SETUP.md)
for installation on a Pi and [screen controls](SCREEN.md) for touchscreen gestures.
Run commands below from the repository root.

| Working on | Reference |
| --- | --- |
| Local development | [Tests](#development-and-tests) · [Replay](#offline-replay) · [Architecture](#architecture) |
| Shared settings | [Configuration](#configuration) · [Schedules](#operating-hours) · [Priorities](#priority-flights) |
| Tracking | [Receiver](#receiver-and-position-freshness) · [Providers](#flight-metadata) · [Cache](#cache-lifetimes) · [Flight numbers](#flight-identity) |
| Health and costs | [Diagnostics](#health-diagnostics-and-result-budgets) · [FR24](#flightradar24-credits) · [FlightAware](#flightaware-usd-spending-limits) |
| Terminal and LED | [Scenes](#rotating-display-scenes) · [Logos](#airline-logo-assets) · [Panels](#raspberry-pi-panel-mode) · [Controls](#web-control-panel) |
| Touchscreen | [Backend](#full-screen-flight-board) · [Selection](#touch-selected-flight-details) · [Map](#browser-map) · [GPS](#gps-and-ultrafeeder) · [Wi-Fi](#wi-fi-setup) |
| Operations | [Services](#services-and-kiosk) · [Kiosk](#kiosk-launcher) · [LAN sharing](#lan-peer-cache-sharing) · [Sync](#cache-synchronization) |

## Development and tests

Use Python 3.11 or newer. Initialize the asset submodules before running tests
or building a wheel.

```sh
git submodule update --init --recursive
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m unittest discover -s tests -v
```

CI runs Python 3.11–3.13, checks installed assets outside the checkout and
exercises offline replay. Panel tests mock the driver. After changing driver
constraints, also run the [color test](#panel-color-test) on physical hardware
to check wiring, brightness and timing.

`tests/test_screen_browser.py` uses Chromium with local fixtures. The tests
skip locally if Chromium is absent. CI requires `chromium` on `PATH` and sets
`FEEDERBOARD_TEST_NO_SANDBOX=1` for those probes because hosted runners can
restrict user namespaces. Leave it unset locally. Each probe has a 60-second
startup and execution timeout and a five-second virtual-time budget.

### Offline replay

Replay never connects to the receiver and disables aircraft metadata
providers and peer sharing, even when keys are configured. The browser
map may still fetch visible tiles. Use `--scene list` for an offline demo.
To isolate the cache and status files, run

```sh
.venv/bin/feederboard --config feederboard.example.yaml --display terminal \
  --replay examples/demo.sbs --replay-loop --replay-speed 2 \
  --cache-database-file /tmp/feederboard-demo.sqlite3 \
  --status-file /tmp/feederboard-demo-status.json
```

Raw SBS files play at `replay_interval` seconds per record (default 0.2), divided
by `replay_speed`. For recorded timing, use one JSON object per line.

```jsonl
{"offset": 0.0, "line": "MSG,..."}
{"offset": 1.5, "line": "MSG,..."}
```

Offsets are nonnegative seconds from the beginning, in increasing order. Replay
assigns current observation timestamps so historical records can be displayed.
In terminal mode without web controls or `replay_loop`, playback ends at EOF.
Malformed input exits with an error. Ctrl+C and SIGTERM stop workers and clear panels.

To exercise the touchscreen with the same recording, run

```sh
.venv/bin/feederboard-screen --config feederboard.example.yaml --scene list \
  --replay examples/demo.sbs --replay-loop --cache-database-file /tmp/feederboard-screen.sqlite3
```

## Architecture

| Package | Responsibility | Commands |
| --- | --- | --- |
| [core](../feederboard/core/) | SBS tracking, filtering, geometry, identity, enrichment, budgets, SQLite, settings and shared assets | `feederboard-sync` |
| [led](../feederboard/led/) | 128×64 rendering, rotation, paging, hardware, brightness and web controls | `feederboard`, `feederboard-panel-test` |
| [screen](../feederboard/screen/) | Local HTTP server, browser board, map tiles and touchscreen input | `feederboard-screen` |

Keep core independent of both front ends, Pillow and `rgbmatrix`. Each front
end owns presentation, scene timing and the choice of flights to enrich.
Processes can share `cache_database_file` for metadata, result counters and
spending reservations. Each has its own tracker, queues, controls and settings
revision. Simultaneous misses can still cause duplicate requests. Assign
distinct ports to listeners on the same host.

### Building another front end

Create and use `FlightTrackingSession` on one owner thread. Use the context
manager to stop workers and close database connections even if rendering fails.

```python
from feederboard.core import FlightTrackingSession
from feederboard.core.config import parse_config_args

config = parse_config_args(["--config", "feederboard.yaml"])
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

- `poll()` drains completed lookups and checks receiver recovery. `snapshot()`
  reports feed health, worker status and provider usage.
- `flights()` returns fresh `TrackedFlight` snapshots with cached metadata,
  distance in nautical miles, bearing clockwise from true north and priority.
  Reading snapshots never starts a lookup.
- `enrich()` queues ordinary lookups. `refresh_selected()` handles [explicit
  touchscreen requests](#touch-selected-flight-details). Airframes and usage
  checks also run independently during live gathering.
- Pass a shared `ControlState` for runtime controls. When `needs_restart()`
  signals a settings or gathering change, close the session and rebuild it
  from `control.settings()`. Screen changes alone leave gathering active.
  Set the `shutdown` event to inhibit new requests during shutdown.

### Receiver and position freshness

The SBS reader retains partial records across quiet periods, drops records
over 4096 bytes and treats both `-1` and `1` as ground flags. Aircraft expire
after `stale_seconds` (120 by default). Positions expire independently after
`position_stale_seconds` (60), even if other messages continue. Only fresh
positions qualify for distance ranking, pins, lists and maps.

After receiving a position, losing all positions triggers an SBS reconnect.
While the feed stays empty, the session retries every 60 seconds.

## Configuration

`core.config.parse_config_args()` serves the LED, screen and panel-test
launchers. The default `feederboard.yaml` is optional. An explicit `--config`
path must exist. CLI flags override YAML. Both `--help` and `--help-all` work
without reading the file or printing private values. Use the setting names in
the full example. Valid scenes are `auto`, `single`, `map` and `list`.

When changing a setting, update `AppConfig`, validation, `core/cli_help.py`
and the commented [full example](../feederboard.example.yaml). Keep the
[starter](../feederboard.starter.yaml) minimal and both examples free of
credentials. `map_background_brightness` is available in YAML and web
controls only.

### YAML configuration and comment preservation

[ruamel.yaml](https://yaml.dev/doc/ruamel.yaml/api/) parses YAML 1.2 in
round-trip mode. Reject duplicate keys, non-mapping documents, unknown fields,
quoted booleans, invalid ranges and non-finite values. Normalize scalar wrappers
before validation and redact syntax errors that might expose credentials.

`ControlState.update_config()` validates a patch, writes the file atomically
with owner-only permissions and publishes the revision only after success.
Preserve comments, key order, quotes and untouched nested structures. Keep
omitted defaults out unless explicitly edited. Nondefault CLI settings persist
on save, except the launch path and provider credentials.

CLI provider keys override nonempty YAML keys, which override environment
values. Only an explicit edit in the LED controls changes a saved key.
Otherwise the key stays as written, even if empty or absent. Clearing a key
allows environment fallback at the next start. Disable the provider to
stop calls while retaining its key.

Use one editor per shared file. Atomic replacement prevents a partial write,
but concurrent saves can overwrite each other. Restart other processes after
edits because each process tracks its own revision.

### Operating hours

The operating window uses local time, includes the start and excludes the end.
Overnight windows work. Equal times mean all day. Outside the window both
screen and gathering turn off. Inside it, or with scheduling disabled,
`screen_enabled` and `gathering_enabled` determine their respective defaults.
The LED web switches override these independently until **Follow schedule**
or process restart. Overrides stay out of YAML.

### Priority flights

Match `priority_flights` and `pin` against operating callsigns, display aliases
and cached commercial or codeshare numbers, ignoring case and spaces. Matching
never initiates a lookup. A pin also accepts a Mode S hex. Filters and
position expiry apply to every priority.

Active friends rank first, then standing priorities, then ordinary flights.
Sort by distance within each priority group. The LED single phase starts
with the first priority and includes all priorities even beyond `closest_count`.
Without priorities the rotation cursor continues across phases. A new priority
refreshes list ranking but leaves the current dwell intact. The list page cap
still applies. A pin holds an eligible aircraft during the single phase without
interrupting map or list rotation.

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

## Flight metadata

See [provider setup](SETUP.md#optional-route-lookups) for keys and enable flags.
Disabling a provider keeps cached data available. Disabling FR24 also disables
airport requests. Replay and gathering pauses suppress external flight requests.

### Lookup order

Check local data and [enabled peers](#lookup-and-data-policy) before paid
enrichment. Display cached results immediately and redraw when the worker
finishes. Deduplicate active requests and bound both work and retry queues.
Temporary failures back off exponentially from `metadata_retry_seconds`
(default 30) to 300 seconds.

The background Airframes pass never starts a paid lookup. Its results appear
even in cache-only views. For ordinary paid enrichment, use the enabled
providers in this order.

| Airframes | When to try FR24 | When to try FlightAware |
| --- | --- | --- |
| Configured | Missing, partial or same-airport route, or missing carrier identity | FR24 leaves the route or carrier identity unresolved |
| Disabled or unconfigured | First paid provider | FR24 miss or missing carrier identity |

Cache usable metadata before advancing to the next provider. Prefer fields
from FlightAware, then FR24, then Airframes. A missing field leaves compatible
cached data available. When routes disagree, use the higher-priority route as
a unit. Keep commercial identity fields together and retain a verified
marketed carrier when a later response can identify only the operator. See the
separate rules for [explicit selections](#touch-selected-flight-details) and
[peer imports](#lookup-and-data-policy).

### Airframes

With Airframes enabled and a key configured, the enrichment worker matches all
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
Airframes caches incomplete routes for the normal short lifetime and can fill
gaps in cached metadata. A matching commercial identity can trigger an update
even when the route is already complete. Airframes endpoints must match the
bundled airport reference or the permanent airport cache. The same rule applies to
Airframes routes imported from peers. Unknown endpoints are treated as missing
and can trigger paid fallback when eligible.

### Operator names

With `operator_name_lookups` enabled, the LED single-flight view and explicit
touchscreen selections can queue a name lookup by resolved ICAO operator code.
Skip registrations, bare hex IDs, and operators already named by the built-in
airline or military tables. This lookup is independent of route completeness
and keeps the original callsign and flight identity. Either front end can use
cached names with discovery disabled.

Try enabled providers with configured keys in order. Stop at the first valid
name with a matching ICAO code.

1. [Airframes](https://api.airframes.io/api/docs/) `/v1/airlines/icao/{icao}`.
   Use the Airframes account quota and honor `Retry-After` on HTTP 429.
2. [Flightradar24 Airlines Light](https://fr24api.flightradar24.com/docs/endpoints/overview)
   `/api/static/airlines/{icao}/light`. One credit per request. Use the normal
   result budgets and rolling credit gate for all operator lookups.
3. FlightAware `/operators/{id}`. Use the normal result and spending limits,
   reserving $0.015 per request.

The metadata worker deduplicates pending codes, and a SQLite lease prevents
duplicate requests from processes sharing the cache. Verify the returned ICAO
code before storing the full name, short name, source and lookup time. Refresh
Airframes and FlightAware names on sight after 180 days. FR24 names expire
after 29 days and are removed at startup and during hourly maintenance to
stay within the provider's 30-day storage limit. If every available provider
confirms a name is missing, retry after seven days. Temporary failures keep
the last usable name and retry after five minutes. Replay and paused gathering
make no operator requests.

The cache admits at most five paid operator requests per UTC day across FR24
and FlightAware, including failures. Report paid usage under each provider's
`operators` endpoint.

### Flightradar24

[Flight Summary Light](https://fr24api.flightradar24.com/docs/endpoints/flight-summary)
filters by callsign over the previous 24 hours. Check the observed Mode S hex
against the response. A verified cached registration or observed N-number
narrows the query, with an explicit registration taking precedence. Start with
`limit=1`. When a successful response lacks an active flight matching the
observed hex, retry once with the same filters and up to ten results, subject
to the remaining budget. Skip expansion after errors, denials or when the hex
is unknown.

### Cache lifetimes

`core/cache.py` creates the complete schema in `cache_database_file`.
Opening a cache prunes expired and incompatible flight records and retains
90 days of API counters. Keep the cache version stable for compatible data.

| Table | Key | Lifetime and contents |
| --- | --- | --- |
| `flight_metadata` | Callsign | Carrier, marketed number, codeshares, source, route, type and provider flight ID for up to `flight_cache_seconds` (default 30 days) |
| `aircraft_metadata` | Mode S hex | Permanent verified type and registration |
| `airport_metadata` | ICAO | Permanent airport labels and names |
| `operator_metadata` | ICAO operator code | Local operator names and the next eligible lookup time |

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
saved and guards against overwriting a newer row during a route refresh. Expired
routes use the same provider and retry policy as other cache misses.

A complete route can follow the callsign to another aircraft. Prefer the
current aircraft’s verified type and registration. A transmitted N-number can
also supply the registration directly. When an aircraft field is missing,
use the bundled [Mictronics reference](../feederboard/core/assets/README.md#aircraft-registration-and-type)
by exact Mode S address. Any existing type or registration must agree with
the reference. Both front ends use this offline fallback when building their
display metadata. The fallback itself does not write to SQLite. Use a cached
flight type only as the last display fallback. Keep registrations and hex IDs
out of flight records.

### Airport codes

Flight providers must supply three- or four-character airport identifiers.
AeroAPI can return a coordinate string for a location without a known airport.
The decoder treats that endpoint as missing and uses another airport-code
field if one is available. Validate endpoints when writing flight records
and importing peer data.

Use permanent mappings and the bundled [OurAirports reference](../feederboard/core/assets/README.md)
before requesting [Airports Light](https://fr24api.flightradar24.com/docs/endpoints/airports).
Keep the full ICAO code when no IATA label exists. Normalizing a label preserves
the flight’s update time and expiry.

### Flight identity

All views use the same marketed carrier. Prefer a verified commercial number.
For example, operating flight `RPA1234` with codeshare `DAL4567` displays
`DL4567` in the list. With only a cached Delta translation the list shows
`DL1234`. Diagnostics distinguish that fallback from a verified number.

When several carriers are plausible, keep the operating identity unless
a single-parent rule selects a matching codeshare. If several numbers remain
for one parent, select the carrier alone. An explicit commercial identity
takes precedence over a parent rule. A numbered airline callsign with a missing
carrier is partial metadata. For Republic, SkyWest and other regional operators,
the operating code alone also leaves the marketed carrier unresolved. Eligible
lookups can try a fallback provider even with a complete cached route.

`core.presentation.list_flight_ident()` uses the [offline airline reference](../feederboard/core/assets/airline_iata_codes.json)
and [local aliases](../feederboard/core/assets/airline_list_codes.json) for the
LED list, touchscreen list and detail panel. An ICAO alias takes precedence
over an IATA alias such as `B6` → `JB`. Preserve digits and suffixes. With
neither a two-character code nor an alias, use registration or hex for airline
flights. Military and registration callsigns keep their own format. Restart
after changing aliases. See [asset updates](../feederboard/core/assets/README.md#airline-designators).

## Health, diagnostics, and result budgets

### LED status

The top-right pixel is red for a disconnected receiver and amber for a quiet
connection. A magenta pixel marks transient enrichment errors, including
timeouts, rate limits and retryable server errors. Authentication errors,
exhausted result budgets and other persistent failures use a 2×2 marker.
Empty views distinguish an offline receiver, no traffic and filtered traffic.

The LED process writes `feederboard-status.json` every second unless
`status_file` is empty. Run `.venv/bin/feederboard --diagnose` to read status
and cache counters without opening hardware, creating a database or contacting
the network. Check status age, message counts, visible aircraft, worker errors
and per-endpoint usage. Normal shutdown records a stopped state.

`--log-level DEBUG` logs sanitized settings, controls, connection attempts,
submitted scenes and a 30-second heartbeat to stderr. The `display` status
includes backend, frame count, lit pixels and brightness. Use these to
distinguish an intentional blank from a stalled driver. Under systemd,
terminal frames go to the journal.

### Result accounting

Both `api_hourly_limit` and `api_daily_limit` count **returned FR24 and
FlightAware results**, including airports and results discarded by local
filters. Zero means unlimited. Empty responses and failures cost zero results.
Count requests, successes, failures and denials separately.

In-flight result capacity is reserved atomically in SQLite. Unused capacity is
released after the response arrives. Flightradar24's requested `limit` is reduced
to the remaining capacity. FlightAware responses are counted in full, but because
those requests do not specify a per-result limit, a single response can cross the
budget. Subsequent requests are blocked. Limits use UTC hour/day windows based on
request start time. Pending reservations survive restarts conservatively until
their UTC windows expire if a process dies before recording its response.
Cached data remains available when a budget is reached. Counters last 90 days.

### Flightradar24 credits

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
requests until verification succeeds. They are retried on the hourly schedule.
Cached metadata, SBS reception, display, and FlightAware fallback remain usable.
Explicit touchscreen selections have the conditional quota-bypass exception
documented under [touch-selected flight details](#touch-selected-flight-details).
The usage check bypasses the local result budget so exhaustion cannot prevent
recovery. It runs only when FR24 is enabled with an API key and gathering is on.
Replay never contacts it.

The check schedule and last result are persisted per API credential without
storing the token in the cache. Configuration changes within the running process
do not trigger extra usage calls. Each new application process requests a fresh
startup check, waiting if necessary to respect the provider's one-call-per-minute
usage-endpoint rate limit. FR24 data requests wait for that startup verification.
The web panel and runtime status show credits over 24 hours, the configured
ceiling, last/next check times, and verification errors. Usage can cross the
credit ceiling between hourly checks.

### FlightAware USD spending limits

When FlightAware is enabled with an API key and gathering is on, the background
worker queries `/account/usage` at startup and periodically, even with no flights
or when paid calls are blocked. It asks for `all_keys=true` for both the current
UTC calendar day and UTC calendar month, using gross `total_cost` in USD (not
discounts, free-credit deductions, or the local result count).
Startup reuses a fresh persisted report for the same periods when one is available.

| Setting | Default | Meaning |
| --- | --- | --- |
| `flightaware_daily_limit_usd` | `1.0` | Daily spending ceiling. Zero blocks paid calls. |
| `flightaware_monthly_limit_usd` | `9.5` | Monthly spending ceiling, independent of daily headroom. Zero blocks paid calls. |
| `flightaware_usage_check_seconds` | `600` | Check interval, 60–3600 seconds. |
| `flightaware_request_cost_usd` | `0.005` | Cost allowance reserved before each one-page `/flights/{ident}` request. Adjust upward if provider pricing changes. |

The app requests a single page with `max_pages=1`. Check the configured
allowance against [FlightAware pricing](https://www.flightaware.com/commercial/aeroapi/).
The guard accounts for [delayed usage reports](https://support.flightaware.com/hc/en-us/articles/32551385660055-How-Do-I-Check-My-API-Usage).

Before every paid call, the app atomically checks both ceilings against the
reported costs **plus** locally reserved calls since ten minutes before that
report. It reserves the next call's full configured allowance before sending it.
This can double-count recent requests while reports catch up. Errors and
timeouts keep their allowances because the provider may still bill the
request. Requests blocked before sending consume no allowance.

Checks and reservations persist in SQLite across workers, restarts, and
configuration changes. Reports are separated by hashed credentials. Recent
local reservations are shared, so switching keys does not reset that protection.
Missing, stale, malformed, failed, or incomplete verification blocks FlightAware
paid calls until both periods can be verified. Period rollover requires fresh
reports. Usage checks bypass local result/credit limits so they can recover after
a limit is hit. Disabled FlightAware, gathering-off, and replay make no checks.
The web panel and runtime status expose reported/guarded costs, limits, check
times, and blocking reasons. FR24, SBS reception, and cached flights remain usable.
Reaching a FlightAware spending limit is a normal pause and does not trigger the
on-screen API-error indicator. The spend status still shows the reason. Actual
usage-verification, authentication, and network failures continue to report errors.

These limits cover requests made by this app. Other clients, reporting
delays, incorrect cost allowances, taxes and subscription minimums can make
the final bill higher.

## Rotating display scenes

Design for a glance across the room. Keep identities intact, give each number
a stable position and leave missing information blank. Zero is a valid reading.
Keep diagnostic placeholders in tools and logs, separate from the public display.

The terminal and LED adapters share a 128×64 RGB canvas. Each simulated LED
uses two ANSI true-color cells to compensate for terminal character proportions.

| Phase | Default | Timing and paid enrichment |
| --- | --- | --- |
| Single | 60 s | `single_dwell_seconds` per aircraft (10 s). Prefetch the next eligible candidate. |
| Map | 20 s | Advance one zoom per visit. `map_api_lookups` allows up to `closest_count` flights in the viewport. |
| List | 20 s | Divide time equally among up to `list_page_count` pages (4). `list_api_lookups` covers the current and next pages. |

Automatic rotation follows **single → map → list**. The phase boundary ends
a dwell early if needed. A zero duration disables that scene even in fixed
mode. All zero blanks the display without stopping gathering or controls.
Map and list paid enrichment default to off. All scenes reuse cached data.

### Single-flight selection and layout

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

The single-flight header shows the airline used for branding, including a
known marketed carrier. A recognized military flight shows the full service
name, such as United States Air Force. The white 5×7 name has one dark row above
and below it. Center names that fit. Longer names scroll continuously to the left
at 16 pixels per second, with a 12-pixel gap before the name reenters from the
right. For a new flight or operator name, start with the leading edge of the
name at the left. Only scrolling names need timed redraws.
Keep the logo, identifier, route, aircraft type, compass and four telemetry
slots visible when their data is available. Aircraft without a known airline
or service name use the layout without the header.

Hide the number’s airline prefix only when the matching logo identifies the
carrier. Manufacturer and service marks leave the prefix visible. Start with
2× 5×7 text, then use single-pixel 5×7 or 3×5 if needed to fit the entire
identifier. Without artwork, use all space left of the compass. Center the
identifier vertically when type and route are both absent. Keep the divider
at row 48 and the two telemetry rows at 49 and 57 regardless of which upper
details are present. Right-align readings and hide missing values with their
labels.

Choose each route endpoint from the bundled airport reference. Use the city
for its sole airport or sole large airport with scheduled airline service.
Use airport names for the other airports in a shared city and for the metros
listed in [`airport_route_labels.json`](../feederboard/core/assets/airport_route_labels.json).
Match these metro names against the municipality and the start of the airport
name. The same file provides short IATA aliases such as `MALPENSA` and
`LOVE FIELD` for routes where the reference uses a suburb or a formal airport
name.
Drop generic airport suffixes and omit a leading namesake when the city and a
qualifier follow it, as in `WASHINGTON NATIONAL`. Retain longer names or add
a code when shorter names collide. Use the code if no usable name is available,
and honor explicit airport label overrides. Keep the direction
arrow and the return symbol for a same-airport route. Draw the aircraft type
beside the compass and put the route below both, just above the telemetry
divider. The route scrolls from the artwork gutter to the right edge at 16
pixels per second with a 12-pixel gap. Start at the departure when the flight
or route changes.

The right-hand compass is north up. It has ticks every 45°, with longer
cardinal ticks and a brighter north tick. The airplane turns to show its
reported ground track. Hide the compass if track is missing. The lower-left
slot shows distance in nautical miles. A 5×5 arrow in the character position
immediately before the digits rounds the bearing from the board to the
aircraft to the nearest 45°. If bearing is missing, keep the distance and
leave the arrow position blank. Use compact digits for long distances that
would otherwise overflow the slot.

The single-flight aircraft type line uses
[`aircraft_type_labels.json`](../feederboard/core/assets/aircraft_type_labels.json).
`core.presentation.aircraft_type_label()` looks up the complete designator
in a table loaded once per process. Missing types stay blank. Familiar codes
such as `C172` and `A321` pass through, and `B738`, `CRJ9` and `GA7C` display as
`737-800`, `CRJ-900` and `G700`. These are model or family labels. A designator
can include several variants. Keep the raw code in frames, metadata, diagnostics
and manufacturer selection. Only the LED and terminal single-flight renderer
substitutes the label. Nine-character labels beside a logo start at x=43,
using three pixels of the logo gutter to fit. Exact manufacturer
matches precede family prefixes so the Boeing `C17` and Cessna `C172`
remain distinct, as do Gulfstream `GA7C` and Bombardier `GL7T`.

### List layout and paging

At the start of list mode, friends and priorities lead, followed by flights
with a displayable list identifier in distance order. Hex-only rows fill spare
slots. Apply the page cap after preferring identified flights. Surviving
flights retain their order within each group for the display interval.
Stale or filtered flights are removed before paging, and vacancies use the
same preference for identified flights.
Callsign, altitude, distance, and metadata continue to refresh as ADS-B and
background enrichment updates arrive. The last page overlaps preceding rows
when needed so every page has five distinct flights whenever at least five are
eligible. Fewer than five flights occupy a single shorter page. Page timing
adjusts to the live page count without extending the list phase, showing at
most `list_page_count` pages. Reconciliation only reads local tracking/cache data.

Fixed list mode reranks after each list window. Each row shows `IDENT`,
`ROUTE`, `NM` and `KFT` (thousands of feet). See [flight identity](#flight-identity)
for airline prefixes.

LED list routes use whole airport codes. Two three-character labels read
`DCA→JFK`, with the arrow pointing from departure to destination. A single
known endpoint reads `DCA→` or `→JFK`, a return reads `DCA↩`, and no endpoints
leave a blank. For wider pairs, the list shows only the three-character endpoint
with its direction, or a blank if neither fits. List identifiers use the normal
font through seven characters, compact text through ten, then fall back to
registration or hex.
Right-aligned NM and KFT readings sit beneath cool white headers. Before
scheduled dimming, primary text peaks at 255, telemetry at 204 and list
headers at 230. Single-flight accents and ordinary list rows with a nonzero
peak below 217 scale proportionally to that level. Friend and priority
highlights, logo artwork and the map retain their own colors.

### LED map

The north-up map uses `map_radius_miles` (default 200 statute miles) as
the horizontal half-width, divided by the current `map_zoom_levels` entry
(defaults 1, 2, 3). Use equal scale per pixel on both axes. Fixed mode holds
the zoom. `map_background_brightness` scales the Natural Earth coastline and
state boundaries from hidden (0) to ten times normal (1000). Normal is 100.

Major U.S. commercial airports appear as single full-intensity white pixels when
the effective map radius is greater than 60 miles. At 60 miles or less, those
pixels are replaced by subdued runway layouts. Runway centerlines use their real
positions and orientations but are rendered at 1.6× geographic length for
visibility on the LED matrix. The airport and runway data is stored in
`feederboard/core/assets/major_airport_runways.json`, so this layer does not make API
requests.

Map dots use the same airline accent chosen for list rows. Before age fading, each color is scaled
without changing its hue until its brightest RGB channel reaches full intensity.

With `map_details` enabled, positions fade with age at every zoom. Collect
up to `trail_points` samples (64) across `trail_duration_seconds` (120) even
while zoomed out. Draw trails only at runway zoom, beneath aircraft at less
than 25% intensity. Drop trails with stale positions.

### Color and airport overrides

[Airline definitions](../feederboard/core/identity.py) separate display accents
from logo colors. `airline_color_overrides` changes rows, stripes, arrows and
map dots without altering logos. `airport_overrides` maps ICAO or IATA keys
to three- or four-character labels without changing stored data.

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

## Airline-logo assets

Initialize the [airline-logos submodule](https://github.com/Jxck-S/airline-logos)
before building. The renderer can use any ICAO-named PNG in
`feederboard/core/assets/airline-logos/flightaware_logos/`.

When a flight has no airline logo, the renderer derives the aircraft
manufacturer from its ICAO type designator and shows a bundled corporate logo
or compact manufacturer wordmark in the same area.
Flights identified by distinctive U.S. military operator codes or callsigns
show the Air Force, Army, Navy, Marine Corps, Coast Guard, or Space Force mark
in that area before the manufacturer fallback is considered. The operator-code
mappings follow the FAA's
[Contractions order](https://www.faa.gov/regulations_policies/orders_notices/index.cfm/go/document.current/documentNumber/7340.2).
Those logos remain the property of their respective owners and are included
for operator and aircraft identification in this flight-tracking display. See
the source repository's
[usage notice](https://github.com/Jxck-S/airline-logos).

## Display adapter

`PanelDisplay` imports hardware libraries only in panel mode. It displays
a waiting screen until positions arrive and blanks both panels on exit.
`--once` exits after the first available aircraft frame or the first frame
of a fixed map or list.

### Raspberry Pi panel mode

Follow [panel setup](SETUP.md#led-panels). The `panel` extra pins the
[RGB matrix driver](https://github.com/hzeller/rpi-rgb-led-matrix) in
[pyproject.toml](../pyproject.toml). Its Python bindings build from source
with CMake and Cython. [requirements-panel.txt](../requirements-panel.txt)
also applies [constraints-panel.txt](../constraints-panel.txt).

Use only one panel process at a time. The driver uses `drop_privileges=False`
so the app retains the launching user’s permissions for cache and config
access. Run the service under an unprivileged account with device access.

Default wiring uses two 64×64 panels chained horizontally on the first
Adafruit Triple LED Matrix Bonnet output. Set `chain_length=2`, `parallel=1`,
direct ABCDE addressing, normal orientation, `regular` GPIO mapping and RGB
channel order. The single-panel HAT uses a different mapping. See
[Adafruit’s mapping guidance](https://learn.adafruit.com/adafruit-triple-led-matrix-bonnet-for-raspberry-pi-with-hub75/testing-install).

Rendered frames are bulk-copied through Pillow into an offscreen canvas and
presented with `SwapOnVSync`. The returned canvas is reused for the next frame.
The native driver continuously scans the LEDs independently of the app's scene
update rate. Brightness/night schedules remain in the shared renderer, so driver
brightness stays at 100% and dimming is not applied twice. Shutdown blanks both
buffers directly and releases the matrix, whose destructor stops the refresh
thread, sends a final blank frame, and releases GPIO. Shutdown skips a final
VSync swap because a stalled refresh thread cannot complete it. Mode or
LED-setting changes close the old adapter before creating a new one. Other
settings reuse it.

See [LED settings](../feederboard.example.yaml) for GPIO slowdown, PWM depth,
dithering and channel order. On Pi 5, PIO uses less CPU and RIO favors speed.
Select RIO with `--no-led-rp1-pio`. Measure scan rate on the installed panels
while adjusting color depth.

```sh
.venv/bin/python -m feederboard --display panel --led-show-refresh-rate --led-pwm-bits 8
```

#### GPIO access for RIO

RIO needs read and write access to `/dev/gpiomem0`. On Raspberry Pi OS, check
that the service user belongs to `gpio` and that the device is writable by
that group. A local `/etc/udev/rules.d/99-com.rules` can shadow the packaged
rule that normally grants access. If the device is root-only, install the
Feederboard rule from the repository root.

```sh
sudo install -m 0644 systemd/99-feederboard-rio.rules /etc/udev/rules.d/99-feederboard-rio.rules
sudo udevadm control --reload
sudo udevadm trigger --action=add --subsystem-match=gpiomem0 --sysname-match=gpiomem0 --settle
```

The rule can stay installed while PIO is active. Select the backend in
`feederboard.yaml` and restart the service to apply the selection.

#### Pi 5 restarts with PIO DMA errors

If the service is active but frames stop after a restart, check the kernel
journal for `dma2chan0 failed to stop`, `is non-idle` or `DMA bounce interrupted`.
A stuck DMA channel can block driver initialization. See [kernel issue #7642](https://github.com/raspberrypi/linux/issues/7642)
and the [DMA abort fix](https://github.com/raspberrypi/linux/pull/7654).

Use a Raspberry Pi OS kernel containing the fix and reboot. Check `uname -r`,
restart the service twice and verify that frame counts advance in
`feederboard-status.json` without new DMA errors.

#### Panel color test

Stop the running panel process before testing.

```sh
.venv/bin/feederboard-panel-test --config feederboard.yaml --led-show-refresh-rate
```

It shows the labeled `RED`, `BLUE`, and `GREEN` channel swatches, followed by
full-screen, full-intensity red, blue, green, and white. Each scene remains on
the panels for five seconds. The labels describe the framebuffer channel being
energized, so a `RED` section that physically appears blue means the red and
blue channels are swapped. The panels clear after the sequence or on Ctrl+C.
The diagnostic reads the same LED settings as the app, including CLI overrides.
It does not start the receiver, web server, or API workers. Its swatches remain
full-intensity regardless of configured brightness/night schedules.

## Web control panel

See [browser controls](SETUP.md#browser-controls) to enable the LED server.
It requires a token for non-loopback binds. Successful login sets an HttpOnly,
same-site cookie for 30 days. Changing `web_token` invalidates sessions.
Use an SSH tunnel across untrusted networks. Settings responses omit secrets.
Blank password fields keep their values unless explicitly cleared.

- Switching off the screen blanks the frame. Stopping gathering disconnects
  SBS or replay and stops queued lookups. An in-flight request may finish.
  The control panel stays available. See [operating hours](#operating-hours).
- **Save and apply** uses the [shared YAML writer](#yaml-configuration-and-comment-preservation).
  It rejects stale revisions and restarts workers in-process. Aircraft and
  rotation reset. Observation totals survive until process exit.
- Session statistics cap unique aircraft and callsigns at 65,536 each.
  Provider counters persist in SQLite. The nearby-flight table is cache-only.
- Reconnect after changing the listener or token. If the server is disabled,
  enable it again through YAML and restart. A replay with web controls enabled
  keeps the process available at EOF.

### Remote telemetry and trails

Authenticated `GET /api/state` exposes cached telemetry in `status.flights`.
`hex_id` is the stable aircraft key. `list_flight` uses the display list alias,
and `airline_icao`, `logo_key`, `manufacturer_key`, and `service_key` identify
the same local artwork choices used by the display. Logo keys are bare identifiers.
The LED control server does not serve artwork. Rows include
`aircraft_type`, `registration`, raw `origin`/`destination`, `latitude`/`longitude`,
`altitude_ft`, `speed_kts`, `track_deg`, `vertical_rate_fpm`, `on_ground`,
`distance_nm`, `bearing_deg`, and ISO-8601 `last_seen`/`position_seen` timestamps.
Unknown or non-finite telemetry is JSON null. Bearings and tracks are degrees
clockwise from true north. `color` is the three-channel RGB display accent,
including local overrides. Serialization performs no provider lookups. Nearest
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
snapshots globally. An expired cursor safely resets. Trails include all positions
still cached by the tracker, independent of map-details and display filtering,
and initiate no metadata or provider requests. Untracked aircraft return 404.
The companion should retain its last trail. Malformed queries return 400.

### Flighty priority companion

The [Mac companion](https://github.com/whatshisface/feederboard-remotes)
authenticates with `web_token` as a Bearer token. `GET /api/state` returns
`config.friends_flights`, `config.priority_flights` and an integer `revision`.
`POST /api/config` accepts a revision-checked patch for up to 256 friends
and expirations. Standing priorities are independent. Saving restarts workers.
Expiration takes effect during selection without a write. Stale revisions
return HTTP 400 with `Configuration changed` and invalid credentials return 401.

## Full-screen flight board

`feederboard-screen` binds to loopback on `screen_port` (8081). It serves
bundled HTML, scripts, styles and logos, with a separate tile cache. It uses
core directly and runs independently of the LED renderer, web controls and
status file. See [screen controls](SCREEN.md) and the [kiosk launcher](#kiosk-launcher).

The owner thread polls `FlightTrackingSession` and publishes immutable JSON
twice per second. HTTP threads read those bytes for `/api/board` and queue
tracking commands. Only the owner touches tracking state and its SQLite
connection. Logo paths require three uppercase ICAO letters and must resolve
inside the logo directory. Tile requests use validated `/tiles/z/x/y.png` paths.

The browser polls once per second. After five seconds without a fresh snapshot,
clear rows, aircraft, trails and selection, retain the basemap and keep retrying.
Screen schedules blank the board independently of data gathering.

### Background lookups

- `list_api_lookups` submits eligible flights in priority and distance order
  across pages. Only the displayed list and swipe previews move ordinary
  hex-only entries to the end.
- `map_api_lookups` limits candidates to `closest_count` inside the configured
  effective radius. A radial match can fall outside the shorter viewport axis.
  Browser pan and zoom do not change those bounds.
- Reconcile candidates with fresh snapshots before submitting to the bounded
  128-entry queue. Skip submissions while the screen or gathering is off,
  during replay and in disabled phases. Use core for limits and fallback.

### Rotation and paging

`screen/scenes.py` alternates map and list using a monotonic clock. Skip
zero-duration phases. With both disabled, blank the board. Advance one
`map_zoom_levels` entry per map visit. Fixed map uses the first zoom.
`scene: single` selects automatic rotation. A browser refresh or tracking
session restart preserves the rotation epoch.

List visits begin at page one. Automatic and fixed lists use
`screen_page_seconds` (12 by default, range 1–300). The list phase can end
before all pages appear. Rows use 82, 72 or 64 CSS pixels depending on width.
Allow 12 pixels of bottom padding and 8 above the page indicator. Keep row
identities stable between boundaries, update telemetry live and remove stale
aircraft immediately. Preserve the carrier’s map color on priority numbers.

### Touch and gesture handling

Board touches pause rotation and paging until 60 seconds after the latest
activity. Configuration events neither start nor extend the hold. Pointer
down and up send authenticated `POST /api/interaction` with an empty JSON
object. Movement extends the browser deadline immediately and updates the
backend at most once per second. `BoardServer` coalesces timestamps. The owner
calls `ScreenRotation.pause()` and shifts the epoch by the actual hold time.
An overdue page advances when the hold expires. The hold survives session restarts
and clears on process exit. Telemetry and manual gestures continue throughout.

| Gesture | Recognition and effect |
| --- | --- |
| Tap | Capture identity at pointer-down so a live row replacement cannot retarget it. Reject drags over 16 CSS pixels and canceled or multi-touch gestures. |
| Page | Capture on the list with `touch-action: pan-y`. Require 48 pixels horizontally and 1.5 times vertical travel. Wrap pages and reset the page deadline. |
| Change scene | Both fingers move in parallel by 80 pixels each and 1.5 times vertical travel. Left advances, right reverses. Consume both pointers through release. |
| Pinch | Separation changes by more than 20% with a 24-pixel minimum tolerance. Sample both pointers per animation frame. Once classified, never change scene during that gesture. |

`POST /api/mode` accepts map or list and direction ±1. A 16-command queue
preserves monotonic IDs. The owner calls `ScreenRotation.choose()`, starts
the phase under the hold and publishes `scene.manual_request_id`. Ignore
stale acknowledgments and time out after five seconds. Manual map visits
advance or reverse zoom. Fixed scenes resume after the hold. Disabled views
stay disabled. Gestures never rewrite YAML or submit flight selections.

Keep outgoing rows stable and previews inert while sliding. Two-finger previews
start after 16 pixels of parallel travel. Follow mean displacement and use
`ScreenRotation.neighbors()` to preview zoom and phase without advancing either.
Isolate scene previews in a shadow root. Reuse map canvas and cached tiles or
render page one from current flight data. Keep the menu and detail panel fixed.

Settle over 220 ms unless reduced motion is enabled. Defer automatic paging
until settling completes. Commit a scene only after animation and backend
acknowledgment. Revert on cancellation, timeout or failure. Clear previews on
pinch, resize, stale data, configuration entry and schedule blanking.

### Touchscreen configuration

The top-center 112×56 CSS-pixel target reveals a menu icon for eight seconds.
Keyboard focus also reveals it. Opening the modal cancels gestures, preserves
selection and makes the background inert. Keep polling, rotation and paging
active behind it. Isolate opening and closing input from the board. Keep
configuration reachable during scheduled blanking.

`screen/settings.py` allows display, map, timing, location, filters, standing
priorities and the friends logo filename. Exclude secrets, receiver and
listener settings, arbitrary paths and hardware. `GET /api/settings` returns
values, form descriptors, revision and a server instance identifier.
`POST` checks loopback Host, same origin, token and a 16 KiB JSON
patch. Reject stale revisions and server instances with 409. Keep the draft
visible on failure.

Save only changes via `ControlState.update_config()`. Keep that control object
across session restarts. Preserve observation totals and the rotation epoch
while tracked aircraft rebuild. Keep port and tile resources fixed for the
process lifetime. Constrain focus to the dialog. Support hardware and on-screen
keyboards, with Escape dismissing the keyboard before the dialog.

### Touch-selected flight details

`screen/detail.js` tracks one Mode S hex across pages, scenes and viewport
changes. The `detail_flights` pool keeps a fresh selection available even
if filters hide it, without adding those flights to enrichment or display
candidates. Drop the selection on stale position, stale board snapshot,
dismissal or reload. Schedule blanking hides it with the display.

Reserve the panel’s measured height with `ResizeObserver` and 8 pixels of
vertical padding per side. Keep map scale and pan when recentering above it.
Mark the selected row and icon. Overlapping map targets choose the nearest
visible, fresh icon within 24 pixels. The close button has a 48-pixel target.

Use the same [flight identity](#flight-identity) and telemetry as the board.
For city labels prefer bundled municipalities, then airport names, then
codes. Omit absent data, units, empty sections and duplicate registrations.
Keep From or To on a lone endpoint. Missing logos fall back to airline text.
Military identities retain service styling.

Only a row, icon or keyboard selection posts a hex to `/api/selection`.
Check loopback Host, same origin, ephemeral page token, bounded JSON and a
fresh displayed target. Refresh the token from `/api/board` response headers.
Deduplicate in a 32-entry queue drained by the owner into `refresh_selected()`.

The core reuses complete, unexpired local metadata. For missing or expired entries,
incomplete routes or unresolved carriers, the dedicated selection worker checks
enabled LAN peers first, then configured Airframes. Peer lookup works without a
provider key. If the metadata still needs a refresh, FR24 is the only paid
fallback and requires both the enable flag and an API key. FR24 uses the same
observed-hex and registration matching and provider error handling as ordinary lookups. The worker respects
gathering and screen controls, shutdown, and replay suppression. Periodic usage
checks run through the ordinary enrichment worker.

**Without configured Airframes, explicit selections can bypass FR24 result
limits and the rolling credit gate.** With Airframes configured, both limits
apply. Count all paid requests, results and errors in SQLite. The bounded
selection queue deduplicates work and backs off on failure. A route-only repair
without Airframes preserves the known route fields and expiry. Provider
replacements use the [category caps](#cache-lifetimes). Deliver updates through normal polling.

### Browser map

`screen/map.js` uses raster XYZ tiles and Web Mercator for both tiles and
all overlays, avoiding map/aircraft alignment drift. `map_radius_miles / zoom`
is the horizontal half-width in statute miles at the observer's latitude.
Vertical extent follows viewport aspect. The tile zoom is capped at 17 and
Mercator latitude at ±85.0511°. Ground scale varies away from the center as
expected for Mercator. Longitude wrapping handles the antimeridian.
There is no map library or CDN dependency.

Pan after a 16-pixel drag starting on empty map space. Pinch around the current
center. Store pan in zoom-zero Mercator coordinates relative to the observer
and clamp zoom to 0–17. Apply one camera to tiles, runways, trails, aircraft,
hit targets and the location dot. Reset manual adjustments when the map hides
or a new visit or configured radius begins.

Capture pointers on the map with `touch-action: none`. Clear gesture state
on blur, cancellation, hiding and resize. During gestures use
`requestAnimationFrame` to transform the tile layer and redraw overlays.
Request tiles for the final viewport after release. Keep icon sizes constant.

Aircraft icons rotate with SBS ground track clockwise from north. Unknown
track points north. Use a helicopter for explicitly listed ICAO types and a
plane otherwise. `screen/presentation.py` uses the same marketed carrier,
military-service override, configured airline colors, and brightest-channel
normalization as the LED map, without importing the LED package. All fresh,
filtered flights in the viewport are drawn.

With `map_details`, core trail samples from `trail_points` and
`trail_duration_seconds` draw as 2.25-pixel airline-colored paths at 55% opacity
beneath the icons at every zoom. Icons fade with position age. A small dot
marks the observer. Keep the map free of flight labels and status text.

Major runway overlays use the same bundled OurAirports runway endpoints as LED
maps, currently 49 major U.S. airports. They draw at actual projected positions
and length with a bright 3-pixel stroke and 6-pixel dark outline above the dim tiles.
Coverage outside that set depends on the basemap. Runway names and labels are not added.

#### Tile cache

The [OpenTopoMap](https://github.com/der-stefan/OpenTopoMap) basemap is
grayscale, inverted and dimmed by `screen_map_brightness` (default 45%).
Keep visible credit in `screen_map_attribution` aligned with the configured
HTTPS XYZ source. Keep the provider URL out of public snapshots. Request
only visible tiles, including visible previews.

`screen/tiles.py` lazily opens `screen_map_cache_file`, a separate SQLite database
with namespaces derived from the tile template. Requests have an identifying
User-Agent, at most four upstream downloads, deduplication, and a 512 KiB image
limit. Persistent storage retains the `screen_map_cache_max_tiles` most recently
used images (16,384 by default), across all source namespaces.
`screen_map_cache_seconds` defaults to 365 days (31,536,000 seconds) from
download or successful revalidation. Zero restores provider freshness headers with a seven-day
fallback when absent. The override still honors no-store and no-cache.
Must-revalidate/proxy-revalidate restrict stale-on-error after local expiry.
ETag/Last-Modified conditional validation occurs when the local lifetime expires.
The configured lifetime is also returned to Chromium as the remaining max-age.
Changing either cache setting requires a backend restart. These process-lifetime
resources are excluded from the touchscreen overlay.

Use the `fetched` timestamp to apply lifetime changes without refreshing age
on reads. Prune least recently used rows on open and after writes. Capacity
limits row count. Cool down failed tiles for a minute. Serve
stale tiles during outages only if policy permits, otherwise leave the dark
background visible. Tile requests consume no flight results.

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
read-only mounts for the location directory and the bundled relay.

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
install the Python binding if needed.

```sh
sudo apt install python3-dbus
```

When running `feederboard-screen.service`, install the optional Polkit rule from
the checkout with administrator privileges.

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

## Services and kiosk

Use the [service installers](SETUP.md#start-on-boot). Both the
[LED unit](../systemd/feederboard.service.in) and
[screen unit](../systemd/feederboard-screen.service.in) run from the checkout
under an unprivileged account, wait for `network-online.target` and restart
on failure. They use `.venv/bin/python` and `feederboard.yaml` relative to
the checkout. Allow 30 seconds for LED shutdown and 45 for screen cleanup.
The screen backend tracks flights independently of the graphical session.

### Passwordless service restart

Both installers grant the unit’s service account passwordless restart of its
own unit via `sudo -n /usr/bin/systemctl restart feederboard` or the screen
equivalent. The `.service` spelling also works. Other units, commands and
extra arguments retain normal authorization. Plain `systemctl` uses Polkit.

To grant restart access independently without changing or restarting a unit,
run the matching command.

```sh
sudo sh systemd/install-feederboard-restart-permission.sh feederboard
# For the screen backend instead:
sudo sh systemd/install-feederboard-restart-permission.sh feederboard-screen
```

The installer defaults to the user invoking sudo. Supply a second argument
for another local username, required when invoked directly as root. It accepts
only these units and simple lowercase usernames, rejects UID zero, checks
the fragment with `visudo -cf` and installs it atomically with mode 0440.
Keep the unit root-owned and `User=` unprivileged because the checkout is
user-writable. Remove the corresponding `/etc/sudoers.d/feederboard-restart-UNIT-USERNAME`
file to revoke a grant. Reinstalling grants it again. Grants for other accounts
persist until removed.

`tests/test_service_restart_permission.py` redirects installation to a
temporary directory and uses the real `visudo` parser when available.

### Kiosk launcher

See [Chromium kiosk setup](SETUP.md#chromium-kiosk). `scripts/screen-kiosk.sh`
runs inside the graphical user’s Wayland session and uses a session lock.
It waits for backend readiness, launches Chromium with
`--ozone-platform=wayland --kiosk` and reopens it after exit. Stop the launcher
with Ctrl+C or SIGTERM to leave the backend running. A backend restart
reconnects the open page.

The isolated profile lives in `~/.config/feederboard-screen/chromium`. The
launcher disables background networking and uses the basic password store
to avoid unattended keyring prompts. Screen blanking belongs to the compositor.

| Override | Browser launcher only |
| --- | --- |
| `SCREEN_CONFIG` | YAML file containing `screen_port` |
| `SCREEN_PORT` | Destination port, overriding YAML |
| `SCREEN_PYTHON` | Interpreter for configuration and readiness checks |

Use YAML or a systemd override for backend settings. Browser logs append to
`~/.local/state/feederboard-screen/{chromium,launcher}.log` with XDG overrides
respected. Backend logs go to `journalctl -u feederboard-screen`.

## LAN peer cache sharing

See [peer setup](SETUP.md#share-caches-between-boards). `FlightTrackingSession`
owns the cache server, discovery and bounded clients in `core/peer_cache.py`.
`core/peer_protocol.py` authenticates messages. `core/peer_records.py` validates
records and imports them with parameterized SQL in one transaction. The wire
protocol exposes no writes, configuration, provider calls or shared files.

### Discovery

The `_feederboard._tcp.local.` service keeps its cache port and version/node TXT
fields. When web controls are enabled on a non-loopback bind, it also publishes
`web_port` and, for a specific bind address, `web_host`. For `0.0.0.0`, clients
use the service's resolved addresses with `web_port`. Disabled or loopback-only
web controls publish neither field. API clients must not use the cache port or
assume a default API port when these fields are absent. No tokens are published.
Configuration changes recreate the tracking session and its advertisement.

`board_name` defaults to `Feederboard`. Remote apps can save it through
`POST /api/config`. The next tracking session advertises the new name using
Bonjour. Names are trimmed and may contain 1–63 UTF-8 bytes without control
characters. Bonjour resolves duplicate names while the node TXT field keeps
each board's cache identity stable.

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

Serving checks stop, shutdown and configuration revision independently of
gathering and display state. A new revision revokes the listener before
settings take effect. Gathering changes briefly reopen the listener while
the tracking session restarts.

A query asks for at most one callsign, one Mode S hex, and four airport codes.
Clients query up to eight endpoints in parallel with four workers. Requests use
numeric unicast LAN IPv4 addresses. No DNS names, URL paths, proxies or redirects
are accepted. Each body is limited to 32 KiB, connection/body waits are bounded,
and the server admits at most eight handler threads. Peer failures fall through
to existing lookup policy without becoming API-error pixels. Missing peer
flight/aircraft information is retried at most once per 30 seconds per resolver
key. The enrichment worker retains its normal bounded queues/backoff.

- Flights retain carrier, commercial number, codeshares, route and provider
  attribution. A new import keeps the earliest of the supplier's expiry, the
  configured local lifetime, and the local category cap. A partial local route
  may gain nonconflicting endpoints and keep its existing identity and earlier
  expiry. Imports of flight and airport records set the local update time when
  they add or change data.
- Aircraft metadata is requested by exact Mode S hex. Only records in the
  supplier's verified aircraft cache are exported. Imports preserve the original
  aircraft timestamp and fill missing fields without overriding conflicting
  verified local values. Aircraft verification depends on the supplier’s records.
  Flight-cache records cannot inject registration or hex into this permanent
  cache. Observed/local provider aircraft updates retain normal precedence.
- Airports share canonical ICAO keys, IATA labels and bounded printable names.
  Queries can use either ICAO or IATA. Imports retain canonical keys. Missing
  names can be filled only if labels agree. Local overrides are never exported.
  Aircraft and airport entries retain the existing permanent-cache policy.

SQLite tables hold a stable random node ID per cache database and
`peer_provenance` (kind/key, origin node, receipt time). Shared cache files share
that identity. Relays preserve the source node, flight expiry and
aircraft timestamp. Re-sharing cannot rejuvenate data. Provenance for an entry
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
time. The token is never sent or advertised. Responses without valid
signatures are discarded before parsing or database access.

A 60-second clock-skew window and bounded, locked nonce cache reject live request
replays. Unexpired nonces are not evicted to make room. The service refuses new
requests at capacity. Restart loses this in-memory replay history, but requests
are read-only and response replay still requires the new client's nonce. Boards
should keep system clocks synchronized. JSON rejects duplicate keys/nonfinite
numbers, and schema validation rejects extra fields, unsolicited identities,
wrong versions, invalid timestamps, executable values and oversized strings.
Entire response batches are validated before import. A malformed aircraft or
airport cannot cause a partial flight write.

The protocol authenticates messages without encrypting callsigns or routes.
Treat discovery as an untrusted source of candidates. Configure `peer_addresses`
for static queries when multicast is unavailable.

Every token holder can sign data or impersonate a group member. Authentication
and validation prevent outsider forgery and SQL/code injection, but cannot
prove that a plausible route or registration is true. A compromised trusted
board can supply plausible false data and requires group-token rotation. Use
per-node certificates/revocation and an encrypted transport if that trust model
is insufficient. Never reuse `web_token` or provider credentials as `peer_token`.
The peer token is redacted from control snapshots and absent from touchscreen
settings. Existing authenticated LED web controls may change it but never read
its stored value. Configuration defaults remain opt-in, without a preset secret.

Boards can make duplicate paid requests on simultaneous misses. Status
snapshots expose peer counts and served, queried, imported and failed totals
without payloads or authentication material.

### Cache synchronization

`.venv/bin/feederboard-sync --config feederboard.yaml` pulls records without
advertising or starting receiver, provider or usage workers. It requires
`peer_token` and can run while either front end uses the database. It works
with automatic sharing or gathering disabled and leaves settings untouched.

Configured addresses and mDNS candidates are used by default. `--peer IPv4:port`
is repeatable and replaces that selection, disabling discovery for the command.
`--discovery-seconds` controls the initial mDNS wait (default 3, range 0-30).
`--timeout` sets each peer's total budget (default 300 seconds, range 0.1-3600).
An additional 10,000-page cap prevents unbounded scans. Requests are paced no
faster than one per 50 ms per peer, leaving replay-cache room for normal traffic.
Each network request retains an absolute deadline of at most two seconds.

The authenticated `/v1/cache/scan` operation accepts only `kind`, `after` and
`limit`, for one of flights/aircraft/airports. SQL tables and conditions are
selected from fixed internal mappings. Cursor values use bound parameters and
strict identifier validation. Pages use ascending unique keys, at most 16 rows,
and a continuation cursor equal to the last enumerated key. Flights must be
unexpired/current-version and aircraft verified. Invalid local records may be
omitted while enumerated keys still advance the cursor. Each page has its own
read-only SQLite snapshot. New keys inserted behind a cursor may require
a later run. Unicode-heavy pages shrink further to fit the 32 KiB wire limit.

Signatures bind requests and responses to their endpoint. Require a consistent
authenticated node ID throughout each transfer. Skip duplicate addresses for
nodes already synchronized.

Every page is fully validated before import, with strict key order, continuation,
record count, category and canonical airport-key checks. Imports use the existing
transactional conflict/expiry/provenance rules. No known conflicting local
metadata is overwritten and flight expiry is never extended. Empty tables and
already-present records complete successfully. Each page commits independently.
If a later request fails, prior imports remain and rerunning safely fills gaps.
The command does not upload local records, synchronize deletions, share budgets,
or make any external API calls.

JSON output reports endpoint/node, completion/error/duplicate status, page counts,
received/imported counts by category, and discovery errors. Payloads and secrets
are not printed. Exit status is 0 when at least one peer completed and there were
no peer failures, 1 for missing peers or failed/partial sync, 2 for invalid
configuration or arguments, and 130 for Ctrl+C.

### Sync deadline diagnostics

The per-peer timeout includes pacing and all pages. A large cache may
require `--timeout 600`. Each request gets at most two seconds or the
remaining transfer budget, whichever is shorter. Retain completed pages
and rerun after a partial failure.

| `error_code` | Meaning |
| --- | --- |
| `peer_timeout` | The total transfer deadline expired, including during a partial read. |
| `timeout` | One request timed out. |
| `connection` | Transport failed. |
| `http` | The server returned a non-200 status. |
| `authentication` | Response signature verification failed. |
| `protocol`, `validation` | The message or record failed validation. |
