# Feederboard

Show nearby aircraft on a **browser board**, a **128×64 LED display** or a
**terminal**. Live tracking uses a BaseStation/SBS-1 feed. No API key is required.

## Try the demo

You'll need Git and Python 3.11 or newer. From the repository root, run

```sh
git submodule update --init --recursive
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/feederboard --replay examples/demo.sbs --replay-loop
```

Two simulated flights should appear near Washington National Airport (DCA).
Use a true-color terminal at least 256 columns wide and 64 rows high. Press **Ctrl+C** to stop.

For a smaller screen, try the browser demo and open [the local board](http://127.0.0.1:8081/).

```sh
.venv/bin/feederboard-screen --replay examples/demo.sbs --replay-loop --scene list
```

## Connect your receiver

For a new installation, copy the [starter settings](feederboard.starter.yaml).

```sh
cp -n feederboard.starter.yaml feederboard.yaml
```

Edit `feederboard.yaml`. Set **host** to the receiver's LAN address, or keep
`127.0.0.1` for a receiver on this computer. Check the SBS port (usually
`30003`). Replace **latitude** and **longitude** with your location in decimal
degrees. South and west are negative.

## Choose a display

| Display | Run from the repository root |
| --- | --- |
| [Browser board](docs/SCREEN.md) | `.venv/bin/feederboard-screen` then open [localhost:8081](http://127.0.0.1:8081/) |
| Terminal | `.venv/bin/feederboard --display terminal` |
| [Raspberry Pi LED panels](docs/SETUP.md#led-panels) | Install the panel driver first, then run `.venv/bin/feederboard --display panel` |

Use `--scene list` or `--scene map` to hold a view. Terminal and LED displays
also support `--scene single`. The default `auto` rotates through available views.

For unattended operation, see [start on boot](docs/SETUP.md#start-on-boot).

## Configure

Both commands read `feederboard.yaml` in the current directory. Use
`--config PATH` to select another file. Flags override YAML. Restart after
editing YAML. Browser saves apply immediately and can persist CLI overrides.

| To change | YAML settings |
| --- | --- |
| Rotation | `scene`, `single_duration_seconds`, `map_duration_seconds`, `list_duration_seconds` |
| Flights shown | `airborne_only`, `max_distance_nm`, `priority_flights` |
| Map range | `map_radius_miles` (statute miles), `map_zoom_levels` |
| LED and terminal brightness | `brightness` (0–100), `night_enabled`, `night_brightness` |

Run `.venv/bin/feederboard --help` for common flags or `--help-all` for the
full list. See the [complete YAML example](feederboard.example.yaml) for defaults.
Keep credentials in your environment or local, Git-ignored `feederboard.yaml`.

- [Touch controls, GPS and Wi-Fi](docs/SCREEN.md)
- [Browser controls for LED and terminal](docs/SETUP.md#browser-controls)
- [Flight filters, priorities and labels](docs/SETUP.md#flights-and-priorities)
- [Optional routes and API spending limits](docs/SETUP.md#optional-route-lookups)
- [Share cached data between boards](docs/SETUP.md#share-caches-between-boards)

## Troubleshooting

- **No flights** — Check the receiver address, SBS port and filters. Aircraft need
  a position from the last 60 seconds by default. Try the demo to check rendering.
- **Blank panel** — Check brightness, operating hours and display overrides.
  Stop the panel service before running another panel process.
- **Corner indicator** — Red means disconnected, amber means a quiet feed and
  magenta means an API error or exhausted budget.
- **Missing logos or offline aircraft details** — Run `git submodule update --init --recursive`.

Run `.venv/bin/feederboard --diagnose` to read local LED status without starting
the display. For service logs, see [start on boot](docs/SETUP.md#start-on-boot).

[Development and tests](docs/DEVELOPMENT.md) · [Data](feederboard/core/assets/README.md) · [Logos](docs/DEVELOPMENT.md#airline-logo-assets)
