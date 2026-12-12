# MagicalS: the space company that knew when not to fly

**Team MagicalS · company `co-38557` · Space Race (Durable Intel), 12 Dec 2026 · home pad Esrange, Sweden (67.9° N)**

## The 30-second story

Low Earth orbit in this match is Kessler-saturated. Our sampler read the free catalog every 60 s. Across 32 samples from tick 3573 to tick 4321, `sso_polar` and `leo_equatorial` sat at **100 % collision risk** in every sample. `leo_freeflyer` ran between 18 % and 100 %, and `leo_return` between 69 % and 100 %.

MagicalS is an autonomous, risk-gated swarm. It reads the sky every tick, plans complete missions as playbooks and has every launch step lab-validated. A launch step then has to pass hands-off gates that are deterministic and fail closed. In this sky the gates said **no**, so the company held its capital.

Every team started with $4,000,000 cash plus a Starter Lifter on the pad worth $159,271, so starting NEV was **$4,159,271**.

| Free leaderboard | NEV | Against the $4,159,271 start |
|---|---|---|
| **MagicalS** (co-38557), tick 4587, rank 48 of 105 | **$4,065,869** (cash $3,906,242 + rocket $159,271 + inventory $356) | **−$93,402 (−2.2 %)** |
| Sister team SZX (co-36921), tick 3506, its low point | $1,673,708 | **−$2,485,563 (−60 %)** |
| SZX, tick 4587 | $4,936,567 | +$777,296 (its row shows 1 completed contract) |

Our −$93,402 went on propellant and two qualification stands at ticks 2675–2696 (`research/earth_levers.md`). NEV has been flat since then.

SZX flew into low Earth orbit and lost 60 % of its value before it recovered. We kept SZX's tested guidance law and its single-writer discipline, and added one thing: **a gate that has to say yes before any money moves.** With the gate, our worst case is fixed in advance: $400k per playbook and a $3.506M cash floor.

Sources: free `GET /v1/leaderboard` snapshots at ticks 2785, 2826, 2926, 3506, 3592, 3627, 4259 and 4587 (`research/alt/leaderboard_*.json` and `ops/live/leaderboard.json`, local only), and `research/alt/sunk_fuel_launch.md` for the starting NEV.

## Architecture

```mermaid
flowchart LR
  subgraph Game["Space Race server"]
    S["free stream<br/>GET /v1/company/stream"]
    R["free reads<br/>catalog · macro · rfps · leaderboard"]
    A["POST actions / test stands"]
  end
  subgraph Local["Local, always on (ops/swarm_up.sh)"]
    I["ground/ingest.py"] --> PG[("Postgres ledger :55433<br/>stream_packets · fsm · action_batches<br/>human_requests · decisions · meta")]
    CR["ops/catalog_refresh.sh<br/>risk + price sampler, 60 s"] --> RH[["logs/risk_history.jsonl<br/>ops/live/macro.json"]]
    PG --> W["ops/watch.py<br/>alerts + status"]
    RF["ops/rfp_watch.py<br/>RFP waves, 60 s"]
    D["daemon/main.py<br/>guard · FDIR · budget · M1/M2"]
    PB["daemon/playbook.py<br/>playbook executor"]
    G{"daemon/autogate.py<br/>hands-off gates<br/>fail closed"}
    L[["single-writer lock<br/>meta.writer + advisory lock"]]
    ST["swarm/strategist.py<br/>Fable 5.2"]
    N["swarm/narrate.py<br/>Fable 5.2"] --> NL[["logs/narration.log"]]
  end
  subgraph Azure["Azure (hack-rg)"]
    CA["Container App feed-magicals"] --> APG[("Azure PG db magicals<br/>cloud_feed")]
  end
  S --> I
  S --> CA
  R --> CR
  R --> RF
  PG --> D
  PG --> ST
  ST -->|decisions, human_requests<br/>never actions| PG
  PG --> N
  RH --> G
  PB --> G
  G -->|all gates pass| L
  L -->|only the lock holder sends| A
  D --> PB
```

In words, the loop is ingest, then ledger, then the observers, the AI strategist, the playbook executor and the gates. A send happens only when the gates pass and the single-writer lock is held.

