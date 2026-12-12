#!/bin/bash
# MagicalS stream ingest ($0 cursor polling of OUR company stream -> local PG 55433). Restarts on crash.
# Start (from the team folder):  nohup caffeinate -i ops/run_ingest.sh >> logs/ingest.log 2>&1 &
cd "$(dirname "$0")/.." || exit 1
unset SPACERACE_API_TOKEN SPACERACE_API_URL PG_DSN   # only the team .env is used
while true; do
  .venv/bin/python -u ground/ingest.py --source ingest-magicals; rc=$?
  echo "[run_ingest $(date +%H:%M:%S)] ingest exited rc=$rc"
  sleep 5
done
