# MagicalS zero-g fab plan (read-only analysis, tick 2,904, 2026-12-12 ~13:15 PST)

**Verdict: CONDITIONAL NO-GO.** Send the first flight only if all three gates below pass. If they do not, keep the rocket on the pad, as `research/launch_go_nogo.md` concludes.

1. **Return path.** The return agent's `research/zerog/return_*` plan shows a qualified way to bring the product back to Earth. The return vehicle must fit inside the same 13.5 t, or be a second vehicle.
2. **Ascent program.** `ascent-v1` (gnc-38836) passes a flight stand at 13.5 t from earth_esrange, azimuth -14.9, to sso_polar.
3. **Collision risk.** sso_polar is still at 100% risk when you launch, so accept that the fab may be hit within its first ~10 ticks.

The goods are worth Earth prices only after they physically come back to Earth. At the sso_polar hub, biopharma is worth $12,542/t, about 5% of the Earth price.

Sources:
- `ops/live/catalog.json`, refreshed by `free_read catalog` at **tick 2,904**: recipes, modules, prices and node risk.
- `ops/live/macro.json` at tick 2,904.
- SKILL_live.md sections 2, 4.3 and 6.
- `spacerace-docs/schema.json`.
- SZX data: `Systems-of-Intelligence/ops/{asset.md, KNOWN_ISSUES.md, beam/design.md, stands/}`.

## 1. Production rate

The engine formula is **not published.** I searched PHYSICS_SPEC, ACTIONS_REF, FLIGHT_VM_SPEC, PROTOCOL_ICD, openapi.json, schema.json and both teams' notes, and found nothing. The catalog gives these levers:

| Lever | Value (catalog, tick 2,904) |
| --- | --- |
| `shipyard_core.fab_rate` | 1.0 (`process_rate` 0) |
| `processes.physics.recipe_warmup_start` / `recipe_warmup_step` / `recipe_mastery_cap` | 0.38 / 0.155 / 1.12 |
| Biopharma `energy_multiplier` / `heat_multiplier` | 1.40 / 1.15 |
| Overdrive (duty > 1) | heat exponent 2.0, wear exponent 2.6 |

**Working assumption (unconfirmed):** rate = fab_rate (1 recipe batch per tick) × duty × warm-up efficiency × power ratio × thermal ratio. Warm-up efficiency is 0.38 + 0.155 × streak, capped at 1.12. With duty 1.0, biopharma output per tick is:

| Streak tick | 1 | 2 | 3 | 4 | 5 | 6+ |
| --- | --- | --- | --- | --- | --- | --- |
| Efficiency | 0.38 | 0.535 | 0.69 | 0.845 | 1.00 | 1.12 |
| Biopharma t/tick | 0.17 | 0.24 | 0.31 | 0.38 | 0.45 | **0.50** |
| Batches done, cumulative | 0.38 | 0.92 | 1.60 | 2.45 | 3.45 | 4.57 |

- ZBLAN and semiconductors at the same 1 batch/tick would make 0.60 and 0.55 t/tick, ×1.12 at mastery.
- **The rate does not set the outcome. The cargo mass does.** The first flight carries 3.44 batches, which run out in about **5 ticks** (~13 s wall-clock).
- If the true rate were 10× lower, the inputs would last about 35 ticks. That turns this into a survival problem (section 3).

**Power.** The fab has plenty:
- Supply: the 120 kW ROSA × flux 0.996 × SSO sunlit fraction 0.88–0.98 gives **105–117 kW**.
- Draw at duty 1: frame 4 + shipyard_core 24 × 1.4 + radiator 1.5 ≈ **39 kW**.
- Battery: frame 50 + core 40 = 90 kWh.

**Thermal.** The fab runs cool but not cold:
- Heat at duty 1: frame 3 + core 22 × 1.15 + solar 4 ≈ **32 kW**.
- Rejection capacity is 196 kW. With the louver law and T_sink 245–265 K, the bus settles around **~280 K** at duty 1 and around **~272 K** when idle. Umbra (195 K sink) is short in a dawn-dusk SSO.
- The heater branch in `fab_site.py` is insurance.
- Do not add a battery_bank: it costs 2.0 t of payload.

