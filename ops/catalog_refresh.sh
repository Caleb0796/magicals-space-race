#!/bin/bash
# Keep ops/live/catalog.json + macro.json fresh (free reads, every 60 s) and append one risk sample per refresh
# to logs/risk_history.jsonl for the playbook's sustained-risk gate.
cd "$(dirname "$0")/.." || exit 1
while true; do
  if ./run.sh python3 ops/free_read.py catalog >/dev/null 2>>logs/catalog_refresh.log; then
    jq -c --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson now "$(date +%s)" \
      '{ts: $ts, epoch_s: $now, tick: .tick, risk: ([.nodes[] | select(.kind=="orbital") | {(.id): .collision_risk_pct}] | add), debris_t: ([.nodes[] | select(.kind=="orbital") | {(.id): .orbital_debris_t}] | add)}' \
      ops/live/catalog.json >> logs/risk_history.jsonl 2>>logs/catalog_refresh.log
  else
    echo "[catalog_refresh $(date +%H:%M:%S)] catalog read failed" >> logs/catalog_refresh.log
  fi
  ./run.sh python3 ops/free_read.py macro >/dev/null 2>>logs/catalog_refresh.log || true
  sleep 60
done
