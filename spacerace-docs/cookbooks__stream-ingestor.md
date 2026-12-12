Source: https://mntnview-hack.durableintel.com/cookbooks/stream-ingestor

16-Tick WebSocket Ingestor & SQLite Store · Systems of Intelligence                        

Durable Intellıgence </> 

- Event </>

- The Sim </sim>

- Quickstart </quickstart>

- Docs & API </docs>

- Cookbooks </cookbooks>

- Resources </resources>

Search ⌘K Quickstart → </quickstart> Menu 

Event→ </>The Sim→ </sim>Quickstart→ </quickstart>Docs & API→ </docs>Cookbooks→ </cookbooks>Resources→ </resources> Search docs, schedule & actions⌘K 

← All Cookbooks </cookbooks> How-To · Telemetry & Persistence 

# 16-Tick WebSocket Ingestor & SQLite Store

Save stream packets keyed by (stream_epoch, seq) before the 16-tick server ring drops them.

Database Schema Keyed by (stream_epoch, seq)Ticket Minting, Epoch Reset & Gap Backfill LoopVerify It Works 

Prerequisites

- Python 3.11+ with `httpx` and `websockets` (`pip install httpx websockets`)

- Environment variables `SPACERACE_API_URL` and `SPACERACE_API_TOKEN`

- `sqlite3` CLI for schema initialization and verification

## Database Schema Keyed by (stream_epoch, seq)

Server restarts or match resets increment `stream_epoch` and restart `seq` from 1. Making `(stream_epoch, seq)` your primary key keeps ingestion idempotent across reconnects and HTTP backfills.

schema.sql · sqlCopy

```

CREATE TABLE IF NOT EXISTS stream_cursor (
id            INTEGER PRIMARY KEY CHECK (id = 1),
stream_epoch  INTEGER NOT NULL DEFAULT 0,
last_seq      INTEGER NOT NULL DEFAULT 0,
updated_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stream_packets (
stream_epoch  INTEGER NOT NULL,
seq           INTEGER NOT NULL,
tick          INTEGER NOT NULL,
kind          TEXT    NOT NULL,
payload_json  TEXT    NOT NULL,
received_at   TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
PRIMARY KEY (stream_epoch, seq)
);

CREATE INDEX IF NOT EXISTS idx_packets_kind_tick
ON stream_packets (kind, tick DESC);

CREATE TABLE IF NOT EXISTS geoscan_cells (
body_id            TEXT    NOT NULL,
lat_deg            REAL    NOT NULL,
lon_deg            REAL    NOT NULL,
scanned_tick       INTEGER NOT NULL,
noise_sigma        REAL    NOT NULL,
grades_json        TEXT    NOT NULL,
terrain_slope_deg  REAL    NOT NULL,
boulder_hazard     REAL    NOT NULL,
horizon_sun_mask   REAL    NOT NULL,
PRIMARY KEY (body_id, lat_deg, lon_deg, scanned_tick)
);

CREATE TABLE IF NOT EXISTS flight_logs (
flight_id             TEXT    PRIMARY KEY,
tick                  INTEGER NOT NULL,
assembly_id           TEXT    NOT NULL,
phase                 TEXT    NOT NULL,
outcome               TEXT    NOT NULL,
diagnostic            TEXT    NOT NULL,
achieved_apoapsis_m   REAL,
achieved_periapsis_m  REAL,
payload_json          TEXT    NOT NULL
);
```

## Ticket Minting, Epoch Reset & Gap Backfill Loop

Mint a fresh 60-second ticket from `POST /v1/company/ws-ticket` before each WebSocket connect. Handle `hello` frames (checking epoch changes and eviction gaps), `stream_lagged` frames (triggering `GET /v1/company/stream?after_seq=N`), and capped exponential backoff on disconnects.

ground_segment/ingestor.py · pythonCopy

