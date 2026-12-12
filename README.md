# MagicalS: the space company that knew when not to fly

**Team MagicalS · company `co-38557` · Space Race (Durable Intel), 12 Dec 2026 · home pad Esrange, Sweden (67.9° N)**

Judges' walkthrough (one page, with the system map and the 75-second talk track): [`docs/judges_walkthrough.html`](docs/judges_walkthrough.html).

## The 30-second story

Low Earth orbit in this match turned Kessler-saturated. Our sampler reads the free catalog every 60 s. For most of the afternoon, every low orbit we can reach (`sso_polar`, `leo_return`, `leo_freeflyer`) sat at or near **100 % collision risk**. Then three cascades hit: `leo_return` twice (6 collisions at ticks 5094–5111, 5 more at 5385–5394) and `sso_polar` (13 collisions at ticks 5580–5610).

MagicalS is an autonomous, risk-gated swarm. **Claude Fable 5.2 makes the calls; code holds the rails.** It plans complete missions as playbooks, lab-validates every ascent, and lets money move only when deterministic gates say yes. In this sky the gates said no, so the company held its capital and waited for a window.

| Free leaderboard | NEV |
|---|---|
| Every team at the start | $4,159,271 ($4.0M cash + a $159,271 Starter Lifter) |
| **MagicalS**, tick 5711, rank 47 | **$4,065,869**: −2.2 %, all of it propellant and two stands at ticks 2675–2696, flat since |
| Rank-6 bar, tick 5711 | $4,181,644, **$116k above us** |
| Leading orbital fleets across the cascades | off-Earth assets down 60–98 % (e.g. Banjo $20.7M → $8.0M, New Atlantis $17.3M → $0.4M) |

Sources: free `GET /v1/leaderboard` snapshots (local only); `research/alt/sunk_fuel_launch.md` for the starting NEV.

## Architecture

```mermaid
flowchart LR
  subgraph Game["Space Race server"]
    S["free stream"]
    R["free reads<br/>catalog · macro · rfps · leaderboard"]
    A["actions / test stands"]
  end
  subgraph Data["Data plane"]
    I["ground/ingest.py"] --> PG[("Postgres ledger<br/>append-only fsm")]
    CR["ops/catalog_refresh.sh<br/>risk + price, 60 s"] --> RH[["risk_history · macro"]]
    DW["durable/worker.py"]
  end
  subgraph Think["Think and watch"]
    F["swarm/decider.py<br/>Claude Fable 5.2"]
    C["swarm/candidates.py<br/>4 × Sonnet 5.5 + code judge"]
    SN["swarm/sentinel.py<br/>black swans, 5 s"]
    N["swarm/narrate.py<br/>Haiku 5.5"]
    W["ops/watch.py · ops/rfp_watch.py"]
  end
  subgraph Act["Act"]
    PB["daemon/playbook.py"] --> G{"daemon/autogate.py<br/>gates, fail closed"}
    G --> L[["single writer<br/>lock + allowlist"]]
    GU["guard / FDIR"]
  end
  subgraph Azure["Azure (hack-rg)"]
    CA["Container App feed-magicals"] --> APG[("Azure PG magicals")]
  end
  S --> I
  S --> CA
  R --> CR
  PG --> F
  PG --> SN
  RH --> C
  C -->|ranked candidates| F
  SN -->|threat: scoped pause| G
  SN -->|wake on event| F
  F -->|soft knobs, never actions| G
  PG --> DW
  DW -->|wake on key steps| F
  PG --> N
  L -->|the only send path| A
```

