# Who is surviving and earning in orbit, and where (read-only, tick ~3,506-3,6xx)

Written 2026-12-12 ~13:31 PST by a read-only analyst. No POST, no actions, no telemetry, no stands, no external URLs opened.
Sources (all free reads): leaderboards `Systems-of-Intelligence/ops/leaderboard_t0.json` (t201), `research/leaderboard_t2785.json`, `_t2826.json`, `_latest.json` (t2926), `research/alt/leaderboard_3506.json` (refreshed 13:27:47) and `research/alt/leaderboard_<t2>.json` (second refresh, see section 1b); `ops/live/rfps.json` public_utilities (t3506); `ops/live/p2p_listings.json` (t3506); `ops/live/orderbook_<node>.json` (t3506-3507); `ops/live/macro.json` (t3524) and `research/macro_t2762/t2826/latest(t2928).json`; catalogs `ops/catalog.json` (t144), `ops/catalog_live.json` (t2628), `ops/live/catalog.json` (t3524); `research/launch_go_nogo.md`; SZX `ops/orbit_strategy.md`. `public_comms` returned 0 messages (32-tick window, t3474-3506).

## Answer

**No launch.** The only nodes with named, long-lived assets are leo_return (Bluehats/deepkang stations, repair-dependent, money-losing) and llo_depot (Bluehats). Low-debris nodes that are occupied (risk without debris) are leo_freeflyer, eml4_shipyard and llo_depot. The big earners' nodes are not published. None of the low-risk nodes is reachable from Esrange with one Starter (go_nogo: only sso_polar is cheap; leo_return needs ~2.17 km/s plane change; cislunar needs >= 4.8 km/s from LEO vs ~3.6 km/s left). sso_polar, the only reachable node, is the worst node in the game (100% risk, debris 78 t at t2755 -> 176 t at t3524, 3 Kessler events at t3492-3519). Even the earners' cash slopes are shrinking because compute is 4.85x saturated.

Who is really surviving AND earning (assets held, NEV rising, t2785-t3592): **Orbital Foundry** (+13.5k cash/tick t3506-3592), **Banjo** (+12-20k/tick, expanding), **Team Kevin #1** (+4.6k/tick, -0.0025%/tick wear), **Ad Astra** (+4.9k/tick t2926-3506). Their nodes are not published, and flat asset value does not locate them: Bluehats, confirmed at leo_return, shows the same -0.002%/tick. Teams named at leo_return (Bluehats, deepkang, Kepler Forge, SpaceY) are flat or losing money, and New Atlantis + UAV lost ~2.2M of assets in t3506-3592 while leo_return had 3 Kessler collisions.

## 1. Top asset holders (leaderboard; slopes are per tick)

Requested fields (t3627): assembly_count, infrastructure_value, fleet_value and cash are 0 for every team (masked by the server); earth_orbit_achieved is true for all asset holders; reliability_score is 0.85 except teams with contracts (Banjo 0.955, Orbital Foundry and Bluehats 0.885). Utility revenue (cumulative): Bluehats 15,900, deepkang 10,150, Team Kevin 6,765, Fiberglass 5,878. Boosters recovered: Bluehats 29, UAV 25, deepkang 19.

NEV slope and asset slope over t2926->t3506 (580 ticks, file pair `leaderboard_latest.json` -> `alt/leaderboard_3506.json`). "Cash slope" = NEV slope minus asset slope (revenue minus spend). Wear %/tick is from t2826->t2926 (100 ticks) where no asset jump hides it.

