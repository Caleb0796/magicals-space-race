# Zero-G goods return plan (return side) - MagicalS co-38557

Written 2026-12-12 around 13:05 PST, tick ~2,890 (logs/status.json showed tick 2,887 at 21:02Z; the match moves about 24 ticks per minute).
Everything here is a draft. Nothing was POSTed, and no stand, telemetry or action call was made.
Files:
- `research/zerog/return_actions.json`: ordered batches. It is named `return_*` because of the write rule; it plays the role of "actions_return.json".
- `research/zerog/reentry_v1.py`: the reentry flight program.
- Local reentry simulator (not a deliverable): `/private/tmp/claude-501/s/402574532004/scratchpad/reentry_sim.py`.

Sources: ops/live/SKILL_live.md (sections 3, 4.1, 4.3, 6.2), spacerace-docs/ACTIONS_REF.md, schema.json, PHYSICS_SPEC.md 4.3, ops/live/catalog.json (`modules`, `recipes`, `economy`, `nodes`, `earth_spaceports`), tools/lab_check.py, and twin/physics.py.

## 1. Return vehicle

**Recommended: a dedicated capsule, `zg-capsule-v1`, defined with `design_parametric_vehicle`.**
- Schema notes say this action covers "reentry capsule". `HeatshieldSpec` is the only place D_shield, ablator, L/D and chutes are defined.
- It is built packed at earth_esrange and rides in a Starter flight's `kits`.

