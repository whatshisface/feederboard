#!/bin/sh
# Install the LED service for this checkout.
exec sh "$(dirname -- "$0")/install-service.sh" feederboard "$@"
