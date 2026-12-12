# Asset jumps: where the off-Earth asset value comes from (read-only, t4259, 2026-12-12)

Sources: free leaderboard snapshots t2785, t2826, t2926 (research/leaderboard_*.json), t3506, t3592, t3627 (research/alt/), t4259 (ops/live/leaderboard.json, refreshed after the brief's t4235 copy). t4093/t4130 figures are from research/alt/leaders_v2.md. Catalog: ops/live/catalog.json. No POSTs and no actions.
Cash is redacted on the free board, so "residual" below means NEV minus off-Earth assets. The residual is cash + escrow + fleet + stockpiles − debt.

## 1. Each riser's NEV split into its fields (free board)
| Team | Off-Earth assets t3627 → t4259 | NEV t3627 → t4259 | Residual (NEV − assets) | Other fields that moved |
|---|---|---|---|---|
| New Atlantis co-37003 | 6.02M → 17.29M (+11.27M) | 6.08M → 18.91M (+12.83M) | +0.06M → **−1.48M at t4130** (debt drawn) → +1.62M | none; shipyard deployed since t2785 or earlier |
| Team Kevin #1 co-36916 | 2.67M → 10.33M (+7.66M) | 2.57M → 11.66M (+9.09M) | −0.10M → +1.33M | contracts 0 → 4; reliability 0.85 → 0.99 |
| UAV co-38275 | 2.66M → 6.79M (+4.13M) | 3.75M → 7.13M (+3.38M) | 1.09M → 0.33M | boosters recovered 25 → 39 |
| Banjo co-36927 | 7.25M → 21.27M (+14.02M) | 47.95M → 53.70M (+5.75M) | 40.70M → 32.43M | contracts 3 → 4 |
| Orbital Foundry co-36918 | 6.93M → 6.84M (flat) | 10.43M → 22.04M (+11.61M) | 3.50M → 15.20M | none |

The asset value is not flat between snapshots. New Atlantis went 8.67M (t3506) → 7.55M → 6.02M (t3627), and UAV went 3.57M → 2.50M. Assets therefore decay with health and drop out while in transit.

## 2. Mechanism (confidence: high for New Atlantis and Team Kevin)
**This is spent cash, not appraisal inflation.** Each team earns or receives cash, then turns it into hardware. That hardware is appraised at 1.10x its placement value.
- **New Atlantis:** NEV rose about 20.3k per tick over t3627-4259 (632 ticks). Orbital Foundry, whose assets stayed flat so its gain is all operating cash, rose 18.4k per tick over the same window. New Atlantis earned the same kind of compute or power revenue and turned almost all of it into stations; it advertises "80+ LEO stations" at leo_return (lst-41533). Its residual went below zero at t4130, which means it drew credit to build ahead of revenue. Over t4130-4259 assets rose only +0.9M while the residual rose +3.1M, about 24k per tick of revenue.
- **Team Kevin:** about $12M came in through 4 P2P contracts from newly registered teams that ended with $0 (leaders_v2 section 1B). It spent about $7M of that on hardware.
- **Banjo:** large own cash; about 8.3M of residual became +14.0M of assets, with unknown revenue in the same window.
- **Appraisal gains that do exist (medium-low confidence):**
  - (a) +10% on every dollar of capex (the 1.10x multiplier).
  - (b) Placement value follows the catalog import price, not what was paid. SZX gained +217.9k after one Starter flight, about 1.10 x 199,089. So hardware bought cheaply still books at the full price:
    - Booster reuse cuts 62% off Stage 1. UAV recovered 14 boosters for +4.13M of assets, about 295k per flight.
    - Local fabrication at $0 cash uses a BOM worth 0.4-0.9x the import price. A solar_array books 15.0k but its BOM costs 6.1k at Earth spot, a 2.5x ratio. Radiator, battery and tank sit at about 1.5x. Hardware heavy in compute, nuclear or ion parts sits below 1x.

## 3. What this is worth to us (one fueled Starter at Esrange, $3.9M, 5,821 ticks left)
The cheapest way to use it is the shipyard bootstrap:
1. Build a packed kit of frame_orbital + shipyard_core + solar_array + radiator. List price is about $110k times Esrange's manufacturing multiplier.
2. Launch it in the Starter (one flight, 8+ ticks), then deploy_kit and bind_site_autonomy.
3. Then launch structural_parts + avionics as BOM and run local fabrication (build_assembly with use_local_fabrication: true) of blueprints heavy in solar_array.

The pure appraisal gain is +10% of the hardware placed, plus 0.15-0.6x of import value on solar-heavy builds. Launch cost and health decay come out of that, and sunk_fuel_launch.md shows a single stage loses value if it is left until t10080. **Estimated net: −$0.15M to +$0.3M by t10080. The appraisal route is not worth chasing.**
The real lever is the one New Atlantis and Orbital Foundry use: hardware that earns revenue. Orbital Foundry makes about 2.4-2.9k per tick per $1M of assets. Macro prices are falling, though: compute is 7.9x saturated.
