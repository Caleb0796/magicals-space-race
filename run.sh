#!/usr/bin/env bash
# Run any command with THIS folder's team credentials loaded (not the SZX ones).
#   ./run.sh python3 sdk/spacerace_stream_demo.py --handshake
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
unset SPACERACE_API_TOKEN SPACERACE_API_URL PG_DSN
set -a; . "$HERE/.env"; set +a
export PYTHONPATH="$HERE/sdk${PYTHONPATH:+:$PYTHONPATH}"
cd "$HERE"
exec "$@"
