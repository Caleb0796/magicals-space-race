#!/bin/bash
# Live daemon runner. Restarts after a crash (exit 1) or a lost/held lock (exit 3, max 30 tries);
# stops for good on hand-back (exit 0) or a refused start (exit 2: meta writer != daemon).
# Start (from the repo root):  nohup caffeinate -i daemon/run_live.sh >> ops/daemon_live.log 2>&1 &
cd "$(dirname "$0")/.." || exit 1
unset SPACERACE_API_TOKEN SPACERACE_API_URL PG_DSN   # MagicalS: only the team .env is used
lock_tries=0
while true; do
  .venv/bin/python -u daemon/main.py --live "$@"
  rc=$?
  echo "[run_live $(date +%H:%M:%S)] daemon exited rc=$rc"
  case $rc in
    0|2) exit $rc ;;
    3) lock_tries=$((lock_tries + 1)); [ $lock_tries -ge 30 ] && exit 3 ;;
    *) lock_tries=0 ;;
  esac
  sleep 10
done
