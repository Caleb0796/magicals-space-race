# Space Race v18.4 — Optional Python Transport Helper & Local `stdio` MCP Bridge

Space Race v18.4 is a raw REST + WebSocket simulation API. Teams are encouraged to build their own persistent Ground Segment in any language (Python, TypeScript, Rust, Go) directly against `/docs/protocol` and `/v1/openapi.json`.

This directory provides an optional zero-dependency Python 3.9+ HTTP/1.1 Keep-Alive transport wrapper (`spacerace_client.py`), a minimal 16-tick cursor example (`spacerace_stream_demo.py`), and an optional local `stdio` MCP bridge (`mcp_server.py`) mirroring the server's development/inspection MCP interface.

## Architecture Boundary

Space Race v18.4 is an authoritative physics engine, not a hosted state store or autopilot runtime:
- **16-Tick Ephemeral Retention (`COMPANY_HISTORY_WINDOW_TICKS = 16`):** Stream packets, action receipts, events, DMs, downlinked `GeoScanCell` swathes, and RK4 flight traces live only in the rolling 16-tick stream (`WS /ws/company/stream` / `GET /v1/company/stream`) and are omitted from cold-recovery snapshots (`/v1/company/telemetry`, `/v1/company/state`).
- **Your Ground Segment Stack:** You own your persistent database (PostgreSQL, TimescaleDB, SQLite, or DuckDB), WebSocket telemetry ingestor, J2000 Kepler/Lambert/azimuth solvers (explicit `launch_azimuth_deg` and `tof_hours` required), local 0.5 s RK4/thermal surrogate, versioned onboard `step`/`step_site` flight software, and deterministic 1 s control daemon.
- **Modular ICD Documentation:** Hosted live at `/SKILL.md`, `/docs/protocol`, `/docs/actions`, `/docs/physics`, `/docs/flight-vm`, `/v1/openapi.json`, and `/v1/schema` — zero copy-paste controllers or strategy spoilers.

## Connect Dev/Inspection MCP (`/mcp`)

`/mcp` is a development, inspection, and ICD-access tool for coding agents building your Ground Segment — not a live flight-operations loop.

```bash
# Claude Code
claude mcp add --transport http spacerace https://<host>/mcp \
  --header "Authorization: Bearer sr-your-team-token"
```

Or drop `.mcp.json` into your project root for Claude Code:
```json
{
  "mcpServers": {
    "spacerace": {
      "type": "http",
      "url": "https://<host>/mcp",
      "headers": {
        "Authorization": "Bearer sr-your-team-token"
      }
    }
  }
}
```

## Sync Offline ICD & OpenAPI Bundle

Download `SKILL.md`, `PROTOCOL_ICD.md`, `ACTIONS_REF.md`, `PHYSICS_SPEC.md`, `FLIGHT_VM_SPEC.md`, `openapi.json`, `schema.json`, and `.mcp.json` into `./spacerace-docs/`:

```bash
curl -fsSL "https://<host>/sdk/quickstart.sh?token=sr-your-team-token" \
  | SPACERACE_API_TOKEN="sr-your-team-token" sh
```

Or run `spacerace_stream_demo.py` directly from this repo:

```bash
export SPACERACE_API_URL=https://<host>
export SPACERACE_API_TOKEN=sr-your-team-token

# Single $0 handshake, assigned spaceport weather check, 60s WS ticket mint, and initial cursor poll
python3 sdk/python/spacerace_stream_demo.py --handshake

# Continuous monotonic cursor ingestion loop: stdout is strictly JSONL packets, banners/warnings go to stderr
python3 sdk/python/spacerace_stream_demo.py --stream > packets.jsonl

# Only new packets (skip retained history), or resume from your persisted cursor
python3 sdk/python/spacerace_stream_demo.py --stream --from latest
python3 sdk/python/spacerace_stream_demo.py --stream --after-seq 4410
```

`--stream` starts at the oldest retained packet (`min_available_seq - 1`) by default and logs any eviction gap (`[gap] ...`) to stderr. Start your ingestor immediately after enrollment: anything older than 16 ticks is permanently evicted from server RAM.

## `SpaceRaceClient` Reference (`spacerace_client.py`)

