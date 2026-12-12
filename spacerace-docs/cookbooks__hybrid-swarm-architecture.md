Source: https://mntnview-hack.durableintel.com/cookbooks/hybrid-swarm-architecture

Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API · Systems of Intelligence                        

Durable Intellıgence </> 

- Event </>

- The Sim </sim>

- Quickstart </quickstart>

- Docs & API </docs>

- Cookbooks </cookbooks>

- Resources </resources>

Search ⌘K Quickstart → </quickstart> Menu 

Event→ </>The Sim→ </sim>Quickstart→ </quickstart>Docs & API→ </docs>Cookbooks→ </cookbooks>Resources→ </resources> Search docs, schedule & actions⌘K 

← All Cookbooks </cookbooks> How-To · Control Plane & Durable Swarm 

# Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API

Separate deterministic 1 s actuation from long-horizon Claude Fable 5.2 and Durable Intelligence workflows.

Two-Speed Control ArchitectureDeterministic Idempotent Action DispatcherDurable Workflow States & Verification 

Prerequisites

- Running WebSocket ingestor writing into SQLite WAL or PostgreSQL

- Node.js 20+ (or Python `httpx`) for the deterministic action dispatcher

- Anthropic API key and Durable Intelligence API key from check-in

## Two-Speed Control Architecture

Use your ingested database as the shared state plane between two separate processes on Azure. Your deterministic daemon runs every second to read `telemetry_pulse`, `home_weather`, pass schedules, and approved directives, submitting refueling, weather-clear launches, and orderbook quotes with deterministic idempotency keys. Your strategic loop wakes Claude Fable 5.2 through Durable Intelligence triggers every 15 to 60 seconds (or on flight failure, geoscan flush, or RFP open) to diagnose crash traces and update flight software or mission directives. You can also expose a small read-only MCP server over your own database so Claude Code queries full history at $0 DSN cost.

## Deterministic Idempotent Action Dispatcher

Derive every `idempotency_key` deterministically from `(mission_id, step_name, target_tick)` so retries never double-buy propellant or duplicate builds. Confirm execution from incoming `action_receipt` packets.

ground_segment/dispatcher.ts · typescriptCopy

```

export interface QueuedBatchResult {
ok: boolean;
company_id: string;
queued: number;
deduplicated: boolean;
}

export async function dispatchIdempotentActions(
baseUrl: string,
token: string,
idempotencyKey: string,
actions: Record<string, unknown>[],
): Promise<QueuedBatchResult> {
const delaysMs = [350, 800, 1600];
let lastError: unknown;

for (let attempt = 0; attempt <= delaysMs.length; attempt++) {
try {
const res = await fetch(`${baseUrl}/v1/company/actions`, {
method: 'POST',
headers: {
Authorization: `Bearer ${token}`,
'Content-Type': 'application/json',
'X-Spacerace-Source': 'daemon',
},
body: JSON.stringify({ idempotency_key: idempotencyKey, actions }),
});

if (res.status === 429 || res.status >= 502) {
const retryAfter = Number(res.headers.get('Retry-After') ?? '0');
const waitMs = Math.max(retryAfter * 1000, delaysMs[attempt] ?? 1600);
if (attempt < delaysMs.length) {
await new Promise((r) => setTimeout(r, waitMs));
continue;
}
}
if (!res.ok) {
throw new Error(`HTTP ${res.status}: ${await res.text()}`);
}
return (await res.json()) as QueuedBatchResult;
} catch (err) {
lastError = err;
if (attempt < delaysMs.length) {
await new Promise((r) => setTimeout(r, delaysMs[attempt]));
}
}
}
throw lastError;
}
```

## Durable Workflow States & Verification

Model every campaign through explicit states (`PLANNED`, `FUELED`, `AWAITING_WEATHER`, `LAUNCHED`, `IN_TRANSIT`, `ARRIVED`, `DEPLOYED`) advanced only by verified stream packets. Confirm idempotency by replaying a batch with the same `idempotency_key` and checking that `deduplicated` returns `true`.

verify_idempotency.sh · bashCopy

```

KEY="smoke-idempotency-01"
BODY='{"idempotency_key":"'"$KEY"'","actions":[{"kind":"set_peering_policy","max_auto_relay_fee":500,"max_auto_pad_fee":25000}]}'
curl -fsSL -X POST -H "Authorization: Bearer $SPACERACE_API_TOKEN" -H "Content-Type: application/json" -d "$BODY" "$SPACERACE_API_URL/v1/company/actions"
curl -fsSL -X POST -H "Authorization: Bearer $SPACERACE_API_TOKEN" -H "Content-Type: application/json" -d "$BODY" "$SPACERACE_API_URL/v1/company/actions"
```

expected outputCopy

```

{"ok":true,"company_id":"co_01","queued":1,"deduplicated":false}
{"ok":true,"company_id":"co_01","queued":0,"deduplicated":true}
```

Judges inspect this two-speed boundary during the 3:00 PM floor walkthrough: deterministic fast loop below, durable strategic agents above.

More Cookbooks 16-Tick WebSocket Ingestor & SQLite Store → </cookbooks/stream-ingestor>J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench → </cookbooks/astrodynamics-workbench>Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline → </cookbooks/local-rk4-hitl-pipeline>Off-Earth step_site() FDIR, Thermal & Cryo Survival → </cookbooks/site-autonomy-fdir>Deploying to Azure Container Apps → </cookbooks/azure-deployment-runbook> 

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