| Layer | What it does | Code |
|---|---|---|
| Stream ingest | Polls the free stream into the local Postgres ledger; dedups on (epoch, recovery, seq); buffers to disk while Postgres is down. | `ground/ingest.py`, `ops/run_ingest.sh` |
| Cloud mirror | Azure Container App `feed-magicals` writes the same stream into Azure PG. No ingress, no game actions. | `docs/AZURE.md` |
| Durable | Every playbook step and Fable decision becomes a workflow transition (idempotent). Key events (first spend, launch, failure, deploy) wake Fable. Runs in backlog mode until the organiser endpoint is set, then back-fills in order. | `durable/worker.py` |
| **Fable decider** | Claude **Fable 5.2** (effort high), every 20 ticks and on events. It reads a numbers-only snapshot (risk history, prices, rank thresholds, playbook gates, the candidate table); text written by other teams never reaches it. It returns a validated JSON policy with its own risk estimate, valid 60 ticks (30 in event mode). Hold never relaxes anything. Prompt adapted from our pre-event director prompt, which scored 5/5 on trap scenarios. | `swarm/decider.py`, `swarm/prompts/director_magicals.md` |
| **Parallel candidates** | Up to 4 Sonnet 5.5 calls, one per hypothesis (orbit × now / wait / post-shock). A deterministic judge recomputes expected ΔNEV at match end and P(reach rank 6), with lifetime capped by measured wear (~420 ticks). | `swarm/candidates.py` |
| **Black-swan sentinel** | Every 5 s. Integrity threats (unexplained spend, stale feed, epoch change, failed-order burst) pause all spending. An orbit-bound threat (collision burst, our asset hit) pauses only routes into that orbit. Every threat also wakes Fable with an opportunity check: what did the shock remove, which routes are untouched, wait or probe? | `swarm/sentinel.py` |
| Narrator | Haiku 5.5 picks one code-written wording per event (pre-event eval 5/5). | `swarm/narrate.py` |
| Playbook executor | JSON missions (register, upload, stands, build, transfer, launch, deploy, bind FDIR). Append-only FSM plus idempotency keys: a restart never sends twice. | `daemon/playbook.py`, `ops/playbooks/*.json` |
| Gates | Pure-read checks, fail closed (missing or stale data = no). | `daemon/autogate.py` |
| Single writer | One process sends: `meta.writer` must be `daemon` and it must hold the Postgres advisory lock. Every action kind is allowlisted and field-checked. Added after our sister team lost money to two order placers sharing a token. | `daemon/live.py`, `daemon/handover.py`, `ground/send_batch.py` |
| Guard / FDIR | Every tick: missing autonomy program, bus > 345 K, battery < 20 %, faults, impacts, overwritten programs. Every asset carries onboard FDIR (thermal, power, CME, evade). | `daemon/guard.py`, `daemon/safeguards.py`, `site/*.py` |

### Who decides what

| Fable may set (soft) | Bounds | Code-only hard rails |
|---|---|---|
| Hold / pause / resume / arm one route | Esrange → `sso_polar`, Tenerife → `leo_freeflyer`, Tenerife → `leo_return` | Single writer lock; the captain released the pen on record at 14:09 |
| Risk gate | 5–25 % sustained over 10–30 samples, no sample gaps | Allowlist and strict field checks for every action |
| Power-price gate | $200–450 / MWh | Cash never below $3.0M |
| Budget | $0–1M per route | 2nd launch only after code sees the 1st asset healthy for 100+ ticks |
| Optional playbooks | metals probe, pad rental | No costed prep after tick 7700, no launch after 8600, endgame from 8640 |
| — | — | Sentinel emergency pause (Fable cannot lift it) |

Live gate status (`.venv/bin/python daemon/playbook.py status`, tick 5711, condensed):

```
esrange_beam_v2              wait reg_bp: risk at sso_polar 100.0% > 10% within the last 20 samples
tenerife_beam_v2             wait reg_bp: risk at leo_freeflyer 100.0% > 10% within the last 20 samples
tenerife_leo_return_beam_v1  wait reg_bp: risk at leo_return 100.0% > 10% within the last 20 samples
sentinel emergency_pause     scope=nodes [leo_return, sso_polar]  (5 collisions at sso_polar, ticks 5695-5707)
```

## What it did on its own (hands-off since 14:09 PST)