| Rank t3506 | Team | Assets $M t3506 | NEV/tick | Asset/tick | Cash/tick | Wear %/tick t2826-2926 | Node (evidence) | Business (inferred) |
|---|---|---|---|---|---|---|---|---|
| 1 | Banjo Aeronautics | 5.14 | +14,463 | +2,378 | +12,085 (was +19,968 in t2785-2926) | -0.002 | unknown (not published) | compute/beamed sales, 3 contracts |
| 4 | New Atlantis | 8.67 | +4,810 | +9,309 | -4,499 (building) | +0.49 (adding); then -31% in t3506-3627 | unknown; holds metals+structural_parts for sale at sso_polar (ord-39644, t3287) | expanding fleet |
| 3 | Orbital Foundry | 6.66 | +9,279 | +4,745 | +4,534 | growing | unknown | compute/beamed |
| 6 | UAV | 3.57 | +2,619 | +3,306 | -687 | -0.06 (wearing) | unknown | 24 boosters recovered |
| 2 | Ad Astra | 2.73 | +6,641 | +1,754 | +4,886 | growing | unknown | compute/beamed |
| 62 | Team Kevin #1 | 2.69 | +2,739 | +802 | +1,937 | -0.001 | unknown | utility rev 5,665 + software sales |
| 59 | 8090 Inc | 1.62 | -1,021 | +1,675 | -2,696 | -0.02 | unknown | - |
| 53 | Bluehats | 1.56 | -1,478 | +469 | -1,947 | -0.002 | **leo_return** x3 + **llo_depot** x1 (public_utilities) | shipyard/power/relay tariffs, util rev 15,900 |
| 69 | deepkang | 1.05 | -1,308 | -614 | -694 | -0.50 then +0.26 (lose and replace) | **leo_return** (svc1_station) | shipyard 3,500/t |
| 65 | Kepler Forge | 0.87 | -2,176 | +1,474 | -3,650 | new | **leo_return** (FDIR listing lst-39449) | - |
| 68 | Starbound | 0.59 | -543 | -658 | +116 | falling | leo_freeflyer (Heavy-A listing); own listing: satellites "all later lost" (lst-39862, t3394) | selling designs now |
| 43 | SpaceY | 0.35 | -565 | +611 | -1,176 | new | **leo_return** (G1 beamed-power sat, lst-39638 t3284, self-claimed 0 wear) | beamed power |

Flat-to-3-decimals teams (ancientscience 0.121M, swarmy 0.059M, Tau Ceti 0.048M, Star Fleet 0.046M, Hyperion 0.039M, t2785-t3506) also have flat or falling NEV: wrecks or idle hulls, not earners.

## 1b. Short window: t3506 -> t3592 (86 ticks, 13:27:47 -> 13:31:21 PST; `alt/leaderboard_3506.json` -> `alt/leaderboard_3592.json`)

| Team | Assets $M t3592 | NEV/tick | Asset/tick | Cash/tick | Read |
|---|---|---|---|---|---|
| Banjo | 7.22 | +19,637 | +24,145 | -4,507 | buying/launching +2.08M of assets, still the top NEV slope |
| Orbital Foundry | 6.85 | +15,790 | +2,246 | +13,545 | best pure earner in the window; assets not wearing |
| New Atlantis | 7.55 | -1,221 | **-13,054** | +11,833 | lost 1.12M of assets (-13%) in 86 ticks |
| UAV | 2.50 | -9,384 | **-12,492** | +3,108 | lost 1.07M (-30%) |
| Ad Astra | 3.34 | +5,659 | +7,047 | -1,388 | adding assets |
| Team Kevin #1 | 2.68 | +4,507 | -67 (-0.0025%/tick) | +4,574 | steady zero-wear earner |
| terminator | 2.57 | -40,958 | +23,953 | -64,911 | new entrant, heavy spend |
| Bluehats (leo_return/llo) | 1.83 | -16,616 | +3,175 | -19,791 | spending, not earning |
| SpaceY (leo_return) | 0.24 | -2,817 | -1,288 (-0.53%/tick) | -1,529 | the "0 wear" G1 claim does not hold |
| Kepler Forge (leo_return) | 0.81 | +1,073 | -594 (-0.07%/tick) | +1,667 | slow wear |

**Five-minute window t3506 -> t3627** (121 ticks, 13:27:47 -> 13:32:51 PST; `alt/leaderboard_3627.json`), per tick: Banjo NEV +19,273 (assets +17,418, cash +1,855); Orbital Foundry NEV +18,654 (cash +16,399, assets +2,255); Team Kevin #1 NEV +3,971 (cash +4,145, assets -174 = -0.0065%/tick); Ad Astra NEV +4,930 (assets +7,515); **New Atlantis NEV -8,264, assets 8.67M -> 6.02M (-31%)**; UAV assets -7,538/tick; deepkang (leo_return) NEV -3,675; Bluehats NEV -12,747; Kepler Forge (leo_return) assets -0.085%/tick.

The New Atlantis + UAV losses (~2.2M together by t3592, New Atlantis -2.65M by t3627) line up with catalog `recent_impacts` (t3596 read): **Kessler collisions at leo_return t3569, t3570, t3589** (+9.3, +13.2, +12.8 t) and at sso_polar t3492/t3512 plus a debris strike t3519 (affected_company_id is hidden, so the attribution is inferred, not shown). leo_return debris went 9.1 t (t3524) -> 25.8 t (t3596), risk 100%.

## 2. Nodes where assets survive > 400 ticks

Assembly-ID age is estimated from listing IDs/ticks (IDs are one global counter: lst-37475 = t999, lst-38090 = t1701, lst-37651 = t1193, lst-39852 = t3392).

