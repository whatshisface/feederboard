# Optional setup

Start with the [demo and receiver settings](../README.md). Run these commands
from the checkout where you created `.venv` and `feederboard.yaml`.

## LED panels

Use two daisy-chained 64×64 panels. On the Pi, install the build tools and driver.

```sh
sudo apt-get install git build-essential cmake python3-dev python3-venv
.venv/bin/python -m pip install -r requirements-panel.txt
.venv/bin/feederboard --display panel
```

Set `display: panel` in YAML to keep this setting. The defaults use `regular`
GPIO mapping, RGB channel order and PIO on a Pi 5. See the
[hardware reference](DEVELOPMENT.md#raspberry-pi-panel-mode) for wiring and timing.

Stop the display or its service before starting another panel process.
Run `.venv/bin/feederboard-panel-test` to check color order and uniformity.
The test runs at full brightness.

## Start on boot

Stop any manually launched instance with Ctrl+C. Choose the installer for
your display. For LED hardware set `display: panel` first.

| Display | Install and start | Follow logs |
| --- | --- | --- |
| LED | `sudo systemd/install-feederboard-service.sh` | `journalctl -u feederboard -f` |
| Browser | `sudo systemd/install-feederboard-screen-service.sh` | `journalctl -u feederboard-screen -f` |

The installer uses the current checkout and the account invoking sudo.
Pass a local username as the first argument to run as another user.
The browser backend runs without a desktop login. To open the browser
automatically, finish the kiosk steps below.

After editing YAML, run `sudo -n systemctl restart feederboard` for LED or
`sudo -n systemctl restart feederboard-screen` for the browser. The installer
grants the service account [restart permission](DEVELOPMENT.md#passwordless-service-restart).
To disable startup use `sudo systemctl disable --now feederboard` or
`sudo systemctl disable --now feederboard-screen`.

If LED restarts hang, see [Pi 5 PIO troubleshooting](DEVELOPMENT.md#pi-5-restarts-with-pio-dma-errors).

## Chromium kiosk

On Raspberry Pi OS with Wayland/labwc, install the browser backend above, then
run these commands from a desktop terminal. Run the scripts as your desktop user.

```sh
sudo apt install chromium
scripts/screen-install-autostart.sh
scripts/screen-kiosk.sh
```

The first script sets up future desktop logins. The second starts the kiosk now.
Enable desktop autologin for unattended boots. To disable browser autostart,
remove `~/.config/autostart/feederboard-screen.desktop`. The backend is independent.
See [screen controls](SCREEN.md) and [launcher options](DEVELOPMENT.md#kiosk-launcher).

## Browser controls

For terminal or LED output, set `web_enabled: true`, restart and open
[127.0.0.1:8080](http://127.0.0.1:8080/) on the same device. The panel shows
feed health, flights and API usage. Display and gathering switches override
the schedule until you choose **Follow schedule** or restart.

For LAN access, set a private `web_token` and `web_host: "0.0.0.0"`, then visit
`http://PI_ADDRESS:8080`. Use a trusted network or an SSH tunnel. Reconnect
after changing the address, port or token.

**Save and apply** also saves active command-line settings. Provider API keys
are written only when explicitly edited. To disable an environment-provided
key, turn off its provider or remove the environment variable and restart.

## Flights and priorities

Friends appear first, followed by standing priorities and then other identified
aircraft. Hex-only entries fill spare list rows. In single view, cached details
favor flights at similar distances. The displayed distance is always real.

```yaml
priority_flights: ["AA123", "UAL456"]
airborne_only: true
max_distance_nm: 40
```

Use `pin` to hold one eligible aircraft in single view. Use `closest_count`
and `single_dwell_seconds` for the rotation size and time per aircraft.
`list_page_count` limits the number of five-row LED pages.

Lists use two-character airline codes and [local aliases](../feederboard/core/assets/airline_list_codes.json).
Single view uses [familiar aircraft names](../feederboard/core/assets/aircraft_type_labels.json).
On the LED board, the airplane on the north-up compass shows the flight's
track. The small arrow beside `DIST` points from the board to the aircraft.
The route below the compass usually shows the city for its main airport.
Major metro areas with several airports use airport-specific labels. Long
routes scroll.
Missing readings stay blank. LED list routes use `DCA→JFK` for two three-character
airport labels, `DCA→` or `→JFK` for one known endpoint, and `DCA↩` for a return.

The optional [Flighty Mac companion](https://github.com/whatshisface/feederboard-remotes)
syncs expiring friends through the LED control panel. Give it the panel address
and token. For a custom friends mark, place an RGBA PNG beside the local YAML
and set `friends_logo` to its filename. Keep private artwork outside the checkout.

## Optional route lookups

No keys are needed for tracking. Add only the providers you want.

| Provider | Environment variable | YAML key |
| --- | --- | --- |
| Airframes | `AIRFRAMES_API_KEY` | `airframes_api_key` |
| Flightradar24 | `FR24_API_TOKEN` | `flightradar_api_key` |
| FlightAware | `FLIGHTAWARE_API_KEY` | `flightaware_api_key` |

Airframes enriches tracked flights first and is outside the app's result budgets.
Airframes data is provided by [Airframes.io](https://airframes.io) and its community of feeders.
**FR24 and FlightAware can incur charges.** Single-flight mode can request
paid fallback for an incomplete route or unresolved carrier. List and map
require `list_api_lookups` or `map_api_lookups` for automatic paid lookups. On the
touchscreen, tapping a flight can request FR24 separately. Without Airframes, explicit taps can bypass
local FR24 quotas. Disable a provider with its `*_enabled` setting.

- `api_hourly_limit` and `api_daily_limit` count returned results. The daily
  limit also caps rolling 24-hour FR24 credits. **Zero means unlimited.**
- FlightAware spending limits default to $1 per UTC day and $9.50 per UTC
  month. **Zero blocks paid calls.** Provider reports can lag. Review the
  [budget rules](DEVELOPMENT.md#health-diagnostics-and-result-budgets) before use.
- Set `operator_name_lookups: true` to learn missing names in single-flight
  view or when selecting a flight on the touchscreen. It tries Airframes,
  Flightradar24, then FlightAware and saves names in the local cache. The two
  paid providers share a five-request cap per UTC day and honor existing limits.

## Share caches between boards

On each trusted board, enable `peer_enabled: true` and set `peer_token` to the
same dedicated secret. Generate one with
`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.

Restart both boards. Allow TCP 8787 and mDNS (UDP 5353) on the LAN.
If multicast is blocked, set `peer_addresses: ["192.168.1.42:8787"]`.
Use different `peer_port` values for multiple processes on one host.

Boards check peers before paid lookups and serve cached records even when
gathering is paused. Messages are authenticated but unencrypted. Only share
with trusted devices. For a one-time pull, run

```sh
.venv/bin/feederboard-sync --config feederboard.yaml
```

Use `--peer 192.168.1.42:8787` to target one board or `--timeout 600` for a
larger cache. See [LAN cache sharing](DEVELOPMENT.md#lan-peer-cache-sharing).
