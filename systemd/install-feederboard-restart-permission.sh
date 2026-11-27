#!/bin/sh
# Grant one local user passwordless restart of one Feederboard service.
set -eu

if [ "$#" -gt 2 ]; then
    echo "Usage: sudo sh $0 [feederboard|feederboard-screen] [username]" >&2
    exit 1
fi
case "${1:-feederboard}" in
    feederboard|feederboard.service) unit_name=feederboard.service ;;
    feederboard-screen|feederboard-screen.service) unit_name=feederboard-screen.service ;;
    *) echo "Choose feederboard or feederboard-screen." >&2; exit 1 ;;
esac

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo sh $0 ${1:-feederboard}" >&2
    exit 1
fi
if [ "$#" -eq 2 ]; then
    restart_user=$2
else
    restart_user=${SUDO_USER:-}
fi
# Uppercase names can be interpreted as sudoers aliases (including ALL).
case "$restart_user" in
    ''|*[!a-z0-9_-]*|[0-9-]*)
        echo "Specify a lowercase local username (defaults to the user invoking sudo)." >&2
        exit 1 ;;
esac
if ! restart_uid=$(id -u "$restart_user") || [ "$restart_uid" -eq 0 ]; then
    echo "Choose an existing, non-root user." >&2
    exit 1
fi
if [ ! -x /usr/sbin/visudo ] || [ ! -x /usr/bin/systemctl ]; then
    echo "Install sudo and systemd first (visudo and systemctl are required)." >&2
    exit 1
fi

rule_file="/etc/sudoers.d/feederboard-restart-${unit_name%.service}-$restart_user"
# A dot keeps the temporary file out of sudo's includedir until validated.
install -d -m 0755 /etc/sudoers.d
temporary_rule=$(mktemp /etc/sudoers.d/.feederboard-restart.XXXXXX)
trap 'rm -f "$temporary_rule"' EXIT HUP INT TERM
printf '%s\n' \
    '# Managed by install-feederboard-restart-permission.sh; restart only.' \
    "$restart_user ALL=(root) NOPASSWD: /usr/bin/systemctl restart $unit_name, /usr/bin/systemctl restart ${unit_name%.service}" \
    > "$temporary_rule"
chmod 0440 "$temporary_rule"
/usr/sbin/visudo -cf "$temporary_rule"
mv -fT "$temporary_rule" "$rule_file"
echo "Installed $rule_file"
echo "Restart without a password: sudo -n /usr/bin/systemctl restart ${unit_name%.service}"
