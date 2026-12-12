# Tenerife ascent program: tenerife_ascent_v1 (lab-checked, no stand flown yet)

Date 2026-12-12. Program `flight_sw/tenerife_ascent_v1.py`, sha256 `a4399c561629...726a`, 5,741 bytes.
- Lint (`tools/lint_vm.py`): OK, no warnings.
- Behaviour frames (`tools/frames.py`): 12/12 pass.

All numbers below come from the **local launch-lab simulator** (`tools/lab_check_tenerife.py`), not the server.

## Answer

- **Route:** earth_tenerife to leo_freeflyer at **az 86.5**. It flies the 13.5 t cargo cap with a large margin.
- **Fuel left:** at 13.5 t, the lowest S2 fuel left is **14.53 t**. That is the minimum over 125 runs: 5 shears
  (0, 15, 30, 45, 60 m/s) x (nominal + seeds 1..24).
- **dv margin:** that fuel gives **+1,918 m/s** after the plane change and **+1,711 m/s** after the plane change
  plus a Hohmann climb from the about 200 km insertion orbit to 560 km (about 207 m/s).
- **Lab pass rate: 2,200/2,200 runs.** Every run reached orbit with no return-dict violations, no early throttle 0,
  and margin_all > 0. Breakdown:
  - 500 main runs: 4 payloads (0, 8, 10.5, 13.5 t) x 5 shears x 25 runs.
  - 500 with alt_m read from sea level (`--alt-offset 2390`).
  - 500 with 5% corrupted frames.
  - 500 with server auto-SECO emulated. It never fired before the program's own SECO.
  - 200 at az 90 (shears 0 and 60).
- **Max payload is 13.5 t, set by the cargo cap.** The lab rocket ceiling is about 26 t: 75/75 runs pass at 26 t
  with margin_all at least +172 m/s. At 28 t, all runs reach orbit, but only 56/75 keep margin_all > 0.
  That ceiling uses only shears 0, 30 and 60 x 25 runs.

## Azimuth

`tools/astro.py --lat 28.3 --min-az 20 --max-az 195` picks **az 86.5**:
- inc_achieved 28.498 deg against 28.5;
- dv_plane 0.29 m/s;
- v_rot 408.75 m/s.

Az 90 would give inc 28.3 (about 27 m/s of plane change) and v_rot 409.51 m/s. The lab margin at 13.5 t is
then about 27 m/s lower (+1,684 m/s), so az 86.5 is kept. Az 86.5 is well inside the 20..195 corridor, so no
fallback azimuth is needed.

## Results (main matrix: az 86.5, target 560 km, max_q 52 kPa, hidden dry 4.21 t)

Minimum over 125 runs per payload: shears 0, 15, 30, 45, 60 x (nominal + seeds 1..24).

| payload t | pass | S2 fuel min t | nominal S2 fuel t | dv margin, plane (m/s) | dv margin, plane + climb to 560 km (m/s) | peak Q max kPa | peak g max |
|---|---|---|---|---|---|---|---|
| 0 | 125/125 | 26.06 | 26.32-26.37 | +4,740 | +4,536 | 22.8 | 5.13 |
| 8 | 125/125 | 19.28 | 19.54-19.59 | +2,843 | +2,636 | 22.4 | 4.89 |
| 10.5 | 125/125 | 17.12 | 17.39-17.44 | +2,395 | +2,188 | 22.2 | 4.82 |
| 13.5 | 125/125 | 14.53 | 14.82 | +1,918 | +1,711 | 22.0 | 4.74 |

Limits and other checks:
- **Q-alpha.** Peak Q-alpha in the main matrix is at most 3.8 kPa against a 15.6 kPa limit (0.30 x 52 kPa).
  The worst case is the sea-level alt_m reading at 60 m/s: Q 26.8 kPa and Q-alpha 7.3 kPa.
- **Insertion orbit.** Periapsis is 183-198 km and apoapsis 200-206 km. With corrupted frames, apoapsis goes up to
  239 km.
- **Sea-level alt_m case.** If the server reported alt_m from sea level, the program would skip the 88 deg hold and
  pitch over at liftoff. That case still passes 500/500 and leaves more fuel: 15.50 t minimum at 13.5 t.
- **VM ops.** Peak VM ops per step is 731, against a budget of 4,000.
- **Nominal at 13.5 t, shear 0:**
  - stage sep at T+178.0 s, 87.2 km;
  - SECO at T+574.0 s;
  - orbit 190.6 x 201.0 km;
  - 14.82 t S2 fuel left.

## Method

- **Guidance law.** The law is SZX `ascent_v1` (Hanle), unchanged. The code is byte-identical to
  `flight_sw/esrange_ascent_v1.py`; only the header comment differs. The law:
  - S1 pitch 88 deg, then down to 22 deg by 55 km;
  - stage sep at 3 t of S1 fuel;
  - S2 holds 200 km altitude;
  - SECO at periapsis >= 165 km, e < 0.20, apoapsis < 0.9 x 4 x max(target, 145 km);
  - bad frames hold the last command.

  The law was not tuned, because it passes with a large margin.
- **Lab tool.** `tools/lab_check_tenerife.py` is copied from `tools/lab_check_esrange.py` and uses the same
  simulator and calibration. It sets:
  - lat 28.3 and elevation 2,390 m, from `ops/live/catalog.json` earth_spaceports;
  - az 86.5 and target 560 km, inc 28.5.

  No live Tenerife shear pulse is available, so the default is the sweep 0,15,30,45,60 m/s. The pass rule is
  stricter than Esrange's: margin_all_ms > 0, which pays both the plane change and the climb to 560 km.
- **Calibration.** 4.21 t of blueprint dry mass rides to orbit on S2. This was calibrated against the SZX server
  nominal stand; see `research/flight/esrange_ascent.md`. The lab adds it to every run; stand bodies must not.
- **dv margin.** `dv_avail = Isp_vac(S2) x g0 x ln((m_s + fuel) / m_s)`, where
  `m_s = S2 dry + 4.21 + payload (+ 1.615 fairing if still on)`.
  `dv_plane = 2 v_orb sin(d_inc / 2)`, with v_orb the circular speed at the achieved periapsis.
  The climb is a Hohmann transfer from a circle at the mean insertion altitude to 560 km.

## Stand requests (owner sends, $2,000 each)

`flight_sw/tenerife_stand_requests.json` holds 3 exact bodies: nominal, seed 1212 and seed 2026. Each has:
- earth_tenerife, az 86.5, payload_mass_t 13.5;
- `script` equal to the file byte for byte (checked);
- no wind_shear_ms, so the stand uses the live value.

Nothing has been sent.

## Risks

1. The lab is not the server. Seeds use a different RNG, and only one nominal server stand (SZX, Hanle) has been
   compared. Fly the nominal stand first.
2. Tenerife shear is unknown. The sweep reaches 60 m/s, which covers 1.65 x 34.79, the largest scrub shear seen at
   Esrange.
3. It is not verified how a live `launch_transit` charges the climb to 560 km. The margin above covers both the
   plane change and the full Hohmann climb.
4. The kit mass is unconfirmed. Anything above 13.5 t exceeds cargo capacity regardless of the ascent margin.
