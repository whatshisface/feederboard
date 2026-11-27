#!/bin/sh
# Install the full-screen backend service for the current Pi checkout.
set -eu
repository_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
unit_file="$repository_dir/systemd/feederboard-screen.service"
if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi
install -D -m 0644 "$unit_file" /etc/systemd/system/feederboard-screen.service
sh "$repository_dir/systemd/install-feederboard-restart-permission.sh" \
    feederboard-screen "$(sed -n 's/^User=//p' "$unit_file")"
systemctl daemon-reload
systemctl enable feederboard-screen.service
systemctl restart feederboard-screen.service
systemctl --no-pager --full status feederboard-screen.service