| When | Who | What |
|---|---|---|
| 14:18 | Fable → executor | Enabled pad rental: Esrange pad public at $2,900 / launch and $22 / pass (receipt tick 4726); listing `lst-43488` (tick 4736). |
| 14:34 | Fable → executor | Armed a $924 metals probe at `leo_return` with its own risk estimate. The server rule: buying in orbit needs an assembly at that node. Refused, $0 charged, stopped after one try. |
| 14:48 → | Sentinel → Fable | Collision bursts at `leo_return` and `sso_polar`: node-scoped pauses, Fable woke in event mode and held. |
| every ~50 s | Fable + candidates | 72 Fable decisions and 55 code-judged candidates logged by 15:07; all holds, every launch scored around −$400k. |

## Flight guidance and onboard autonomy

| Program | Target | Validation (lab, not server) |
|---|---|---|
| `flight_sw/esrange_ascent_v1.py` | `sso_polar` from Esrange, az −15° | 1,300 / 1,300 runs to orbit |
| `flight_sw/tenerife_ascent_v1.py` | `leo_freeflyer` (az 86.5°) and `leo_return` (az 44.75°) from a rented Tenerife pad | 2,200 / 2,200 and 2,000 / 2,000 |
| `flight_sw/esrange_booster_rtls_v1.py` | Stage-1 drone-ship landing | 49 / 49 (needs 50 t left at separation) |
| `site/beam_magicals.py`, `site/compute_v2.py`, `site/launcher_safe_v2.py` | Onboard FDIR | Kessler stands run before money moves |

The guidance law is our sister team's `ascent_v1`, reused unchanged (each header says so). The lab harness (`tools/lab_check_*.py`, `tools/lint_vm.py`) is calibrated to a real server stand flight of the same rocket.

## Research agents (read-only, $0, in `research/`)

| File | Verdict |
|---|---|
| `launch_go_nogo.md` | NO-GO for LEO / SSO at tick ~2,798: every launch case negative. |
| `zerog/*.md` | Zero-g fab: about −$700k (two flights, unproven return). |
| `alt/geo_beam.md` | GEO beam: one Starter cannot carry a station there. |
| `tenerife/economics_leo_freeflyer.md` | Hold: wear, not just collisions, decides survival. |
| `top6/*.md`, `alt/leaders_v2.md` | How the leaders earn; asset jumps are bought hardware; booster recovery does not pay. |
| `trade/*.md`, `rfps_contracts.md` | Pad rental (done), licensing, arbitrage, RFPs. |
| `variants.md` | All three launch routes side by side. |

## Run it

```bash
cp .env.example .env            # your own SPACERACE_API_TOKEN (and ANTHROPIC_API_KEY); never commit .env
ops/swarm_up.sh                 # Postgres, ingest, watchers, sampler, shadow daemon, swarm loop
ops/swarm_status.sh             # one screen: every process, feed age, tick, cash, writer
.venv/bin/python daemon/playbook.py status   # each playbook's next step and the gate blocking it
```

Going live, the single-writer rule and the emergency stop are in `docs/RUNBOOK.md`; the Azure mirror in `docs/AZURE.md`.

## Tests

Offline, against throwaway Postgres schemas, live HTTP blocked. 12 Dec 2026, 14:50 PST:

| File | Checks |
|---|---|
| `daemon/test_send_kinds.py` | 253 |
| `daemon/test_fable_policy.py` | 140 |
| `daemon/test_playbook.py` | 65 |
| `daemon/test_budget_stand.py` | 51 |
| `daemon/test_safeguards.py` | 27 |
| `daemon/test_m1_guard.py` | 18 |
| `daemon/test_live.py` | 17 |
| `daemon/test_route_guard.py` | 15 |
| `swarm/test_sentinel.py` | 57 |
| `swarm/test_candidates.py` | 14 tests |
| `durable/test_worker.py` | ok |

## Built with Claude

- Runtime: Claude **Fable 5.2** decider, **Sonnet 5.5** parallel candidates, **Haiku 5.5** narrator.
- Build: Claude Code wrote the code; dozens of Claude Code subagents ran the research, lab validation, reviews and deployment in parallel.
- `CLAUDE.md` holds the team rules; `spacerace-docs/` the offline protocol and physics docs.

Secrets (`.env`, `.mcp.json`), the ledger (`pg/`), logs and live caches are gitignored.