## 2. What breaks "undisturbed microgravity"

The rule names `microgravity_disturbed_tick` but does not define it. Treat each of these as disturbing until a receipt or `last_output_note` shows otherwise:
- (a) An `evade_conjunction` burn.
- (b) `dock_assemblies` or `undock_assembly`, or a vehicle arriving or departing at the fab.
- (c) A debris strike.
- (d) Overdrive (duty > 1), through vibration and heat.

A disturbance probably also resets `recipe_streak`, which restarts warm-up at 0.38.

**What `fab_site.py` does about it:**
- While inputs remain, it evades only on `in_conjunction`, a strike (health drop > 0.04 in one tick, then a 2-tick hold), or health < 0.45.
- It ignores the background risk index, which is 100% at sso_polar, so the template's rule would evade every tick and produce nothing.
- When inputs run out it sets duty 0 and evades every tick.
- If output still rises over 2 evade ticks in a row, it records `mem.evade_ok` and evades freely from then on.
- Keep the rocket undocked from the fab.

## 3. Orbit and survival

| Node | Risk % (t2,904) | Debris t | Reachable from Esrange (lat 67.9, azimuth -15..95)? |
| --- | --- | --- | --- |
| **sso_polar** (620 km, 97.6°) | **100.0** | 67.5 (78.4 at t2,755) | **Yes**: azimuth -14.9, ~269 m/s plane change (caller's figure from `tools/astro.py`; not recomputed here) |
| leo_freeflyer ("Clean Microgravity Zone", 28.5°) | 14.0 | 2.8 | Not practical: about a 39° plane change |
| leo_return (51.6°) | 36.7 | 0.0 | About 2,168 m/s (launch_go_nogo.md) |
| meo_ring | 9.1 | 0.25 | Not with one Starter |

**Use sso_polar.** It is the only reachable shell.

Survival with FDIR, from SZX measurements:
- At about 18% risk, a station lost 0.2–0.5% health per tick.
- At 100% risk, while evading every tick, a station lost about 1% per tick and was a wreck after about 87 ticks.
- Without evasion, damage is unmeasured. Guess 1–3% per tick plus an occasional strike step.
- A 5–10 tick production sprint should therefore lose about 5–30% health. **Estimated P(fab survives the sprint) ≈ 0.8.** This is judgement, not measured.
- Each of the 3 SZX arrivals saw a coolant-loop leak, tank overpressure or SEU within 4–9 ticks. The program handles all three: loop_b/loop_a isolation, EDAC scrub, and an avionics power cycle on SEL.
- **The Starter upper stage reaches 430 K within 8 ticks** (SZX KNOWN_ISSUES #6). It needs its own site program bound before launch; A2 binds edge-38848. Its survival is the return agent's problem if it is the return vehicle.

## 4. Mass budget (binding constraint)

The SZX convention (asset.md, beam/design.md) is **13.5 t total payload, kit included.**

| Item | t |
| --- | --- |
| frame_orbital | 3.00 |
| shipyard_core | 4.20 |
| solar_array | 0.85 |
| radiator | 1.00 |
| **Kit total** | **9.05** (confirm `dry_mass_t` on the register receipt) |
| refined_rare | 0.86 |
| silicon | 0.69 |
| water_ice | 2.75 |
| **Cargo total** | **4.30** (3.44 biopharma batches; leaves a 0.15 t margin) |
| **Payload** | **13.35 ≤ 13.5** |

- If the kit comes back heavier, cut water_ice first, 0.8 t per batch.
- Inputs needed for N batches: N × 1.25 t for biopharma (1.15 t for ZBLAN, 1.25 t for semiconductors).
- One full 13.5 t cargo-only follow-up flight would carry 10.8 biopharma batches, making 4.86 t.

**Which recipe** (same mass):
- Gross Earth value per tonne of input: biopharma $87.0k, ZBLAN $91.3k, semiconductors $60.6k.
- Net of input cost: biopharma **$74.2k**, ZBLAN $65.6k, semiconductors $56.6k.
- Biopharma also packs the most value into each returned tonne ($241.8k/t), which matters when return mass is limited. **Choose biopharma.**
- `fab_site.py` falls back to ZBLAN, then semiconductors, if leftovers allow.

## 5. Money

All amounts are in $. Prices are from the tick-2,904 catalog at earth_esrange: refined_rare mid 58,500, silicon 1,656 (= 1,800 × 0.92), water_ice 105. Buys pay the ask (×1.07) and the AMM factor e^(0.0052 × t).

| Line | $ | Basis |
| --- | --- | --- |
| Kit (frame 34,000 + core 52,000 + solar 15,000 + radiator 9,000) × 0.92 | **-101,200** | catalog import_cost × Esrange mfg_mult |
| refined_rare 0.86 t | -54,073 | 58,500 × 1.07 × 1.0045 |
| silicon 0.69 t | -1,227 | |
| water_ice 2.75 t | -313 | |
| **Cash out before launch** | **-156,813** | fuel already paid (90,814, sunk) |
| Starter leaves the pad | -159,271 NEV | fleet value (leaderboard t2,759); recovered only if the return vehicle comes home |
| Fab active in orbit | about +111k NEV while healthy | 1.10 × placement value, decays with health; 0.05× as a wreck |
| **Biopharma 1.547 t sold at Esrange** | **+372,288** | P(Q) = 241,800 / (1 + 0.65 Q / Q_cap), integrated, Q_cap ≈ 107 t (macro t2,904, supply 0). The curve discount is 0.4% |
| Same 1.547 t left at the sso_polar hub | about +19,400 | 12,542/t |

**Outcomes by tick 10,080:**
- **Return works:** +372k gross. The cash net is **about +215k**, before return costs and before the Starter's 159k NEV is lost. That leaves about +56k NEV, or more if the return vehicle comes back with value.
- **Probability-weighted, single flight:** with P(launch) 0.85 × P(fab survives) 0.8 × P(return) 0.5, about **+116k** expected revenue against 157k of cash costs and 159k of lost fleet NEV. **Expected NEV change ≈ -150k to -200k.**
- **Follow-up flights (the real upside):**
  - Each flight carries 13.5 t of inputs only: about 174k of inputs, making 4.86 t worth about **1.158M** per cycle.
  - Each needs a new launcher (Starter cost basis about 199k × 0.92, plus about 91k of fuel), a return trip, and a fab that still works. At 100% risk the fab lasts about 87 ticks, roughly 1–3 cycles.
  - This is worth doing only after flight 1's return is proven.

## 6. Timeline (2.5 s/tick, actions in `actions_factory.json`)

| Step | Tick | Wall-clock | Stage |
| --- | --- | --- | --- |
| A1: register_blueprint, upload_site_autonomy | T0 | 0 s | read the `dry_mass_t` and edge id |
| A2: build packed kit, 3 buys, bind rocket | T0+1 | +2.5 s | check kit label, fills, bind |
| Return agent's flight stand at 13.5 t, plus return qualification | — | minutes | gates 1 and 2 |
| B: launch_transit to sso_polar, azimuth -14.9, kits + cargo | T0+2 or later | | only if weather is `clear` and `fab_site.py` has passed a kessler_debris autonomy stand ($750, owner approves) |
| C1: deploy_kit | arrival tick | | pre-stage it; send the same tick |
| C2: bind fab program + set_policy recipe | arrival + 0–1 | +2.5 s | |
| Production | arrival + 1 … +6 | ~15 s | biopharma reaches ~1.55 t |
| Hand-off to the return plan | about arrival + 7 | | return_* files |

The whole fab cycle fits inside the 60-minute window. The arrival actions must go out pre-staged, because each tick is only 2.5 s.

## 7. Open items to confirm from receipts

- Rate and microgravity (sections 1–2): read `last_output_note` and `inv_zero_g_biopharma` on the first 3 ticks.
- Whether cargo unloads into the sso_polar node inventory, which the fab reads as `inv_*`, or stays in the rocket.
- Whether `set_policy.recipe` takes the recipe id `zero_g_biopharma`. The program also sends `recipe` in every `step_site` return.
- Whether `site-basic-v1` (edge-38848) is safe for the Starter in orbit. If not, upload `site/launcher_safe_v2.py` and bind that instead.