| Item | Value | Source |
|---|---|---|
| frame | `frame_orbital`: 3.0 t, cargo 18 t, propellant 18 t, $34,000 import | catalog modules |
| deorbit stage | hydrolox, 3.0 t tank (only 1.2 t loaded; the larger tank costs +0.13 t dry and gives dv headroom if the server's deorbit costs more), 1 x 25 kN, eps 40. Dry mass from the floor formula = 0.225 + 0.08 + 0.128 + 0.45 = **0.88 t**. Isp ~449 s | SKILL 4.2 |
| heatshield | D 3.5 m (R_n 1.575, A_s 9.62 m^2), ablator **0.35 t**, L/D 0.30, has_chutes true | local sim: worst ablator use 0.108 t, so margin is about 3.2x |
| dry mass | **about 4.2 t (estimate)**; 5.4 t if the server also needs the 1.2 t `heatshield` module | the design receipt gives the real figure |
| cost | **about $45-65k (estimate)** = frame $34k + stage + shield, x0.92 Esrange multiplier | the design receipt gives the real figure |
| landed mass limit | dry + cargo + leftover propellant <= 14.0 t. That allows cargo of about **8.8 t** (7.6 t if the module is added) | SKILL 4.1 item 4 |
| deorbit dv | about 105 m/s from leo_return, 165 m/s from sso_polar (Hohmann to a 50 km perigee). Capsule capability with 1.2 t loaded: 600 m/s with 4 t cargo, 388 m/s with 8.8 t; with the full 3.0 t and 4 t cargo, about 1,370 m/s | Tsiolkovsky |

Rejected options:
- **Spent Starter upper stage as the return vehicle.** Upper-stage dry floor = 8.25 + 1.01 + 0.28 + 0.45 = 9.99 t. Add the 4.21 t of unexplained blueprint mass (tools/lab_check.py) and it is 14.2 t, already over the 14.0 t chute limit with no cargo. There is also no known heatshield. Unshielded heat flux is 1-2 MW/m^2, far above the 220 kW/m^2 burn-through limit.
- **Building the capsule in orbit** (`build_assembly use_local_fabrication:true` at our own shipyard; `commission_shipyard_build` is only for rivals' public shipyards). The parts list weighs about as much as the modules: frame_orbital needs 2.5 t structural_parts and 0.75 t avionics, about $29k on Earth. It saves no lift mass and needs shipyard time. Use it only to rebuild a capsule in orbit later.

**Which flight carries it.** The fab kit is 9.05 t (catalog: 3.0 + 4.2 + 0.85 + 1.0) out of the Starter's 13.5 t cargo limit.
- If the capsule rides flight 1, only about 0.35 t of feedstock fits. That gives about 0.13 t of biopharma.
- Recommendation: put the capsule on the first resupply flight. On that flight it costs 4.2 t of feedstock, worth about 1.5 t of biopharma (about $357k at the base price), but the fab is not starved on flight 1. A second launcher is not priced here.
- If only one flight will ever happen, the capsule must ride flight 1, or nothing comes home.
- Bonus: after landing, `repack_assembly` turns the capsule back into a kit that can fly again. The local sim shows 0.24 t of ablator left.

## 2. Moving goods: fab, then capsule, then cash

- **Loading.** Fab output goes into our node inventory at the fab node (hub storage 65 t, economy `hub_base_storage_t`). The capsule takes it with `launch_transit.cargo` {commodity: t}.
  - `transfer_cargo` is not used: it requires `to_company_id` and is only for transfers between companies.
  - No docking is needed. Docking would force an `orbital_docking` program and a Clohessy-Wiltshire flight.
- **Return action.** `launch_transit` with `assembly_id` = capsule label, `destination_node` = an earth_* spaceport, `cargo`, `tof_hours` 1.0 and `entry_fpa_deg` -2.0.
  - `tof_hours` is required for orbital transfers and the minimum is 1.0 h. Half an orbit (0.77 h) plus the descent is about 1 h.
  - `launch_azimuth_deg` applies only to surface launches.
  - The `atmospheric_reentry` program must already be bound (`bind_flight_software`), because the server never flies a default.
  - Fallback: `target_body` earth with lat/lon. This lands at a `site:` node, which is probably not a spot market.
- **Choosing the landing spaceport.**
  - Esrange is at 67.9 N. sso_polar (97.6 deg inclination) passes over that latitude.
  - leo_return (51.64 deg) never reaches it, so from leo_return land at **earth_baikonur** (45.97 N).
  - If Baikonur will not buy, `earth_surface_transfer` the goods to Esrange (provenance is kept; about 3,500 km x $0.08/t-km is roughly $1.2k for 4 t).
- **After landing.** The cargo sits in our inventory at that spaceport. Sell with `spot_trade` {node_id: landing spaceport, commodity, delta_tonnes: -X}.
  - The price follows the zero_g_manufacturing curve P = P_base/(1+0.65 Q/Q_cap).
  - Q_cap was about 108 t at tick 2826 (macro).
  - Selling 8.8 t of biopharma averages about 0.974 x $241,800, roughly $2.07M.

## 3. reentry_v1.py

- **Lint:** `.venv/bin/python tools/lint_vm.py research/zerog/reentry_v1.py --phase atmospheric_reentry` gives ok, 0 errors, 0 warnings. Without `--phase` the linter assumes ascent and rejects the reentry keys.
- **Size and budget:** 5,214 B, about 506 ops per step (limit 4,000).
- **Control law:**
  - aoa is fixed at +30 for maximum drag and full lift magnitude.
  - bank = acos(f), where f is the largest of three demands: sink-rate hold (vr_ref -40 m/s), a g guard (7 to 10 g) and a heat guard (0.9 to 1.4 MW/m^2).
  - Skip guard: above 75 km while climbing, f <= -0.5.
  - Below 12 km or 600 m/s, lift is set fully up.
  - A one-time lift-sign self-check flips the bank mapping if lift is measured going the wrong way.
  - Throttle is 0, except a guarded terminal retro burn that fires only if chutes report not deployed and thrust-to-weight is above 1.3.
- **Local sim results** (my 2D RK4 built from the spec; 2.5 and 3.5 m shields, 5-14 t, fpa -1 to -5 deg):
  - Peak load 2.4-7.0 g.
  - Peak heat flux 0.42-2.9 MW/m^2.
  - Ablator used 29-107 kg.
  - About 80-200 m/s at 5 km before the chutes open.
  - If the lift convention is inverted, the self-check keeps the peak at or below 10.2 g; without it the peak was 22-33 g.
  - With L/D 0, an entry at fpa -6 deg reaches 17 g. That is why the plan flies -2 deg.
- **Stand run (owner sends it, $2,000, after the design receipt):**
`{"blueprint_id":"zg-capsule-v1","phase":"atmospheric_reentry","spaceport_id":"earth_esrange","program_id":"reentry_v1","payload_mass_t":8.0,"entry_speed_ms":7950.0,"entry_fpa_deg":-2.0,"fuel_fraction":0.15}`
(fuel_fraction 0.15 of the 3.0 t tank = 0.45 t, about what is left after the deorbit burn. Keep design-receipt dry mass + payload_mass_t + 0.45 t at or below 13.5 t so the run cannot fail on the 14 t chute limit alone.)
(use `"script": <file text>` if the program has not been uploaded yet). Pass means: success, g <= 14.5, ablator_remaining_t > 0.2, touchdown <= 8 m/s.

## 4. Actions

Batches are in `return_actions.json`. Every on-wire action was checked against schema.json fields and required keys, with 0 problems.
- **R0a:** design and upload `reentry_v1`. Then **stop**: the owner reads the dry mass and cost in the design receipt and runs the stand.
- **R0b:** build packed `zg-capsule-1`.
- **R0c:** the launch planner adds `zg-capsule-1` to the carrying launch's `kits`.
- **R1:** `deploy_kit`.
- **R2:** `bind_flight_software` plus `refuel_assembly` from the carrying stage's leftover hydrolox (1.028 t lox, 0.171 t lh2, under the per-compartment caps).
- **R3:** `launch_transit` to earth_esrange (from sso_polar) or earth_baikonur (from leo_return).
- **R4:** `spot_trade` with negative tonnes.

Receipt placeholders:
- `<CAPSULE_ASSEMBLY_ID>`: from the R1 deploy receipt. It is used in refuel and launch_transit, because the schema documents labels only for bind and kit_id.
- `<CARRIER_ASSEMBLY_ID>`: asm_starter_lifter_1 if the capsule rides flight 1. Cargo and sell tonnage default to 3.0 t; set them to the actual inventory.

## 5. Timeline

T = the first tick the goods are in node inventory, with the capsule already deployed, bound and fuelled.

| Step | Tick |
|---|---|
| R3 queued | T |
| Runs | T+1, or the next high-gain pass. The Esrange dish covers about 65% of longitudes, so expect a wait of 0-2 ticks. |
| Lands | T+1 to T+3 (tof 1 h, under one 8.64 h tick) |
| R4 sells | T+2 to T+5. That is **about 3-5 ticks (8-13 s real time)** from fab output to cash. |

Earliest first sale, if the capsule rides with the fab:

| Step | Tick |
|---|---|
| Launch | L |
| Deploy | L+1 to L+2 |
| Bind, refuel, autonomy | L+3 |
| First output | about L+4 to L+5 |
| **Sale** | **about L+8** |

- L can be no earlier than the next "clear" weather at Esrange. status.json showed `scrub` at tick 2887.
- If the owner launches at about 13:30 PST (tick about 3,560), the first sale is about **tick 3,570**.
- With the recommended second-flight manifest: first sale is about launch-2 + 5 ticks.

## 6. Risks and owner probes

1. **The server's orbit-to-surface transfer model is unverified.** How the Lambert dv to a spaceport works and whether tof 1.0 is accepted are both unknown. If the required dv exceeds the capsule's 389-608 m/s, the launch is rejected. To probe: send the first R3 with small cargo, and keep the fab at sso_polar if the goods must land at Esrange.
2. **Mass.** The capsule's 4.2-5.4 t (estimate) competes with feedstock under the 13.5 t lift limit and with cargo under the 14.0 t landing limit. To probe: the R0 design receipt, before any build.
3. **Microgravity disturbance.** The zero-g recipes are `vibration_sensitive` and spoil on `microgravity_disturbed_tick`. The docs do not say what triggers it, and the capsule's deploy, refuel and departure all happen at the fab node. Mitigation: deploy, bind and refuel the capsule before the fab starts, and return in batches while the fab is idle.
3b. **Reentry physics conventions** (lift sign, drag reference area, chute deployment) were checked only in my local sim. To probe: one stand run.
4. **Leftover hydrolox in the carrying stage boils off** (0.22% per tick, economy) and may be vented by the fab team. Refuel close to the return.
5. **sso_polar shows collision_risk_pct 100 and 67.5 t of debris** (catalog nodes). This is the fab planner's call.
6. **Selling at a spaceport other than home is untested.** Fallback: `earth_surface_transfer`.
