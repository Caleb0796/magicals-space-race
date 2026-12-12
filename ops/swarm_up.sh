#!/bin/bash
# Idempotent start of every missing swarm component. Usage: ops/swarm_up.sh [--live]
# --live starts daemon/run_live.sh ONLY if meta writer == 'daemon' (owner hands the pen). Default: never live.
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD; PGBIN=/opt/homebrew/Cellar/postgresql@17/17.11_1/bin
mkdir -p logs
unset SPACERACE_API_TOKEN SPACERACE_API_URL PG_DSN
up() { pgrep -f "$1" >/dev/null 2>&1; }
start() { # name pattern logfile cmd...
  local n=$1 pat=$2 log=$3; shift 3
  if up "$pat"; then echo "= $n already up"; else nohup caffeinate -i "$@" >> "$log" 2>&1 & echo "+ $n started (pid $!)"; fi
}
if "$PGBIN/pg_ctl" -D "$ROOT/pg" status >/dev/null 2>&1; then echo "= postgres(55433) already up"
else LC_ALL=en_US.UTF-8 "$PGBIN/pg_ctl" -D "$ROOT/pg" -l "$ROOT/pg/server.log" -w start >/dev/null 2>&1 && echo "+ postgres(55433) started" || echo "! postgres start FAILED"; fi
start ingest   "ground/ingest.py"  logs/ingest.log ops/run_ingest.sh
start watcher  "ops/watch.py"      logs/watch.log  .venv/bin/python -u ops/watch.py
start shadow   "daemon/main.py$"  logs/daemon_shadow.log .venv/bin/python -u daemon/main.py
start rfp      "ops/rfp_watch.py"  logs/rfp_watch.log .venv/bin/python -u ops/rfp_watch.py
if [ -x swarm/run.sh ]; then start strategist "swarm/run.sh|swarm/run" logs/swarm.log swarm/run.sh
else echo "- strategist: swarm/run.sh missing, skipped"; fi
if [ "$1" = "--live" ]; then
  w=$("$PGBIN/psql" -h localhost -p 55433 -U match -d spacerace_magicals -Atc "select value->>'writer' from meta where key='writer'" 2>/dev/null)
  if [ "$w" = "daemon" ]; then start live "daemon/main.py --live|run_live.sh" logs/daemon_live.log daemon/run_live.sh
  else echo "! live REFUSED: meta writer is '$w' (must be 'daemon')"; fi
else echo "- live daemon: off (needs --live and writer=daemon)"; fi
