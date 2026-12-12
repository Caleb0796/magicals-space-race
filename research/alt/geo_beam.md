# GEO beam station from the rented Alcantara pad: can one Starter reach it, and does it pay? (read-only, catalog t3648 / macro t3649, refreshed 13:32 PST 2026-12-12; ascent and Lambert computed on the t3500 elements, which do not change)

**Verdict: NO-GO as asked (S2-only delivery).**

A "station as its own tug" variant is on conditional HOLD:
- unconditional EV is about −$30k;
- EV is about +$275k only if the ground checks pass first;
- it rests on 5 unverified mechanics.

## Sources (tick of each)
- `ops/live/catalog.json` **t3500** (free_read returned the cache, refreshed 13:27): Alcantara spaceport, nodes, modules, spot prices.
- `ops/live/macro.json`, beamed_energy:
  - **t3649:** clearing **$306/MWh**, saturation **0.87**, world supply 114.8 MWh/tick, Q_cap 131.7.
  - t3500: $317, saturation 0.79, supply 103.3.
  - t3304: $357, saturation 0.53, supply 69.1.
  - The price fell 14% in ~345 ticks. **The brief's $376 / saturation 0.43 is superseded.**
- Rules: `ops/live/SKILL_live.md` 3.4 (v_rot, plane change), 4.2 (8.64 h/tick, parking orbit first), 4.3 (coupling geo 1.00, sunlit 0.96–0.995, NEV 1.10x active / 0.05x wreck); `spacerace-docs/ACTIONS_REF.md` launch_transit (orbital transfers need explicit tof_hours).
- Beam formula: SZX `ops/beam/design.md` §4: MWh/tick = N × 0.42 MW × 8.64 h × coupling × flux × 0.82 (the 0.82 efficiency is unverified).
- Wear: SZX KNOWN_ISSUES #8 (100% risk: about 1% health/tick even while avoiding; station died t698→785) and #14 (0.2–0.5%/tick at ~18% risk), via `research/tenerife/economics_leo_freeflyer.md`.
- Lab (local launch-lab sim, not the server), all files in `research/alt/`:
  - `lab_check_alcantara.py`: copy of `tools/lab_check_tenerife.py`. Changes: lat −2.373, elev 42 m, az 90 (inc_achieved 2.373°, v_rot 464.7 m/s), target leo_equatorial 400 km, inc 2.5. Program: `flight_sw/tenerife_ascent_v1.py`, unchanged.
  - `lab_alcantara.json`: 108/108 pass (payloads 0–13.5 t, shear 0/30 m/s, 9 seeds). `lab_alcantara_b.json`: payloads 1–26 t, all reach orbit.
  - `lambert_geo.py`, `lambert_geo_out*.txt`: Lambert sweep from leo_equatorial to geo_ring. Uses catalog J2000 elements; the model matches the server true anomaly at t3500 (68.62° and 353.79°).

## 1. Ascent: S2 fuel left at 400 km equatorial (lab, nominal seed; payload = modules, plus 4.21 t hidden dry)
Fit: **F ≈ 26.0 − 0.86 × payload t**. This is about 3 t less than SZX's Hanle 29.05, because that fit did not include the hidden 4.21 t. Isp 463.8 s, so v_e = 4.548 km/s; m_s = 9.99 + 4.21 + payload. The dv column is left **after** the 200→400 km raise (~118 m/s). The plane change 2.373→2.5° costs about 0.

| payload t | S2 fuel t | dv left after raise km/s |
|---|---|---|
| 0 | 26.0 | 4.62 |
| 1 | 25.2 | 4.32 |
| 2 | 24.3 | 4.05 |
| 6.8 (frame + transmitter) | 20.2 | 2.93 |
| 7.8 (+ radiator) | 19.4 | 2.73 |
| 26 | 3.4 | 0.25 (still reaches orbit in 5/5 runs) |

