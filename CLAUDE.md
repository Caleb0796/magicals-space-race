# Team MagicalS (Space Race) — separate team folder

- Company `co-38557` "MagicalS", home spaceport `earth_esrange`. Server `https://space-race.durableintel.com` (v18.4).
- Credentials: `./.env` (mode 600) and `./.mcp.json` (mode 600). Never print, paste or commit them.
- This is NOT the SZX team (`co-36921`, repo `../Systems-of-Intelligence`). Do not read or write
  `~/.hackathon-credentials/match.env`, and do not run SZX code (`daemon/`, `ground/`, `durable/`, `agents/`)
  from here: it falls back to match.env and SZX's Postgres ledger on port 55432.
- Run anything with this team's token: `./run.sh <command>` (loads `.env`, puts `sdk/` on PYTHONPATH).
- Token check ($0): `./check.sh` → GET /v1/company/whoami summary.
- Docs offline: `spacerace-docs/` (SKILL.md, PROTOCOL_ICD.md, ACTIONS_REF.md, PHYSICS_SPEC.md, FLIGHT_VM_SPEC.md, cookbooks).
- MCP `spacerace` (hosted /mcp, all 14 tools). Paid / side-effecting: qualification stands ($2,000 flight, $750 autonomy),
  telemetry snapshots beyond the free quota, and submit_actions. Ask the owner before any of those.
- SZX lessons that apply here too (see ../Systems-of-Intelligence/CONTRACT.md): no launch without a qualified FDIR
  site-autonomy program; bind autonomy on the pad / on arrival; send azimuth explicitly; launch only when weather is "clear".
