#!/usr/bin/env bash
# Install for the current desktop user. Requires desktop autologin for startup at boot.
set -euo pipefail
repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if (( EUID == 0 )); then
    echo 'Run as the desktop user, without sudo.' >&2
    exit 1
fi
python3 - "$repo_dir" <<'PY'
import os
from pathlib import Path
import sys

repo = Path(sys.argv[1])
launcher = repo / 'scripts' / 'screen-kiosk.sh'
# Desktop Entry Exec quoting differs from shell quoting; percent escapes twice.
quoted = str(launcher).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%')
exec_value = ('"' + quoted + '"').replace('\\', '\\\\')
autostart = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'autostart'
autostart.mkdir(parents=True, exist_ok=True)
target = autostart / 'feederboard-screen.desktop'
target.write_text(
    '[Desktop Entry]\nType=Application\nName=Feederboard flight display\n'
    'Comment=Chromium kiosk for the Feederboard systemd backend\n'
    f'Exec={exec_value}\nTerminal=false\n'
    'StartupNotify=false\n', encoding='utf-8')
print(f'Installed {target}')
print('The browser will start at the next desktop login. Enable desktop autologin for boot startup.')
print(f'Install the Python backend service first: sudo {repo / "systemd/install-feederboard-screen-service.sh"}')
print(f'Launch now from a desktop terminal: {launcher}')
print(f'Disable autostart by removing {target}')
PY
