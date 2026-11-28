#!/bin/sh
# Install the full-screen backend service for this checkout.
exec sh "$(dirname -- "$0")/install-service.sh" feederboard-screen "$@"