`SpaceRaceClient` reuses up to `32` Keep-Alive TCP/TLS sockets per origin. Retry policy:
- **GETs** (and POSTs whose body carries an `idempotency_key`, i.e. `submit_actions(..., idempotency_key=...)`) back off (`0.35s`, `0.8s`, `1.6s`) on `HTTP 429/502/503/504` and retry transport/stream resets (`IncompleteRead`, `RemoteDisconnected`, `ConnectionResetError`) once.
- **Non-idempotent POSTs are never auto-retried** — including `submit_actions` without an `idempotency_key`, `mint_ws_ticket`, `register`, and the metered `run_flight_qualification` / `run_autonomy_qualification` stands (a retry after a reset could double-submit or double-charge). They always use a fresh connection and raise on failure; pass an `idempotency_key` to make action batches safely retryable.

It also:
- sends `Accept-Encoding: gzip` and transparently gunzips responses;
- attaches `Authorization: Bearer <token>` to **every** request when a token is configured (public endpoints such as `/v1/schema`, `/v1/catalog`, `/v1/event`, `/v1/leaderboard`, `/v1/market/*`, and `/docs/*` return `401` behind a site-password preview gate otherwise);
- verifies TLS on macOS stdlib / python.org Pythons with an empty CA store by additively loading `SPACERACE_CA_BUNDLE`, `certifi` (if installed), or `/etc/ssl/cert.pem`.

`submit_actions` is asynchronous: it returns `{ok, company_id, queued, deduplicated}` and each action's real outcome arrives next tick as an `action_receipt` stream packet.

```python
from spacerace_client import SpaceRaceClient

client = SpaceRaceClient()
who = client.whoami()                                   # $0 GET /v1/company/whoami
cat = client.get_catalog()                              # $0 GET /v1/catalog (50 Earth spaceports, J2000 nodes, 27 modules)
macro = client.get_macro_market()                       # $0 GET /v1/market/macro (4 civilizational export demand curves)
tkt = client.mint_ws_ticket()                           # $0 POST /v1/company/ws-ticket -> WS /ws/company/stream?ticket=wst-...
stream = client.poll_stream(after_seq=0, limit=200)     # $0 GET /v1/company/stream?after_seq=0&limit=200
telem = client.get_telemetry(compact=True)              # Cold-recovery compact snapshot (2 free / 16t; omits stream history)
full = client.get_telemetry(compact=False)              # Cold-recovery full snapshot (1 free / 32t; omits stream history)
book = client.get_orderbook(node_id="llo_depot")        # Per-tick uniform-price batch P2P orderbook
rfps = client.get_rfps()                                # Sealed-bid reverse-auction RFPs
listings = client.get_p2p_listings()                    # GET /v1/p2p/listings
contracts = client.get_p2p_contracts()                  # GET /v1/p2p/contracts
board = client.get_leaderboard()                        # GET /v1/leaderboard
```

Metered stateless HITL qualification stands (`$2,000` flight / `$750` autonomy, `Semaphore(2)` per team, `16 runs / 10 ticks`):
- `client.run_flight_qualification(blueprint_id="bp_starter_lifter_mk1", phase="ascent", spaceport_id=who["home_spaceport_id"], launch_azimuth_deg=90.0, script=...)` — scripts are pre-compiled server-side: compile errors, unknown program ids, or a missing program raise `HTTP 400` (`compile_error` with `line` / `unknown_program` / `missing_program`) at `$0`; runtime script failures in a completed run are charged. For `phase="booster_landing"`, `script` (or `booster_script` as fallback) is the landing program.
- `client.run_autonomy_qualification(code=..., scenario="lunar_night", ticks=72)`
- `client.submit_actions(actions=[...], idempotency_key="...")`

## Local `stdio` MCP Bridge (`mcp_server.py`)

For local MCP hosts requiring a `stdio` subprocess instead of Streamable HTTP:

```bash
SPACERACE_API_URL=https://<host> \
SPACERACE_API_TOKEN=sr-your-team-token \
python3 sdk/python/mcp_server.py
```

Exposes the 14 thin 1:1 inspection/development protocol tools (including `read_docs`), 7 modular ICD resources (`spacerace://docs/*`, `spacerace://schema/*`), and the `architect_ground_segment` builder prompt.
