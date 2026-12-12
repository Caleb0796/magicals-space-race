# Team MagicalS (Space Race) — team folder rules for Claude Code

- Company `co-38557` "MagicalS", home spaceport `earth_esrange`. Server `https://space-race.durableintel.com` (v18.4).
- Credentials: `./.env` (mode 600, template `.env.example`) and `./.mcp.json` (mode 600). Never print, paste or commit them.
- The sister team SZX (`co-36921`) is a separate company with its own repo, credentials and Postgres (port 55432).
  Never use its credentials or ledger from here. This folder's `daemon/`, `ground/`, `ops/`, `swarm/` are MagicalS's own
  copies: `daemon/env.py` reads only `./.env` and never falls back to another team's credentials; the ledger is Postgres on 55433.
- Run anything with this team's token: `./run.sh <command>` (loads `.env`, puts `sdk/` on PYTHONPATH).
- Token check ($0): `./check.sh` → GET /v1/company/whoami summary. Free reads only through `ops/free_read.py`.
- Swarm: `ops/swarm_up.sh` / `ops/swarm_status.sh` / `ops/swarm_down.sh`; procedure in `docs/RUNBOOK.md`, Azure mirror in `docs/AZURE.md`.
- Docs offline: `spacerace-docs/` (SKILL.md, PROTOCOL_ICD.md, ACTIONS_REF.md, PHYSICS_SPEC.md, FLIGHT_VM_SPEC.md, cookbooks).
- MCP `spacerace` (hosted /mcp). Paid / side-effecting: qualification stands ($2,000 flight, $750 autonomy),
  telemetry snapshots beyond the free quota, and submit_actions. Ask the owner before any of those.
- The playbook executor (`daemon/playbook.py`) can only send through the fail-closed gates in `daemon/autogate.py`
  ($400k cap, one launch, sustained risk <= 10 %, price, cash floor, endgame stop, route lock), and only while
  `meta.writer` is `daemon`. Only the owner changes `meta.writer`.
- Flight lessons (learned from SZX): no launch without a qualified FDIR site-autonomy program; bind autonomy on the pad /
  on arrival; send azimuth explicitly; launch only when weather is "clear".
