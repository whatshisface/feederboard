#!/bin/sh
# Install the repository's systemd unit for the current Pi checkout.
set -eu

repository_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
unit_file="$repository_dir/systemd/feederboard.service"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi

install -D -m 0644 "$unit_file" /etc/systemd/system/feederboard.service
systemctl daemon-reload
systemctl enable --now feederboard.service
systemctl --no-pager --full status feederboard.service
