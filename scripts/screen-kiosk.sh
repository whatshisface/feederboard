#!/usr/bin/env bash
# Browser-only launcher; the Python backend runs as feederboard-screen.service.
set -euo pipefail
repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_dir"
python_bin=${SCREEN_PYTHON:-"$repo_dir/.venv/bin/python"}
config_file=${SCREEN_CONFIG:-"$repo_dir/feederboard.yaml"}
state_dir=${XDG_STATE_HOME:-"$HOME/.local/state"}/feederboard-screen
profile_dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/feederboard-screen/chromium
if [[ -z ${WAYLAND_DISPLAY:-} || -z ${XDG_RUNTIME_DIR:-} ]]; then
    echo 'Run this launcher inside the Wayland desktop session.' >&2
    exit 1
fi
if (( $# )); then
    echo 'Configure backend options in feederboard.yaml or the systemd service, not the browser launcher.' >&2
    exit 1
fi
if [[ ! -x "$python_bin" ]]; then
    echo "Python environment missing: $python_bin; install the app first." >&2
    exit 1
fi
# Read the same YAML port as the service unless the browser address is overridden.
if [[ -z ${SCREEN_PORT:-} ]]; then
    screen_port=$("$python_bin" - "$config_file" <<'PY'
import sys
from feederboard.core import AppConfig, load_config
print(AppConfig(**load_config(sys.argv[1], required=True)).screen_port)
PY
)
else
    screen_port=$SCREEN_PORT
fi
if [[ ! "$screen_port" =~ ^[0-9]+$ ]] || (( 10#$screen_port < 1 || 10#$screen_port > 65535 )); then
    echo 'SCREEN_PORT must be between 1 and 65535.' >&2
    exit 1
fi
chromium_bin=$(command -v chromium || command -v chromium-browser || true)
if [[ -z "$chromium_bin" ]]; then
    echo 'Install Chromium before launching the kiosk.' >&2
    exit 1
fi
mkdir -p -- "$state_dir" "$profile_dir"
exec 9>"$XDG_RUNTIME_DIR/feederboard-screen.lock"
if ! flock -n 9; then
    echo 'The screen kiosk is already running.' >&2
    exit 1
fi
browser_pid=
cleanup_browser() {
    if [[ -n "$browser_pid" ]]; then
        kill "$browser_pid" 2>/dev/null || true
        wait "$browser_pid" 2>/dev/null || true
    fi
    browser_pid=
}
trap 'exit 0' INT TERM HUP
trap cleanup_browser EXIT
# Keep the browser in the graphical session. Backend restarts are systemd's job.
while true; do
    if "$python_bin" - "$screen_port" <<'PY'
import sys
from urllib.request import urlopen
try:
    with urlopen(f'http://127.0.0.1:{sys.argv[1]}/', timeout=1) as response:
        if response.status != 200:
            raise OSError('Frontend not ready')
except OSError:
    sys.exit(1)
PY
    then
        "$chromium_bin" --ozone-platform=wayland --kiosk --no-first-run \
            --no-default-browser-check --disable-session-crashed-bubble \
            --password-store=basic --disable-background-networking \
            --user-data-dir="$profile_dir" "http://127.0.0.1:$screen_port/" \
            >>"$state_dir/chromium.log" 2>&1 &
        browser_pid=$!
        wait "$browser_pid" || true
        browser_pid=
    else
        echo 'Waiting for feederboard-screen.service; check journalctl -u feederboard-screen.' >>"$state_dir/launcher.log"
    fi
    sleep 3
done
