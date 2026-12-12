#!/usr/bin/env bash
# Thinking layer runner. Restarts on crash.  swarm/run.sh [--once]
# decider.py = Fable soft-decision layer (meta fable_policy every 20 ticks; hard rails stay in daemon code).
# sentinel.py = black-swan sentinel (every 5 s): threats -> meta emergency_pause (reflex, no LLM);
#               any event -> meta black_swan_last + `decider.py --once --event <key>` (<= 1 per 10 ticks unless severe).
HERE="$(cd "$(dirname "$0")/.." && pwd)"; cd "$HERE"
PY="$HERE/.venv/bin/python"
if [ "${1:-}" = "--once" ]; then
  "$PY" swarm/strategist.py --once "${@:2}"; "$PY" swarm/decider.py --once; "$PY" swarm/narrate.py --once
  "$PY" swarm/sentinel.py --once; "$PY" swarm/candidates.py --once; exit 0
fi
# strategist.py (advisory only) retired 14:20: decider.py is the single Fable voice; two disagreeing voices confused narration.
# candidates.py = E1 parallel Sonnet 5.5 candidates + deterministic judge (meta candidates_latest; every 120 ticks / on opportunity).
while true; do "$PY" swarm/narrate.py & NP=$!; "$PY" swarm/decider.py & DP=$!; "$PY" swarm/sentinel.py & SP=$!; "$PY" swarm/candidates.py & CP=$!
  wait -n "$NP" "$DP" "$SP" "$CP" 2>/dev/null || wait "$DP"; kill "$NP" "$DP" "$SP" "$CP" 2>/dev/null; echo "[swarm] restarting in 5s" >&2; sleep 5; done
