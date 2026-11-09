#!/usr/bin/env bash
# Run from the graphical user's session; all frontend arguments may follow this script.
set -euo pipefail
repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_dir"
python_bin=${SCREEN_PYTHON:-"$repo_dir/.venv/bin/python"}
config_file=${SCREEN_CONFIG:-"$repo_dir/feederboard.yaml"}
screen_port=${SCREEN_PORT:-8081}
state_dir=${XDG_STATE_HOME:-"$HOME/.local/state"}/feederboard-screen
profile_dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/feederboard-screen/chromium
if [[ -z ${WAYLAND_DISPLAY:-} || -z ${XDG_RUNTIME_DIR:-} ]]; then
    echo 'Run this launcher inside the Wayland desktop session.' >&2
    exit 1
fi
if [[ ! -x "$python_bin" ]]; then
    echo "Python environment missing: $python_bin; install the app first." >&2
    exit 1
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
server_pid=
browser_pid=
cleanup_children() {
    for child_pid in "$browser_pid" "$server_pid"; do
        if [[ -n "$child_pid" ]]; then
            kill "$child_pid" 2>/dev/null || true
        fi
    done
    for child_pid in "$browser_pid" "$server_pid"; do
        if [[ -n "$child_pid" ]]; then
            wait "$child_pid" 2>/dev/null || true
        fi
    done
    server_pid=
    browser_pid=
}
trap 'exit 0' INT TERM HUP
trap cleanup_children EXIT
# This supervisor remains in the graphical session, retaining Wayland credentials.
while true; do
    "$python_bin" -m feederboard.screen --config "$config_file" \
        --screen-port "$screen_port" "$@" >>"$state_dir/server.log" 2>&1 &
    server_pid=$!
    ready=false
    for (( attempt=0; attempt<60; attempt++ )); do
        if ! kill -0 "$server_pid" 2>/dev/null; then
            break
        fi
        if "$python_bin" - "$screen_port" <<'PY'
import sys
from urllib.request import urlopen
try:
    with urlopen(f'http://127.0.0.1:{sys.argv[1]}/', timeout=0.5) as response:
        if response.status != 200:
            raise OSError('Frontend not ready')
except OSError:
    sys.exit(1)
PY
        then
            ready=true
            break
        fi
        sleep 0.5
    done
    if [[ "$ready" == true ]] && kill -0 "$server_pid" 2>/dev/null; then
        "$chromium_bin" --ozone-platform=wayland --kiosk --no-first-run \
            --no-default-browser-check --disable-session-crashed-bubble \
            --password-store=basic --disable-background-networking \
            --user-data-dir="$profile_dir" "http://127.0.0.1:$screen_port/" \
            >>"$state_dir/chromium.log" 2>&1 &
        browser_pid=$!
        wait -n "$server_pid" "$browser_pid" || true
    else
        echo 'Frontend did not become ready; retrying. See server.log.' >>"$state_dir/launcher.log"
    fi
    cleanup_children
    sleep 3
done