| Layer | What it does | Code |
|---|---|---|
| Stream ingest | Polls the free event stream into the local Postgres ledger (port 55433). It deduplicates on (epoch, recovery, seq) and buffers to disk while Postgres is down. | `ground/ingest.py`, `ops/run_ingest.sh`, `ground/schema.sql` |
| Cloud mirror | The Azure Container App `feed-magicals` polls the same stream into Azure Postgres (database `magicals`, table `cloud_feed`). It has no ingress and makes no game actions. | `docs/AZURE.md` |
| Watchers | `watch.py` raises alerts for hazards, spend, stale feed and launches. `rfp_watch.py` catches RFP waves before their deadlines. `catalog_refresh.sh` samples per-node collision risk and the macro prices for the gates. | `ops/watch.py`, `ops/rfp_watch.py`, `ops/catalog_refresh.sh` |
| AI strategist and narrator | Claude **Fable 5.2** (`claude-fable-5-2`, set in `swarm/common.py`) reads the ledger every 40 ticks. It writes `decisions` and deduplicated `human_requests`, and **never sends an action**. The narrator turns each decision into one plain sentence. Without an API key, both fall back to rules. | `swarm/strategist.py`, `swarm/narrate.py`, `swarm/run.sh` |
| Playbook executor | Runs multi-step missions written as JSON: register, upload, stands, build, launch, bind FDIR. State lives in an append-only FSM plus idempotency keys, so a restart never sends twice. | `daemon/playbook.py`, `ops/playbooks/*.json` |
| Hands-off gates | Pure-read checks that fail closed. Each step waits and logs the reason it is blocked. | `daemon/autogate.py` |
| Single writer | One process sends. `meta.writer` must be `daemon`, and that process must also hold a Postgres advisory lock. Every other process is an observer. We added this rule after the sister team lost money to two order placers sharing one token. | `daemon/live.py`, `daemon/handover.py`, `ground/send_batch.py` |
| Guard / FDIR | Every tick it scans our assets for: no autonomy program bound, bus temperature above 345 K, battery below 20 %, faults, impacts, and programs overwritten. Every asset must carry an onboard site-autonomy program that handles safe-hold, thermal and power, and evades when collision risk exceeds 1.2 %. | `daemon/guard.py`, `daemon/safeguards.py`, `site/*.py` |
| Budget | Reserves money before each paid action and enforces an hourly cap, a stand cap, the cash floor and endgame mode. | `daemon/budget.py`, `daemon/config.py` |

### The gates (`daemon/autogate.py`, values from `ops/playbooks/*_beam_v1.json` and the ledger `meta`)

1. **Sustained risk.** Before any preparation step, the last **20 risk samples** at the target node must all be **≤ 10 %**. The newest sample must be less than 150 s old. The launch step itself needs ≤ 20 % over the last 5 samples, and clear weather.
2. **Price.** The beamed-energy clearing price must be **≥ $350**, read from `macro.json` less than 150 s old.
3. **Deadline and endgame.** Preparation stops after tick 8000 and launch after tick 8600. No launch is allowed once the budget's endgame begins.
4. **Spending cap.** At most **$400k** per playbook. Any action that would cross the cap goes to a human for approval.
5. **Cash floor.** No costed action may take cash below **$3,506,000** (`meta.budget.floor_usd`).
6. **One launch.** Each playbook may make at most one Earth launch. Failed attempts count.
7. **Route lock.** Once one playbook has spent money or launched, every other playbook stays parked.

Output of `.venv/bin/python daemon/playbook.py status` at tick 4340, condensed from its JSON:

```
esrange_beam_v1   LOADED 0/14  auto cap 400000 max_launches 1  spend 0
  wait reg_bp: gate max_risk_pct_sustained: risk at sso_polar 100.0% > 10% within the last 20 samples
tenerife_beam_v1  LOADED 0/16  auto cap 400000 max_launches 1  spend 0
  wait reg_bp: gate max_risk_pct_sustained: risk at leo_freeflyer 100.0% > 10% within the last 20 samples
```

The AI strategist kept proposing "use the one launch, but only for a paying customer" (`logs/narration.log`). The deterministic gates refused, and gave the reason in numbers. The language model proposes; the gate disposes.

## Flight guidance and onboard autonomy