```

import asyncio, json, os, sqlite3
import httpx, websockets

API_URL = os.environ["SPACERACE_API_URL"]  # Posted in the event Discord at kickoff
WS_URL  = API_URL.replace("https://", "wss://").replace("http://", "ws://")
TOKEN   = os.environ["SPACERACE_API_TOKEN"]
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Accept-Encoding": "gzip"}

def persist_packet(conn: sqlite3.Connection, epoch: int, pkt: dict) -> int:
seq, tick, kind, data = pkt["seq"], pkt["tick"], pkt["kind"], pkt["data"]
with conn:
conn.execute(
"INSERT OR IGNORE INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (?, ?, ?, ?, ?)",
(epoch, seq, tick, kind, json.dumps(data)),
)
if kind == "recon_geoscan":
for cell in data.get("cells", []):
conn.execute(
"""INSERT OR REPLACE INTO geoscan_cells
(body_id, lat_deg, lon_deg, scanned_tick, noise_sigma, grades_json,
terrain_slope_deg, boulder_hazard, horizon_sun_mask)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
(
cell["body_id"], cell["lat_deg"], cell["lon_deg"], cell["scanned_tick"],
cell["noise_sigma"], json.dumps(cell["grades"]),
cell["terrain_slope_deg"], cell["boulder_hazard"], cell["horizon_sun_mask"],
),
)
elif kind == "flight_playback":
conn.execute(
"""INSERT OR REPLACE INTO flight_logs
(flight_id, tick, assembly_id, phase, outcome, diagnostic,
achieved_apoapsis_m, achieved_periapsis_m, payload_json)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
(
data["id"], data["tick"], data["assembly_id"], data["phase"],
data["outcome"], data.get("diagnostic", ""),
data.get("achieved_apoapsis_m"), data.get("achieved_periapsis_m"),
json.dumps(data),
),
)
conn.execute(
"INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, ?)",
(epoch, seq),
)
return seq

async def backfill_http(client: httpx.AsyncClient, conn: sqlite3.Connection, epoch: int, after_seq: int) -> int:
cursor = after_seq
while True:
r = await client.get(f"{API_URL}/v1/company/stream", params={"after_seq": cursor, "limit": 500})
r.raise_for_status()
page = r.json()
for pkt in page.get("packets", []):
cursor = max(cursor, persist_packet(conn, epoch, pkt))
if not page.get("has_more"):
return cursor

async def run_ingestor(db_path: str = "ground_segment.db") -> None:
conn = sqlite3.connect(db_path)
conn.execute("PRAGMA journal_mode=WAL;")
row = conn.execute("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1").fetchone()
epoch, last_seq = (row[0], row[1]) if row else (0, 0)
backoff = 0.5

async with httpx.AsyncClient(headers=HEADERS, timeout=15.0) as client:
while True:
try:
tkt = (await client.post(f"{API_URL}/v1/company/ws-ticket")).json()["ticket"]
url = f"{WS_URL}/ws/company/stream?ticket={tkt}&after_seq={last_seq}"
async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
backoff = 0.5
async for raw in ws:
msg = json.loads(raw)
kind = msg.get("kind")
if kind == "hello":
srv_epoch = msg["stream_epoch"]
if srv_epoch != epoch or msg["latest_seq"] < last_seq:
epoch, last_seq = srv_epoch, 0
last_seq = await backfill_http(client, conn, epoch, 0)
elif msg.get("buffer_evicted_before_seq") is not None:
print(f"[warn] evicted before seq={msg['buffer_evicted_before_seq']}")
elif kind == "stream_lagged":
last_seq = await backfill_http(client, conn, epoch, last_seq)
elif "seq" in msg:
last_seq = max(last_seq, persist_packet(conn, epoch, msg))
except Exception as exc:
print(f"[ingestor] reconnecting in {backoff:.1f}s ({exc})")
await asyncio.sleep(backoff)
backoff = min(5.0, backoff * 2.0)

if __name__ == "__main__":
asyncio.run(run_ingestor())
```

## Verify It Works

Initialize the SQLite database, run the ingestor for 10 seconds, then query `stream_packets` and `stream_cursor` to confirm continuous ingestion.

verify_ingestor.sh · bashCopy

