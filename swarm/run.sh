#!/usr/bin/env bash
# Thinking layer runner. Restarts on crash.  swarm/run.sh [--once]
# decider.py = Fable soft-decision layer (meta fable_policy every 20 ticks; hard rails stay in daemon code).
HERE="$(cd "$(dirname "$0")/.." && pwd)"; cd "$HERE"
PY="$HERE/.venv/bin/python"
if [ "${1:-}" = "--once" ]; then
  "$PY" swarm/strategist.py --once "${@:2}"; "$PY" swarm/decider.py --once; "$PY" swarm/narrate.py --once; exit 0
fi
# strategist.py (advisory only) retired 14:20: decider.py is the single Fable voice; two disagreeing voices confused narration.
while true; do "$PY" swarm/narrate.py & NP=$!; "$PY" swarm/decider.py & DP=$!
  wait -n "$NP" "$DP" 2>/dev/null || wait "$DP"; kill "$NP" "$DP" 2>/dev/null; echo "[swarm] restarting in 5s" >&2; sleep 5; done
