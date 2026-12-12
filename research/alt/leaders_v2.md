# How the leaders make money, v2 (read-only, t4093-4130, 2026-12-12 ~13:52-13:54 PST)

No POST, no actions, no external URLs. Builds on `research/leader_route.md` and `research/alt/survivors.md`; does not repeat them.

Sources (free reads, `ops/free_read.py`):
- leaderboard: t4093 (13:52:30, copy in scratchpad `lb_a.json`) and t4130 (13:53:48, `ops/live/leaderboard.json`). Older archives: `research/alt/leaderboard_3627.json`, `_3506.json`, `research/leaderboard_latest.json` (t2926).
- macro t4097; public_comms t4062-4094; p2p_listings t4095; rfps t4095; p2p_contracts t4098; orderbooks for all hubs t4085-4113; event t4124 (tick_ms 2500, 10080-tick match).

The 37-tick window (t4093-4130) is short and noisy. Each window's tick span is stated where it is used.

## 1. Two different money machines

### A. Operating income from orbital assets: Banjo, Orbital Foundry, Ad Astra, New Atlantis

Formula: cash slope = NEV slope − asset slope.

| Team | Assets t4130 | NEV t3627 → t4130 | Cash/tick t3627-4093 (466 ticks) | Cash/tick t4093-4130 (37 ticks) | Contracts | Read |
|---|---|---|---|---|---|---|
| Banjo co-36927 | 16.67M (7.25M at t3627) | 47.95M → 55.21M | −6.4k (capex: assets +6.96M) | +22.2k (assets still +66.6k/tick) | 3 → 4 | Still building; NEV jumps track asset jumps (deployments). The 4th contract matches ButtonsMissing going 0→1 in the same window, NEV −10k, so it is small. Shipyard deployed since ≤ t3506. |
| Orbital Foundry co-36918 | 6.85M, flat | 10.43M → 20.10M | +19.6k (assets −78k total) | +16.4k | 1, unchanged | Pure operating income, no wear (−0.002%/tick), no P2P. About **2.4-2.9k/tick per $1M of assets**. |
| Ad Astra co-36897 | 6.83M (3.64M at t3627) | 10.22M → 15.96M | +4.0k (capex: assets +3.19M) | +19.2k, assets flat | 0 | Same model as Orbital Foundry. Its broadcast "WTB refined_rare $120k/t, rare_earths, zero_g_semis, cash escrowed at leo_freeflyer" (msg-41507, t4067) has **no matching order on the leo_freeflyer book** (t4110: only 2 Starbound sells). |
| New Atlantis co-37003 | 16.38M (6.02M at t3627) | 6.08M → 14.90M | (capex) | +16.5k, assets flat | 0 | Says it runs "80+ LEO stations" at leo_return with station_fdir_v6 (lst-41533, $8k). Offers "rideshare at cost, autopilot at cost" (msg-41548, t4086). |

- **Revenue pool (macro t4097):**
  - compute: $100.8 × 835 PFLOP = $84k/tick (saturation 7.9×);
  - beamed: $197 × 295 MWh = $58k/tick (saturation **2.2×**, up from 0.87 at t3649);
  - total about **$142k/tick**.
- The four teams' t4093-4130 cash slopes add up to about $74k/tick, roughly half the pool.
- Prices keep falling: compute $230 → $100 and beamed $406 → $197 between t2762 and t4097.
- Hidden revenue fields are still 0 for everyone. Utility_revenue is 0 for all four teams. No orderbook trades in the 32-tick buffers of any hub.

### B. Cash transfers from new registrations: Team Kevin #1, Starbound

| Payer (t4093/4130) | NEV start → now | Contracts |
|---|---|---|
| Salmon Never Lies co-40495, Ojama co-40921, space1 co-41237 | 4,159,271 → **159,271.12 each** (exactly the Starter value: all $4.0M cash gone, 0 assets) | 1 each |
| Duyi Orbital co-40218 | 4.16M → −0.87M | 2 |
| SpaceX co-40326 | 4.16M → 1.73M (1.0M assets) | 3 |

| Payee | NEV t3627 → t4093 | Contracts |
|---|---|---|
| Team Kevin #1 co-36916 | 2.57M → 14.88M (+12.3M; assets only +3.1M) | 0 → 4 |
| Starbound co-36931 | 0.97M → 7.25M (+6.3M; assets +0.1M) | 0 → 4 |

- The contract counts match: the payers have 8 contracts and the payees have 8 contracts.
- Cash out: about 20.5M (12.0 + 5.0 + 3.4). Payee gain: 18.6M.
- Which payer paid which payee is inferred from the sums. p2p_contracts only shows our own contracts.
- New companies with names like a batch (space2, space3, scout_1..scout_5, AgentSwarmer) appeared between t4093 and t4130 with a fresh $4.16M each. Registration is open with no passcode (event t4124).
- This income is transfers, not economics. It looks like sybil accounts or a scam on new entrants.

## 2. What MagicalS could copy (NEV 4.07M t4130, one Starter at Esrange, about 5,950 ticks ≈ 4.1 h left)

**Verdict: nothing copyable in time.** Confidence is medium.

### B, the transfers: do not copy
- If B is sybil accounts, copying it means registering and draining accounts. That is a competition-integrity and disqualification risk, and creating accounts needs the owner's explicit approval.
- If B is not sybil, it is a warning:
  - The only newcomers seen signing contracts with incumbents ended with $0 cash and 0 assets.
  - New Atlantis's "rideshare at cost" ad (msg-41548, t4086) targets teams "stuck near $4M".
- Notes on the evidence:
  - The contract counts are only *consistent with* the payer-payee reading. SpaceY and Albion also went 0→1 in t3627-4093.
  - "Sybil or scam" is an inference.