## 2. LEO → GEO dv
- **Ideal Hohmann** from 400 km with the 2.3° plane change at apogee: **3.86 km/s** (2.40 + 1.46).
- **Lambert, immediate departure**, 60 departure ticks (3530–3589):
  - Either branch: minimum **3.88**, 25th percentile 4.84, median 5.34. 6 of 60 ticks are ≤ 4.3 and 12 of 60 are ≤ 4.6.
  - **Short way only** (`SHORT=1`, `lambert_geo_short.txt`; SZX trusted only short-way solutions): minimum 3.88, 25th percentile 5.54, median 6.51, **7 of 60 ticks ≤ 4.58**.
  - The best windows use tof 4.5–9 h.
- **Max payload one Starter's S2 can take to GEO: about 2 t at a ≥ 3.9–4.05 window with zero margin; about 1.2 t with a 5% margin.**
- The smallest beam station is frame_orbital 3.0 + solar_power_transmitter 3.8 = **6.8 t**, and the S2 then has 2.93 km/s. It is **~0.9–1.1 km/s short. Not possible.**

## 3. Other targets
- **meo_ring:** risk **100%**, debris 57.3 t at t3648, inc 55° (about a 52° plane change). Dead.
- **eml2_halo / lunar_gateway / eml4_shipyard:** risk 0.02 / 0.33 / 4.9%. Ideal dv is 3.8–4.2 (SZX), the same as GEO, so they are just as unreachable on S2 alone. Beaming coupling is only defined for **Earth orbital shells** (SKILL 4.3 item 3). At Lagrange points the beam revenue is probably 0, so they are useless for this anyway.
- **geo_ring now:** risk **3.36%** at t3648 (2.96% at t3500), debris 1.42 t, flux 0.969, T_sink 195 K. This is the best orbit on the board for a beamer.
- **leo_equatorial (the mandatory parking orbit):** risk **100%**, debris **46.4 t** at t3648, flux 0.0 at t3500. Parking time is 1 tick minimum. Add up to about 6 ticks of pass queue (KNOWN_ISSUES #2), and wait for a dv window: about 5–9 ticks for ≤ 4.58 (short way 7 of 60), about 10 for ≤ 4.3. **Expected 5–15 ticks parked, at ~1%/tick health.** Whether a parked kit or stage can be hit and wrecked outright: unknown.

## 4. The only one-Starter route: station as its own tug (unverified)
- **Blueprint:** frame_orbital 3.0 + solar_power_transmitter 3.8 + radiator 1.0 + thruster (hydrolox 450 s, 1.4 t) = **9.2 t dry**, plus **16.8 t hydrolox** in the frame and thruster tanks (18 + 14 t capacity). Launch mass 26 t.
- **No solar_array:** the transmitter makes its own 420 kWe. **No battery:** GEO is sunlit 0.96–0.995, and the frame (50 kWh) and transmitter (60 kWh) have storage.
- **Heat:** generation is 68 + 3 = 71 kW; rejection is 36 + 6 + 180 = 222 kW, so it is fine at a 195 K sink.
- **Flight:** S2 lifts it to leo_equatorial (lab: 26 t reaches orbit). Deploy there, then the station flies launch_transit to geo_ring on its own propellant: 4.413 × ln(26 / 9.2) = **4.58 km/s**. That covers any window ≤ 4.58: about 1 tick in 5, or 1 in 9 on the short way only.
- **Unverified steps:**
  - Launching a kit with propellant already in its tanks.
  - Deploying at a 100%-risk node.
  - The server billing an orbital launch_transit to the module thruster.
  - Whether the hidden 4.21 t stays with S2.
  - Whether the server's transfer dv matches this Lambert, including the long-way or short-way choice.
  - Whether the server accepts a 26 t payload. The lab has only 5 runs at shear 0, with a minimum S2 margin of 222 m/s.

## 5. Revenue at GEO (1 transmitter)
- Energy: 0.42 × 8.64 × 1.00 × 0.969 × 0.82 = **2.88 MWh/tick**. Without the 0.82 it is 3.52.
- At $306 that is **$882/tick now** ($1,077 without the 0.82).
- The price is falling: supply is +34 MWh per ~200 ticks. P = 480 / (1 + 0.65 S / Q_cap). Supply 200 at Q_cap 145 gives about $252; supply 300 at Q_cap 161 gives about $217.
- **Life average about $250/MWh, so about $720/tick.** If a ground-pass factor of 0.63 applies, as for compute, about $455.

## 6. Cost (new Starter at Alcantara: mfg 1.15, prop 1.12)
| item | $ |
|---|---|
| Starter: brief $183k at mfg 0.92, scaled to 1.15 | 228.7k |
| Starter propellant: brief $91k at prop 0.83, scaled to 1.12 | 122.8k |
| Pad rent | 3.8k |
| Kit: (34 + 68 + 9 + 21)k = 132k × 1.15 | 151.8k |
| Station propellant: 14.4 t lox, 2.4 t lh2 at ask × 1.12 | ~4.7k |
| Stands (ascent at 26 t, autonomy) | ~5k |
| **Total cash** | **≈ $517k** |
| S2-only variant (frame + transmitter + radiator, 132k − 21k) | ≈ $490k, but cannot reach GEO |

## 7. EV of the tug variant (NEV change by t10080)
- **Timing:** live about t4,700. Decide about t3,700, then about 1,000 ticks to prepare (SZX orbit_strategy.md §4.2 counted 1,100–1,400 for two Starters; this is one Starter plus a kit), then transfer under 1 tick and deploy about 5. That leaves about 5,400 ticks.
- **P(chain OK) ≈ 0.30.** It is 0.9 (first Alcantara launch, lab only) × 0.6 (fueled kit accepted and deploys at leo_equatorial) × 0.6 (survives 5–12 parked ticks and the server accepts the self-propelled transfer within 4.58 km/s) × 0.9 (injected faults handled).
- **Life at GEO**, at 3% risk; GEO wear is unmeasured. P 0.4 about 800 ticks, P 0.4 about 2,000, P 0.2 to the end (5,400), so **E ≈ 2,200 ticks**. The terminal value is 1.10 × 152k × 0.2 ≈ $33k.
- **Unconditional EV = 0.30 × (2,200 × 720 + 33k) − 517k ≈ −$32k.**
  - At $455/tick (pass factor): **−$210k**.
- **EV conditional on ground checks passing before the Starter is bought:** this covers the fueled-kit launch and the self-propelled transfer being accepted. P is then 0.9 × 0.6 × 0.9 ≈ 0.49, and EV ≈ 0.49 × 1.62M − 517k ≈ **+$275k**.
  - At $455/tick: about +$15k.
  - Worst case: −$517k (RUD, or dies at leo_equatorial).
- **Break-even** needs P × life × rev ≈ $517k. At P 0.3 and $720 that is about 2,400 ticks of life; at P 0.49, about 1,470 ticks.

## 8. GO / NO-GO
1. **NO-GO:** a beam station at GEO, MEO or a Lagrange point delivered by S2 alone from Alcantara. The minimal 6.8 t station is about 0.9 km/s short of even a Hohmann transfer; S2-only capacity is about 2 t.
2. **HOLD (no money):** the tug variant. EV is about 0 and rests on 4 unverified server mechanics. GO only if all of these are cleared:
   - a free or cheap check shows a kit can launch with propellant in its own tanks, and that an orbital launch_transit from a module thruster is accepted;
   - any rival's GEO asset shows wear ≤ 0.15%/tick on the free leaderboard or catalog;
   - beamed price is ≥ $280 at decision time. It is $306 now and falling about $11 per 100 ticks, so this gate fails in about 250 ticks.
3. **Cheapest de-risk:** read the leaderboard for any team with an asset at geo_ring, and see how long it has held its value.