| Program | Target | Validation |
|---|---|---|
| `flight_sw/esrange_ascent_v1.py` | `sso_polar` from Esrange, azimuth −15° | **1,300/1,300** lab runs reach orbit. Lint OK, behaviour frames 12/12 (`research/flight/esrange_ascent.md`) |
| `flight_sw/tenerife_ascent_v1.py` | `leo_freeflyer` from a rented Tenerife pad, azimuth 86.5° | **2,200/2,200** lab runs, including the 2,390 m altitude-offset case (`research/tenerife/ascent_tenerife.md`) |
| `site/beam_magicals.py`, `site/launcher_safe_v2.py`, `site/compute_v2.py` | Onboard FDIR: thermal, power, CME, debris strike, evade | Stand requests in `site/stand_autonomy*.json`; each playbook runs a paid Kessler stand before it builds |

The guidance law is SZX's `ascent_v1`, reused unchanged from our sister team. Each program header says so. The lab harness (`tools/lab_check_*.py`, `tools/lint_vm.py`, `tools/frames.py`, `twin/`) is calibrated to a real server stand flight (SZX's, same rocket).

## Research agents (read-only, $0, in `research/`)

The agents could not send actions; they only wrote verdicts.

| File | Verdict |
|---|---|
| `launch_go_nogo.md` | **NO-GO** at tick ~2,798. Keep the fuelled rocket on the pad; every launch case has negative expected NEV. |
| `tenerife/economics_leo_freeflyer.md` | **Hold.** Freeflyer risk climbed again, from 8.85 % to 13.5 %. |
| `alt/geo_beam.md` | **NO-GO** for a GEO beam station delivered by the second stage only. Break-even needs about $517k of lifetime revenue. |
| `alt/sunk_fuel_launch.md` | **Keep it on the pad.** A launch gives a short NEV bump, but the value at match end is negative in every case. |
| `zerog/factory_plan.md`, `zerog/return_plan.md` | Zero-g fab: **conditional NO-GO**, requiring a return path, a qualified ascent and the risk gate. |
| `leader_route.md`, `alt/leaders_v2.md`, `alt/survivors.md`, `top6/*.md` | How the leaders earn: hardware with revenue that survives. Contracts do not explain the top NEVs. |
| `trade/*.md`, `rfps_contracts.md` | Zero-cost revenue routes: software licensing, a public pad tariff, and RFP waves. |

## Run it

```bash
cp .env.example .env            # put your own SPACERACE_API_TOKEN in it (never commit .env)
ops/swarm_up.sh                 # idempotent: Postgres, ingest, watcher, shadow daemon, RFP watcher, strategist
nohup ops/catalog_refresh.sh >/dev/null 2>&1 &   # risk + price sampler the gates read (without it they fail closed)
ops/swarm_status.sh             # one screen: up/down, feed age, tick, cash, writer, alerts, narration
.venv/bin/python daemon/playbook.py status   # each playbook's next step and the gate blocking it
ops/swarm_down.sh               # stop (add --pg to stop our Postgres)
```

The full procedure, including the single-writer rule and the emergency stop, is in `docs/RUNBOOK.md`. The Azure mirror check is in `docs/AZURE.md`. `./run.sh <cmd>` loads this team's token. `./check.sh` runs a free `whoami`.

## Tests

`daemon/test_*.py` run offline against throwaway Postgres schemas, with live HTTP blocked. On 12 Dec 2026, around 14:06 PST, the 7 files passed **407 checks**:

| File | Checks |
|---|---|
| `test_send_kinds` | 214 |
| `test_playbook` | 65 |
| `test_budget_stand` | 51 |
| `test_safeguards` | 27 |
| `test_m1_guard` | 18 |
| `test_live` | 17 |
| `test_route_guard` | 15 |

```bash
for t in daemon/test_*.py; do .venv/bin/python "$t"; done
```

## Built with Claude Code

- `CLAUDE.md` holds the team rules.
- `spacerace-docs/` holds the offline protocol and physics docs.
- The MCP server is `sdk/mcp_server.py`.
- Claude Code subagents did the research and the lab validation.
- Fable 5.2 is the always-on strategist and narrator.

Secrets (`.env`, `.mcp.json`), the ledger (`pg/`), logs and live caches are gitignored.
