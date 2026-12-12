# Esrange ascent program: esrange_ascent_v1 (lab-checked, no stand flown yet)

Date 2026-12-12. Program `flight_sw/esrange_ascent_v1.py`, sha256 `e82dd59df797...fa40`, 5,469 bytes.
Lint (`tools/lint_vm.py`) OK, no warnings. Behaviour frames (`tools/frames.py`) 12/12 pass.
All numbers below come from the **local launch-lab simulator**, not the server, unless marked "server".

## Answer

- **sso_polar (az -15): flies the 13.5 t cargo cap with large margin.** At 13.5 t the lowest S2 fuel left
  over 24 seeds plus nominal, at each of 6 shears from 0 to 57.4 m/s, is 9.48 t. That gives 1,338 m/s of dv
  against a 273 m/s plane change, so **+1,065 m/s margin**. Margin is still **+824 m/s** if the server also
  charges the Hohmann climb from about 200 km to 620 km (about 240 m/s). Payload is limited by the 13.5 t
  cargo capacity, not by the rocket.
- **Lab pass rate: 1,300/1,300 runs.** Breakdown:
  - 400 main runs: 4 payloads x 4 shears x 25 (nominal + seeds 1..24).
  - 200 with server auto-SECO emulated.
  - 200 with 5% corrupted frames.
  - 100 with alt_m offset +330 m.
  - 200 at shears 45 and 57.4 m/s (57.4 = 1.65 x the 34.79 scrub shear).
  - 200 at az -14.9.
- **leo_return (az 90): feasible only up to about 9.7 t of payload, and with real margin only up to 8 t.** It
  needs about 2,202 m/s of plane change from the S2 fuel that is left. Margin, as the minimum over 25 runs at
  each of shears 0, 12.89 and 34.79:

| payload t | S2 fuel left min t | dv margin, plane only (m/s) | dv margin, plane + climb to 400 km (m/s) |
|---|---|---|---|
| 0 | 23.25 | +2,208 | +2,092 |
| 4 | 19.79 | +1,145 | +1,028 |
| 6 | 18.07 | +703 | +584 |
| 8 | 16.30 | +302 | +186 |
| 10.5 | 14.13 | **-146** | -265 |
| 13.5 | 11.45 | **-628** | -745 |

So leo_return cannot take the planned 13.35 t kit and cargo.

## sso_polar results (az -15, target 620 km, max_q 52 kPa, hidden dry 4.21 t)

Minimum over 25 runs (nominal + seeds 1..24) at each shear, for shears 0, 12.89 (live, clear), 20 and 34.79:

| payload t | pass | S2 fuel min t | nominal S2 fuel t | dv margin, plane (m/s) | dv margin, plane + climb to 620 km (m/s) | peak Q max kPa | peak g max |
|---|---|---|---|---|---|---|---|
| 0 | 100/100 | 21.40 | 21.65 | +3,908 | +3,671 | 28.5 | 5.13 |
| 8 | 100/100 | 14.36 | 14.64 | +1,996 | +1,759 | 28.0 | 4.89 |
| 10.5 | 100/100 | 12.16 | 12.45 | +1,547 | +1,307 | 27.8 | 4.82 |
| 13.5 | 100/100 | 9.48 | 9.77 | +1,065 | +824 | 27.6 | 4.74 |

Limits and other checks:
- Peak Q-alpha is at most 3.1 kPa against a 15.6 kPa limit (0.30 x 52 kPa). At 57.4 m/s shear: Q 29.7 kPa,
  Q-alpha 4.5 kPa.
- Insertion orbit: periapsis 185-199 km, apoapsis 199-210 km. With corrupted frames, apoapsis goes up to 293 km.
- Peak VM ops per step: 731, against a budget of 4,000.
- Nominal at 13.5 t:
  - stage sep at T+178 s, 84.0 km;
  - SECO at T+623.5 s;
  - orbit 193.6 x 200.1 km;
  - 9.77 t S2 fuel left.

## Method

- **Guidance law.** The law is SZX `ascent_v1` (Hanle), unchanged. Only the header comment was rewritten for
  Esrange. The law:
  - S1 pitch 88 deg, then 22 deg by 55 km;
  - stage sep at 3 t of S1 fuel;
  - S2 holds 200 km altitude;
  - SECO at periapsis >= 165 km, e < 0.20, apoapsis < 0.9 x 4 x target;
  - bad frames hold the last command.
- **Lab tool.** `tools/lab_check_esrange.py` uses lat 67.893, elevation 330 m, az -15 and target 620 km
  (`--target leo_return` gives az 90 and 400 km). Live shear comes from the newest `telemetry_pulse` in the
  local mirror PG. It was 34.79 m/s at scrub and 12.89 m/s at clear during this session.
  `--shear` / `--shears` override it. The other options are `--auto-seco`, `--corrupt`, `--alt-offset` and
  `--az`.
- **Calibration against the server.** The lab reproduces the SZX server nominal stand exactly when 4.21 t is
  added to the payload: 197.7 x 202.8 km, 25.5 t left, Max-Q 16.97 kPa, 5.08 g, sep T+178 s at 93.2 km
  (`../Systems-of-Intelligence/ops/first_flight/stand_nominal_resp.json`). The server's T+0 mass_t is
  567.443 = 520 + 47.443 blueprint dry mass, and the S2 mass at SECO is 39.705 = 9.989 + 4.21 + 25.504. So
  the 4.21 t of blueprint dry mass that the stage and fairing dries do not explain rides to orbit on S2. The
  lab always adds it; stand bodies must not.
- **dv margin.** `dv_avail = 463.8 s x g0 x ln((m_s + fuel) / m_s)`, where
  `m_s = 9.989 + 4.21 + payload (+ 1.615 if the fairing is still on)`.
  `dv_plane = 2 v_orb sin(d_inc / 2)`, with v_orb the circular speed at the achieved periapsis (about 273 m/s;
  the cookbook value is 269).
- **Auto-SECO.** The emulated server auto-SECO (4 settled thrusting steps) never fired before the program's own
  SECO, so results are identical with and without it.

## Stand requests (owner sends, $2,000 each)

`flight_sw/esrange_stand_requests.json` holds 3 exact bodies: nominal, seed 1212 and seed 2026. Each has:
- earth_esrange, az -15.0, payload_mass_t 13.5;
- `script` equal to the file byte for byte (checked);
- no wind_shear_ms, so the stand uses the live value.

Fallback: az -14.9 if -15.0 is refused with a 400 (charged $0).

## Risks

1. The lab is not the server. Seeds use a different RNG, and only one nominal server stand (Hanle) has been
   compared. Fly the nominal stand first.
2. It is not verified how a live `launch_transit` charges the plane change. The margin covers the plane change
   plus the full climb to 620 km.
3. sso_polar collision risk was 100% (research/launch_go_nogo.md). That is a mission risk, not an ascent risk.
4. The kit mass is unconfirmed (planned 13.35 t). Anything above 13.5 t exceeds cargo capacity regardless of
   the ascent margin.
5. The owner's uploaded `ascent-v1` (gnc-38836) has unknown source and was not compared.
