#!/bin/sh
# Render and install one of the two Feederboard system units.
set -eu

case "${1:-}" in
    feederboard|feederboard-screen) service=$1 ;;
    *) echo 'Choose feederboard or feederboard-screen.' >&2; exit 1 ;;
esac
shift
if [ "$#" -gt 1 ] || [ "$(id -u)" -ne 0 ]; then
    echo "Usage: sudo install-$service-service.sh [username]" >&2
    exit 1
fi
service_user=${1-${SUDO_USER:-}}
case "$service_user" in
    ''|*[!a-z0-9_-]*|[0-9-]*)
        echo 'Specify a lowercase local username (defaults to the user invoking sudo).' >&2
        exit 1 ;;
esac
if ! service_uid=$(id -u "$service_user") || [ "$service_uid" -eq 0 ]; then
    echo 'Choose an existing, non-root user.' >&2
    exit 1
fi

# The suffix preserves any trailing whitespace in command substitution.
checkout=$(CDPATH= cd -P -- "$(dirname -- "$0")/.." && printf '%s/.' "$PWD")
checkout=${checkout%/.}
case "$checkout" in
    *[[:cntrl:]]*|*[[:space:]\\])
        echo 'The checkout path cannot contain control characters or end in whitespace or a backslash.' >&2
        exit 1 ;;
esac
if [ ! -x "$checkout/.venv/bin/python" ] || [ ! -f "$checkout/feederboard.yaml" ]; then
    echo 'Set up .venv and feederboard.yaml in the checkout before installing the service.' >&2
    exit 1
fi

unit=$service.service
rendered=$(mktemp)
trap 'rm -f "$rendered"' EXIT
trap 'exit 1' HUP INT TERM
# WorkingDirectory accepts spaces literally. Double percent signs for systemd,
# then escape sed replacement characters before substituting the checkout.
directory=$(printf '%s' "$checkout" | sed 's/%/%%/g; s/[\&|\\]/\\&/g')
sed -e "s|@SERVICE_USER@|$service_user|" -e "s|@CHECKOUT@|$directory|" \
    "$checkout/systemd/$unit.in" > "$rendered"

sh "$checkout/systemd/install-feederboard-restart-permission.sh" "$service" "$service_user"
install -D -m 0644 "$rendered" "/etc/systemd/system/$unit"
systemctl daemon-reload
systemctl enable "$unit"
systemctl restart "$unit"
systemctl --no-pager --full status "$unit"