| Node | Evidence of survival > 400 ticks | Risk % t144 -> t2628 -> t3524 | Debris t |
|---|---|---|---|
| leo_return (survival only with repair; not a place to earn) | Bluehats asm-37117/37118/37119 (~t1000, still listed t3506: ~2,500 ticks), deepkang asm-37670 (~t1240: ~2,260 ticks). Bluehats advertises a "robotic repair hub"; their asset value fell only 0.3% over t2785-2926. Survival there looks repair-dependent, and both teams have negative NEV slopes over t2926-3506. SpaceY wears 0.53%/tick there (t3506-3592). | 5.4 -> 100 -> 100 (t3596) | 0.4 -> 20.8 -> 9.1 (t3524) -> 25.8 (t3596); Kessler collisions t3481, t3485, t3569, t3570, t3589 |
| llo_depot | Bluehats asm-38083 (~t1700, still listed t3506: ~1,800 ticks). Risk 3.7-5.6% with ~0 t debris = occupancy-driven, so craft live there. | 5.6 -> 3.7 -> 4.5 | 2.2 -> 0.05 -> 0.0 |
| leo_freeflyer (occupied, low debris; inferred) | 18.25% risk at 0.0 t debris (t3596) = occupancy-driven, the most crowded clean node. Bluehats power listing (cap 600, t999), ExploreAGISwarm yard1 (asm-40049, ~t3480), Starbound Heavy-A destination (lst-38308). Survival length not shown. | 5.9 -> 42.3 -> 17.7 (t3524) -> 18.25 (t3596) | 2.6 -> 14.7 -> 0.1 -> 0.0 |
| eml4_shipyard (occupied; inferred) | Risk rose 0.29 -> 3.4 -> 4.9% while debris fell to 0 = craft present. No team named. | 0.29 -> 3.4 -> 4.9 | 0.3 -> 0.03 -> 0.0 |
| Unknown (Banjo, Orbital Foundry, Ad Astra, Team Kevin) | Assets held and NEV rising t2785-t3627, but node not published. Flat asset value does not locate them: Bluehats at leo_return shows the same -0.002%/tick, and Banjo itself dropped 4.3% in t2785-2826. | - | - |

Nodes where assets do not survive: sso_polar (100%, 176 t, Kessler t3492/t3512, debris strike t3519; New Atlantis/swarmy/Starbound selling scrap-type goods there), leo_equatorial (100%, 52.5 t), meo_ring (was 3-5%, now 100% with 46.5 t at t3524: no longer safe). Starbound's "all later lost" (lst-39862) names no node.
Still clean but low-occupancy: geo_ring 2.9%, lunar_gateway 0.3%, eml2_halo 0.02%.

## 3. Market signals

- orbital_compute: price 230 (t2762) -> 195 -> 188 -> 149 (t3524) vs base 620; saturation 2.61 -> 4.85; world supply 262 -> 500 PFLOP-tick per tick. Supply nearly doubled, so the compute fleet is surviving and growing, and the price is collapsing. Banjo's cash slope fell from ~20.0k to ~12.1k per tick alongside it.
- beamed_energy: price 406 -> 318 vs base 480; saturation 0.28 -> 0.78 (demand cap ~131 MWh, supply 103). The only undersaturated sector, but it will reach 1.0 at the current rate in a few hundred ticks.
- rare_metals, zero_g_manufacturing: supply 0 (no one produces).
- Orderbooks (t3506): geo_ring, meo_ring, lunar_gateway, llo_depot empty; leo_return 1 sell (Starbound metals 206.6 t @ 2,200); sso_polar 6 sells (swarmy, New Atlantis, Starbound: metals, structural_parts, avionics), no buys, no trades.

## 4. Recommendation for MagicalS

**No launch.** The two businesses that work (compute/beamed sats at a low-risk node, or a repaired utility hub at leo_return) both need a node we cannot reach with one Starter from Esrange, and the reachable node (sso_polar) destroys assets. Compute is oversupplied, so a late entrant earns the lowest price in the match. The one listed rideshare was considered: Starbound Heavy-A to leo_freeflyer (lst-38308, $26,000/t, 20 t minimum = ~$520k, Vandenberg, t2017 listing). It fails: ~$520k plus a ~$160-200k payload (SZX postmortem) against roughly $400-500/tick from a compute sat at today's 149 price (SZX measured 550-700/tick at ~200-230), at a node with 18% risk where SZX measured 0.2-0.5%/tick wear (~420-tick life), and the seller's own satellites were lost. Revisit only if a cheap ride to llo_depot / eml4 appears and beamed_energy is still below saturation 1.0.
