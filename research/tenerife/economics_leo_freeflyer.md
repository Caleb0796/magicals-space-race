# leo_freeflyer from a rented Tenerife pad: per-flight NEV economics (read-only, tick ~3,425, 2026-12-12 ~13:25 PST)

**Verdict: (D) hold for the next 60 minutes.** Every launch option has negative expected NEV by tick 10,080 at the probabilities below. The freeflyer risk has turned up again: 8.85% at t3282, then **13.5% at t3425**, while debris fell to 0.12 t. Rising risk with almost no debris means more traffic, as at leo_return (37–51% with almost no debris).

## Sources (tick of each)
- **Catalog:** `ops/live/catalog.json` at t3282, plus one `free_read catalog` at **t3425**. Gives nodes, modules, Tenerife spaceport (mfg 1.02, prop 0.98, clear 0.90, az 20–195) and economy.
- **Macro:** `ops/live/macro.json` at **t3304**. Beamed $357/MWh, saturation 0.53, supply 69.1. Compute $179, saturation 3.80, rising from 2.61 at t2762. Zero-g $175k index, supply 0.
- **Plans:** `research/zerog/{factory_plan,return_plan}.md` and `research/launch_go_nogo.md`.
- **SZX notes** (`Systems-of-Intelligence/ops`): KNOWN_ISSUES #3–#8 and #14 for wear and faults; orbit_strategy.md for the measured compute pass factor 0.63 and the 20-tick ≤10% gate; asset.md and beam/design.md for the B2 design and the beamed formula.
- **Rules:** SKILL_live 4.3 items 3–4 (NEV 1.10× active, 0.05× wreck); ACTIONS_REF `earth_surface_transfer` and `repair_assembly`.

## leo_freeflyer risk trend
| tick | 144 | ~1080 | 2628 | 2755 | 2904 | 3282 | **3425** |
|---|---|---|---|---|---|---|---|
| risk % | 5.93 | 35.7 | 42.26 | 21.96 | 14.0 | 8.85 | **13.51** |
| debris t | 2.61 | – | 14.66 | 6.83 | 2.8 | 0.29 | **0.12** |

The SZX launch gate is 20 consecutive ticks at or below 10% (orbit_strategy.md:281). The orbit does not pass it now.

## Launcher cost per flight (L)
- **New Starter at Tenerife:** about **$313k cash**.
  - Starter ≈ $203k: the brief's $183k at mfg 0.92, scaled to 1.02.
  - Fuel ≈ $107k: the brief's $91k at prop 0.83, scaled to 0.98.
  - Pad rent $3k.
- **Reuse the Esrange Starter:**
  - It forfeits $159k of fleet value (leaderboard t2759).
  - Moving it is 5,051 km at $0.08/t-km. If only dry mass is billed (vent, move, refuel at $107k), the total is about **$280k**. If the fuel mass is billed (about 210k+ to move), the total is about **$370k+**.
  - Which mass is billed is unknown (owner probe). Either way the saving is small or negative, and the move takes 2–10 ticks.
- **Kits built at Esrange** (0.92) and freighted cost about $5k to move.

## Lifetime (the deciding factor)
- **Measured wear** (SZX #14): 0.2–0.5% health per tick at ~18% risk, about 420 ticks of life. At 100% risk, about 1% per tick.
- **At freeflyer** (now 8.9–13.5%) wear is unmeasured. Bracket: 0.15–0.5% per tick, about 190–630 ticks, **central ~400 ticks**.
- **Injected faults** at arrival + 4–9 ticks: assume the v2 FDIR programs handle them, P = 0.9.
- **`repair_assembly` / `auto_repair` with co-located structural_parts is unverified.** If the parts used scale with module BOM parts (about 9 t for B2), then 1.9 t of parts carried, plus scrapping the spent stage, buys roughly 1× more life. Probabilities used:
  - P = 0.30 that life about doubles to ~800 ticks.
  - P = 0.05 that the asset is sustained to the end (~6,000 ticks).
- **Expected life is about 800 ticks.**
- The remaining ~6,650 ticks do not matter without repair.

## Options, per Starter flight (expected NEV change by t10080)
| | Cash out | Revenue model | P(launch + deploy OK) | **EV** | Best | Worst |
|---|---|---|---|---|---|---|
| **A** zero-g biopharma fab + capsule (needs 2 flights) | ~$957k for 2 flights: 2L + fab $101k + capsule ~$55k + inputs $56k + $113k + stands | 4.65 t × $241.8k × 0.987 ≈ $1.11M, plus the capsule back (~$50k) | Full chain P ≈ 0.20 = 0.72 (two launches) × 0.7 (rate, microgravity, node inventory unverified) × 0.4 (orbit-to-surface transfer, reentry stand and Tenerife sale all untested) | **≈ −$700k, or −$350k per flight.** Flight 1 alone is ≈ −$480k | about +$200k per proven cycle, about +$330k per extra cycle | −$957k |
| **B** B2 beam station: frame + 2 × solar_power_transmitter (420 kWe) + radiator, 11.6 t, + 1.9 t parts | ≈ $493k: kit ~$170k + parts $7k + stands $3k + L | Base 2.44 MWh/tick × $357 = $870/tick (P 0.40). With the 0.63 pass factor, $550 (P 0.35). Unit floor $135 (P 0.25). **E ≈ $575/tick** | 0.85 | **≈ −$90k**: 0.85 × (800 × 575 + $17k terminal) − 493k. Without repair, ≈ −$290k | **+$4.9M** (sustained to the end, ≈1.7%). Realistic good case: +$210k (base price, life doubled) | −$493k (RUD), −$430k (floor revenue) |
| **C** compute: frame + 1 cluster + 3 ROSA + battery + radiator, 10.95 t | ≈ $490k | 4.5 × $179 × 0.63 (SZX measured) × 0.9 power ≈ $457/tick, falling because saturation is rising | 0.85 | **≈ −$165k** | about +$2.3M only if sustained to the end | −$490k |
| **D** hold | 0 | Starter keeps $159k of fleet value | – | **0** | 0 | 0 |

**Break-even:** B needs about 570 ticks of life at $870/tick, or about 860 ticks at the expected $575, against a central life of about 400 ticks. A needs P(chain) of about 0.85.

**Market check:** zero-g supply is still 0 across 69 teams at t3304. Nobody has completed a return yet.

## Plan for the next 60 minutes (gated)
1. **Free steps, no spend:**
   - Run `./run.sh python3 ops/free_read.py catalog` every ~5 minutes and log freeflyer risk and debris.
   - From the free leaderboard, check whether any team's `physical_off_earth_assets_value` holds flat for more than 400 ticks. That would be evidence that repair sustains assets.
2. **Pre-draft B2, but send nothing:** register_blueprint, a Tenerife ascent flight stand at azimuth ~90° and 13.5 t ($2k), and a `kessler_debris` autonomy stand with `auto_repair` ($750).
3. **Owner decision at about 14:20 PST.** Approve one B2 flight (about $493k) only if both of these hold:
   - Freeflyer risk is at or below 10% for 20 consecutive refreshes and not rising.
   - There is evidence that repair keeps up.

   Otherwise hold to the end. Keep the Starter on the Esrange pad either way.
