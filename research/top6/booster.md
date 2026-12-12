# Booster recovery: is a recovered booster worth flying for? (read-only, 2026-12-12)

Sources: free leaderboard snapshots t2785 / t2826 / t2926 (research/), t3506 / t3592 / t3627 (research/alt/), t4259 (ops/live/leaderboard.json); ops/live/SKILL_live.md 3.1 and 4.1; spacerace-docs/PHYSICS_SPEC.md:205; ops/live/catalog.json; ../Systems-of-Intelligence/ops/asset.md 2.4; launch-lab (read-only). No POSTs, no stands run.

## 1. Booster value: the lead does not hold
- The +$4.13M for UAV (t3627 to t4259) is `physical_off_earth_assets_value`.
  - A landed core sits on Earth. NEV books it under "Recovered Boosters" (PHYSICS_SPEC:205), which on the board is `earth_pads_and_boosters_value`.
  - That field is 0 (redacted) for every rival in all 7 snapshots. Searching every snapshot, our ops/live copies and SZX's repo finds no nonzero copy of it.
- The count does not move off-Earth assets:
  - thecompany (9 boosters): 54,670, flat from t2785 to t4259.
  - Hyperion (10): 38,632, flat.
  - Ethical (7): 26,927, flat.
  - UAV: NEV rose +3.38M while its assets rose +4.13M, so about 0.75M of cash went into hardware.
  - UAV's ~295k per flight is the upper stage and payload placed in orbit (about 1.10 x 199,089 = 219k per Starter, SZX +217.9k datapoint). It is not booster appraisal.
- Fresh board, t4587 (ops/free_read.py):
  - UAV: 45 boosters (+6 since t4259); assets +0.32M; NEV +1.08M.
  - catman: 8 boosters; assets 1.21M → 0.19M, which is decay.
  - `earth_pads_and_boosters_value` is still 0 for every rival.
  - Our row: fleet 159,271; NEV 4,065,869.
- **The value per recovered booster cannot be checked from the board.** Only indirect estimates exist:
  - (a) 0.8 `salvage_value_factor` x Stage-1 share of the 199,089 import price. The share is unpublished; at an assumed 60% (site-review calc) this gives about **$96k**.
  - (b) thecompany around t201: NEV +175k over baseline with 1 booster, versus Bluehats +5k with none. That is about **$170k**, from one team with unknown cash (SZX asset.md 2.4).
  - Working range: **$96k-170k**.
- Reuse: a stored `RecoveredBoosterCore` cuts 62% off Stage 1's share of the next cash build (SKILL_live 3.1). It presumably consumes the core.

## 2. Expected NEV of flying our sunk-fuel Starter (sso_polar, az -15, empty, ASDS recovery)
ΔNEV ≈ −159,271 (pad value lost; fuel already counts $0) + P_orbit x (S2 residual + P_land x V_b) − stands.
- Inputs:
  - P_orbit 0.9.
  - S2 residual at t10080: about 20k (wreck floor; sso_polar risk 100%).
  - P_land 0.65. The lab gives 49/49, but the program has not run on the server and the ascent variant is untested.
  - Stands: 3 x $2k.
- Results:

| V_b | EV |
|---|---|
| 96k | **−91k** |
| 170k | **−48k** |
| best case: P_orbit 1, P_land 1, 1 stand, V_b 170k | +29k |

- **Break-even V_b = 164k / P_land** with P_orbit 0.9, which is 252k at P_land 0.65. Even with certain landing the booster must be worth about 0.8x the whole rocket's pad value.
- **Recommendation: do not fly for the booster.** Keep option (d), the pad, unless one $2k standalone stand plus an unredacted own-row reading prove V_b ≥ about 250k.

## 3. Repeating with new Starters is a loss, not an NEV pump
- Cash per cycle at Esrange:
  - build 199,089 x 0.92 = 183k;
  - fuel about 91k;
  - total about 274k. With a reused core it is about 206k (−62% on an assumed 60% Stage-1 share), and the core is used up.
- On the pad the new rocket books 159k, so −115k at once. One flight returns 0.9 x (20k + 0.65 V_b) = 74k-118k.
- Per cycle:

| Case | Net per cycle |
|---|---|
| Without core reuse | about −156k to −200k |
| With core reuse, V_b also consumed | about −250k |

- Break-even needs V_b above about 440k.
- UAV's asset climb is cash turned into decaying orbital hardware at 1.10x, not free value.

## 4. Program status
- `flight_sw/esrange_booster_rtls_v1.py` passes lint. It flies an **ASDS** profile despite the "rtls" name (no boostback):
  - entry burn: 3 engines, retrograde, below 50 km, down to 500 m/s;
  - dynamic-pressure guard: re-fires the entry burn above 58 kPa;
  - landing burn: 1 engine on a velocity profile, with P+I control and a cut-off below the 0.32 floor, to avoid hovering in place.
- Lab results (`tools/lab_check_booster.py`, Esrange lat 67.893 / elev 330 / az −15). All four readings means A_ref design or fuel, times thrust telemetry vacuum or derated.

| Run | Result |
|---|---|
| Standalone stand, fuel_fraction 0.09, nominal | lands in all 4 readings (Q 43.9 / 70.2 kPa) |
| Standalone stand, fuel_fraction 0.11, 25 runs | design 25/25; fuel 12/25 (Q RUD) |
| Live-style end-to-end, Stage-1 reserve 50 t, payload 0, 49 runs | orbit 49/49; landed **49/49 in all 4 readings**; Q ≤ 52.3 kPa; touchdown ≤ 1.85 m/s; 502-524 km downrange; S2 plane margin ≥ 2,960 m/s |
| **With the current `esrange_ascent_v1.py` (separates at ≤ 3 t)** | **0/25 landings** (Q RUD). A recovery flight needs the 50 t reserve variant (one line changed, shown in the stand JSON). |

- Stand bodies: `flight_sw/esrange_booster_stand_requests.json`. Three runs, $6k in all, not sent.