```

sqlite3 ground_segment.db < schema.sql
timeout 10 python3 ground_segment/ingestor.py || true
sqlite3 -header -column ground_segment.db \
"SELECT kind, COUNT(*) AS packets, MAX(seq) AS max_seq FROM stream_packets GROUP BY kind;"
```

expected outputCopy

```

kind             packets  max_seq
---------------  -------  -------
telemetry_pulse  10       328
```

Deploy this service first on Microsoft Azure so your solvers and Claude Fable 5.2 agents read from your own store at $0 DSN cost.

More Cookbooks J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench → </cookbooks/astrodynamics-workbench>Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline → </cookbooks/local-rk4-hitl-pipeline>Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API → </cookbooks/hybrid-swarm-architecture>Off-Earth step_site() FDIR, Thermal & Cryo Survival → </cookbooks/site-autonomy-fdir>Deploying to Azure Container Apps → </cookbooks/azure-deployment-runbook> 

Systems of Intelligence

Durable Intellıgence     

Your reading position and optional team token stay saved in this browser only.
Forget this device 
1045 La Avenida St, Mountain View, CA 94043 (Microsoft) · Directions from SF → 

#### Portal
Event & Schedule </> The Simulation </sim> Claude Code Quickstart </quickstart> Docs & Wire Protocol </docs> Ground-Segment Cookbooks </cookbooks> Partner Resources </resources> 

#### Specifications
Architecture Skill (SKILL.md) </docs/skill> Wire Protocol & Stream ICD </docs/protocol> White-Box Physics Spec </docs/physics> Onboard Flight VM & HITL </docs/flight-vm> 48-Action & Market Reference </docs/actions> 

Systems of Intelligence · Durable Intelligence, Anthropic, and Microsoft · Mountain View, CA · December 12, 2026

Continue reading:  → ✕ 

Search  Esc 

Transport from San Francisco 

## Microsoft Silicon Valley

1045 La Avenida St, Mountain View, CA 94043, United States Copy address 

Esc 

### Caltrain from San Francisco
~70 min total · Every 30 min Sat 

Board Southbound Caltrain at SF 4th & King (or 22nd St) to Mountain View Station (~58 min direct). Saturday trains around 7:55 AM or 8:25 AM get you in with time to spare before 9:30 AM doors.

Microsoft's campus is 2.2 miles north of Mountain View Station. Grab a 6-minute Uber or Lyft, hop on VTA Bus 40 (runs daily to Shoreline & Pear, 0.5 mi walk), or bring a bike on Caltrain for a 10-minute ride along the Stevens Creek Trail. Heads up: MVgo shuttles run weekdays only.

Google Maps Transit ↗ <https://www.google.com/maps/dir/?api=1&origin=San+Francisco+Caltrain+Station%2C+CA&destination=1045+La+Avenida+St%2C+Mountain+View%2C+CA+94043&travelmode=transit> Apple Maps Transit ↗ <https://maps.apple.com/?saddr=San+Francisco,+CA&daddr=1045+La+Avenida+St,+Mountain+View,+CA+94043&dirflg=r> Caltrain Schedule ↗ <https://www.caltrain.com/schedules> VTA Route 40 ↗ <https://www.vta.org/go/routes/40> 

### Driving or Rideshare from SF
~45 to 55 min via US-101 S 

Take US-101 South to the Shoreline Blvd exit and turn onto La Avenida St. Visitor parking is clearly signed off Macon Ave on the west side of campus.

Google Maps Driving ↗ <https://www.google.com/maps/dir/?api=1&origin=San+Francisco%2C+CA&destination=1045+La+Avenida+St%2C+Mountain+View%2C+CA+94043&travelmode=driving> Uber to Venue ↗ <https://m.uber.com/ul/?action=setPickup&pickup=my_location&dropoff%5Bformatted_address%5D=1045%20La%20Avenida%20St%2C%20Mountain%20View%2C%20CA%2094043&dropoff%5Bnickname%5D=Microsoft%20Silicon%20Valley> Lyft to Venue ↗ <https://ride.lyft.com/ridetype?destination%5Baddress%5D=1045%20La%20Avenida%20St%2C%20Mountain%20View%2C%20CA%2094043>