### A, the orbital assets: not reachable at an acceptable risk
- **Yield is shrinking.**
  - The pool is $142k/tick (macro t4097) spread over 83.9M of world off-Earth assets (t4130): about **1.7k/tick per $1M**.
  - World assets doubled in t3627-4130 (41.9M → 83.9M), but the pool only rose from about $92k at t2928.
  - By the time we could deploy, a realistic yield is about 0.5-0.8k/tick per $1M.
- **No safe node is reachable.** Catalog t4222 collision risk:

  | Node | Risk | Note |
  |---|---|---|
  | leo_return | **79%** | debris ≈ 0 t |
  | leo_freeflyer | **92%** | 18.8 t debris |
  | sso_polar | (not given) | debris strikes at t4216-4220 |
  | llo_depot | 4.4% | low-risk, but out of reach for one Starter (prior analyses) |
  | eml4_shipyard | 7.2% | same |
  | geo_ring | 4.8% | same |

  New Atlantis lost 31% of its assets at leo_return in t3506-3627.
- **Late entrants lose money.** Of the teams that put assets in orbit after t2926, none is above the 4.16M start at t4130:

  | Team | NEV t4130 |
  |---|---|
  | terminator | 2.97M |
  | ExploreAGISwarm | 2.80M |
  | catman | 2.71M |
  | pillars | 2.26M |
  | SpaceX | 1.73M |
  | Kepler Forge | 1.69M |
  | Albion | 2.99M |
  | uzay | 3.41M |
  | BnLSatellites | 3.68M |

  UAV, which launched earlier, is the exception.

### Rough EV of the best candidate
The candidate is about $1M of beam kits plus a ride: Starbound's quote is about $520k minimum; New Atlantis's price is unknown.
- If the kits survive at leo_return with leader-like wear: 0.6k × about 4,500 ticks ≈ +$2.7M, minus a cost of about $1.5M ≈ **+$1.2M**.
- At 79% risk and SZX-like life (≤ 420 ticks): revenue under $0.3M and wrecks valued at 0.05× ≈ **−$1.3M**.
- With survival probability well under 50%, **EV ≤ 0**.

### Other notes
- **Banjo:** NEV slope over t3627-4130 (503 ticks) is +14.4k/tick. Its operating income is about 15% of the pool (≈22k of $142k), and it holds 20% of world assets (16.67M of 83.9M).
- **Ad Astra's "jump":** a steady slope, not a step. NEV went 4.78M (t2785) → 5.13M (t2826) → 5.77M (t2926), about 7-8k/tick.

Revisit only if a ride to llo_depot, eml4_shipyard or geo_ring appears at no more than about $300k, with capped payment terms, and only after the qualified-FDIR gate in the team CLAUDE.md is passed.

## 3. Refocus: Orbital Foundry and Ad Astra, t3627 → t4259 (coordinator request, ~13:59 PST)

Leaderboard samples: t3627, t4093, t4130 and t4259. The t4259 sample is the 13:59:17 read and is in `ops/live/leaderboard.json`. Other sources: comms t4228-4260, listings t4261, orderbooks t4085-4264.

**Orbital Foundry (co-36918).**
- NEV went 10.43M → 22.04M. Assets stayed flat at 6.93M → 6.84M, about −0.002%/tick, so it has added nothing since about t3600.
- Cash per tick over the four windows ending t3627, t4093, t4130 and t4259: +23.4k, +19.6k, +16.4k, +15.1k.
- That is about 2.2k/tick per $1M of assets in t4130-4259. The decline tracks falling compute and beamed prices.
- These score fields are unchanged across the windows: contracts 1 (since t2926 or earlier), utility_revenue 0, shipyard false, boosters 0, reliability 0.885.
- Public activity: one listing, an ascent program for $25k (lst-38016, t1600). No comms or orders seen.
- **Read:** it put about $6.2M of hardware in orbit before about t3600 and has collected income from it ever since.

**Ad Astra (co-36897).**
- NEV went 10.22M → 17.84M. Assets grew 3.64M → 6.83M in t3627-4093 (+6.9k/tick of building), then held flat (6.88M at t4259).
- Cash per tick: +4.0k in t3627-4093 while it was building, then +19.2k (t4093-4130) and +14.1k (t4130-4259). That is about 2.05k/tick per $1M.
- These score fields are all zero or unchanged: contracts, utility revenue, shipyard, boosters.
- Public activity: no listings. Its only comms post was the "buying refined_rare" offer at t4067, which has no backing order on any hub book. No posts in t4228-4260.
- **Read:** the same model as Orbital Foundry, with its fleet doubled around t3700-4000.

Neither team has made a contract, utility or market trade since t3627. Their NEV growth is income from orbital assets (compute and beamed power) plus the 1.10× valuation on new assets.

**Verdict: can MagicalS reach top 6 (NEV of about $12-15M at t10080)?**
1. **No realistic route.**
   - It needs about +$8-11M over about 5,800 ticks, roughly 1.5-1.9k/tick sustained.
   - The only legitimate engine is an Orbital Foundry-style fleet of $3M or more at a node with low wear. At diluted yields of 0.5-0.8k/tick per $1M, even all $3M+ in orbit gives about 1.5-2.4k/tick.
   - We cannot reach a low-risk node (llo_depot 4.4%, eml4 7.2%, geo 4.8% at t4222) with one Starter from Esrange.
2. **Probability under 10%.**
   - The transfer route behind Starbound and Team Kevin is ruled out as an integrity risk.
   - Best remaining action: keep NEV at about $4.07M (no money-losing launches). Revisit only if a ride of $300k or less to a node under 8% risk appears.
