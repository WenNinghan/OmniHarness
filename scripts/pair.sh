#!/bin/sh
set -eu
OMNI_SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$OMNI_SCRIPT_DIR/common.sh"
if [ "${OMNI_AUTH_MODE:-local_auto}" != "pairing" ]; then
    printf '%s\n' 'Local auto-binding is active (OMNI_AUTH_MODE=local_auto). Open http://127.0.0.1:8787 directly in your browser without a pairing code.'
    exit 0
fi
omni_check_docker
printf '%s\n' 'Creating a one-time local pairing code. Enter it in the browser; do not share it or include it in diagnostics.'
omni_compose exec -T api omniharness auth-code
