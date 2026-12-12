# MagicalS swarm runbook (Space Race sim)

Folder: team-MagicalS. Python: `.venv/bin/python`. Run everything from this folder.

## What runs
| Component | Command | Log |
|---|---|---|
| Postgres (port 55433, `pg/`) | `pg_ctl -D pg` | pg/server.log |
| Ingest (stream -> PG) | ops/run_ingest.sh | logs/ingest.log |
| Watcher | ops/watch.py | logs/watch.log, logs/alerts.jsonl, logs/status.json |
| Shadow daemon (read-only) | daemon/main.py | logs/daemon_shadow.log |
| RFP watcher | ops/rfp_watch.py (60 s) | logs/rfp_watch.log, alerts.jsonl |
| Strategist/narrator | swarm/run.sh (if present) | logs/swarm.log |
| Live daemon | daemon/run_live.sh | logs/daemon_live.log (OFF) |

## Start / stop / check
- Start (idempotent, only missing parts): `ops/swarm_up.sh`
- Check (one screen): `ops/swarm_status.sh` (up/down, feed age, tick, cash, writer, open requests, alerts, narration)
- Stop: `ops/swarm_down.sh` (add `--pg` to stop our Postgres). It only kills processes whose cwd is this folder; the cluster on 55432 is never touched.

## Single-writer rule
- The owner holds the pen. `meta` key `writer` is `observer`: no daemon sends anything.
- Only the owner changes it to `daemon`. Nobody else, no agent, edits it.
- `ops/swarm_up.sh --live` starts the live daemon ONLY if writer is `daemon`; otherwise it refuses.
- Read: `psql -h localhost -p 55433 -U match -d spacerace_magicals -Atc "select value from meta where key='writer'"`

## Server access
Only `./run.sh python3 ops/free_read.py <name>` (free, cached 30 s, whitelist). No other server calls.

## Where things go
- Alerts: logs/alerts.jsonl (watcher + RFP lines `{"kind":"RFP",...}`); latest state: logs/status.json.
- RFP waves expected near tick 3600 and 4800: watch for `kind":"RFP"` and bid before `bid_deadline_tick`.
- Decisions needing the owner: table `human_requests` (status `open`); status script shows the count.
- Never open .env or print tokens.

## Emergency stop
1. `ops/swarm_down.sh` (stops live daemon supervisor first, then everything else).
2. If the live daemon was ever on: owner sets writer back to `observer`.
3. Verify: `ops/swarm_status.sh` shows all DOWN and `pgrep -fl "daemon/main.py"` is empty.
