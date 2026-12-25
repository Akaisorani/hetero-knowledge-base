#!/bin/sh
set -eu
base=$(CDPATH='' cd -- "$(dirname "$0")" && pwd)
if [ "${1:-}" = update ]; then exec "$base/kb-link" "$@"; fi
if [ "${1:-}" = e5-worker ]; then
    export KB_E5_WORKER_MODEL="${KB_E5_WORKER_MODEL:-$base/model}"
fi
if [ -t 2 ] && [ "${1:-}" != --version ]; then "$base/kb-link" update --notice || true; fi
export LD_LIBRARY_PATH="$base/bin${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$base/bin/kb" "$@"
