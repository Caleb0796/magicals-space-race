#!/bin/bash
# One-screen swarm status.
cd "$(dirname "$0")/.." || exit 1
PGBIN=/opt/homebrew/Cellar/postgresql@17/17.11_1/bin
q() { "$PGBIN/psql" -h localhost -p 55433 -U match -d spacerace_magicals -Atc "$1" 2>/dev/null; }
comp() { local p; p=$(pgrep -f "$2" | grep -vx "$$" | tr '\n' ' '); if [ -n "$p" ]; then printf "  %-11s UP   pid %s\n" "$1" "$p"; else printf "  %-11s DOWN\n" "$1"; fi; }
echo "== MagicalS swarm $(date -u +%H:%M:%SZ) =="
pg=$(pgrep -f "postgres -D $PWD/pg" | head -1); if [ -n "$pg" ]; then printf "  %-11s UP   pid %s (55433)\n" postgres "$pg"; else printf "  %-11s DOWN\n" postgres; fi
comp ingest "ground/ingest.py"; comp watcher "ops/watch.py"; comp shadow "daemon/main.py$"
comp live "daemon/main.py --live"; comp rfp_watch "ops/rfp_watch.py"
if [ -f swarm/run.sh ]; then comp strategist "swarm/run"; else printf "  %-11s %s\n" strategist "n/a (swarm/run.sh missing)"; fi
age=$(q "select round(extract(epoch from now()-max(received_at)))::int from stream_packets where kind='telemetry_pulse'")
tick=$(q "select max(tick) from stream_packets where kind='telemetry_pulse'")
cash=$(python3 -c "import json;print(json.load(open('logs/status.json')).get('cash'))" 2>/dev/null)
wr=$(q "select value->>'writer' from meta where key='writer'")
hr=$(q "select count(*) from human_requests where status='open'")
echo "  feed age ${age:-?}s | tick ${tick:-?} | cash ${cash:-?} | writer ${wr:-?} | open human_requests ${hr:-?}"
echo "-- last 5 alerts"; tail -5 logs/alerts.jsonl 2>/dev/null | cut -c1-200 || true; [ -f logs/alerts.jsonl ] || echo "  (none)"
echo "-- last 5 narration"
n=$(ls -t logs/narration* logs/narrat* swarm/logs/narration* 2>/dev/null | head -1)
if [ -n "$n" ]; then tail -5 "$n" | cut -c1-200; else echo "  (no narration log yet)"; fi
