#!/bin/bash
# Stop only MagicalS processes whose command line is inside this folder. Never touches other Postgres clusters.
# Usage: ops/swarm_down.sh [--pg]   (--pg also stops our Postgres on 55433)
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD; PGBIN=/opt/homebrew/Cellar/postgresql@17/17.11_1/bin
stop() { # name pattern
  local pids; pids=""; for p in $(pgrep -f "$2" | grep -vx "$$"); do
    [ "$(lsof -a -p "$p" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')" = "$ROOT" ] && pids="$pids $p"; done
  if [ -n "$pids" ]; then kill $pids 2>/dev/null; echo "- $1 stopped ($(echo $pids | tr '\n' ' '))"; else echo "= $1 not running"; fi
}
# supervisors first so loops do not respawn children
stop live-supervisor "daemon/run_live.sh"
stop ingest-supervisor "ops/run_ingest.sh"
stop strategist "swarm/run"
stop rfp "ops/rfp_watch.py"
stop watcher "ops/watch.py"
stop daemon "daemon/main.py"  # shadow and live
stop ingest "ground/ingest.py"
if [ "$1" = "--pg" ]; then "$PGBIN/pg_ctl" -D "$ROOT/pg" -m fast stop >/dev/null 2>&1 && echo "- postgres(55433) stopped"; else echo "= postgres left running (use --pg)"; fi
