# Launch variants available to Fable (2026-12-12 14:46 PST)

One Starter (asm_starter_lifter_1) and one beam station kit (1 x solar_power_transmitter + radiator). All three
playbooks are `exclusive: true`, `max_launches: 1`: Fable picks one with `arm`. Only one can fly.

| Variant (playbook) | Route, az | Quoted spend | Revenue/tick if alive | Risk now (min seen) | Debris now | Lab pass |
|---|---|---|---|---|---|---|
| esrange_beam_v1 | Esrange to sso_polar (97.6 deg), az -15 | $109,620 | 2.44 MWh, about $854 | 100% (100%) | 128.3 t (falling from 148.5) | 1,300/1,300 |
| tenerife_beam_v1 (v2 live) | Tenerife to leo_freeflyer (560 km, 28.5 deg), az 86.5 | $351,456.47 | 1.22 MWh, about $427 (playbook readme: 1.66 MWh, $581 with flux 0.90) | 100% (18.3%) | 58.1 t | 2,200/2,200 |
| tenerife_leo_return_beam_v1 (new) | Tenerife to leo_return (400 km, 51.64 deg), az 44.75 | $351,456.47 | 1.22 MWh, about $427 | 100% (68.6%) | 110.2 t (rising; 43 to 110 t over the last 10 rows) | 2,000/2,000 |

Sources and scope:
- Spend: each playbook's `_readme` quote. Tenerife = stands $7,500 + kit $113,220 + surface transfer $227,736.47 +
  pad lease $3,000. Esrange = stands $7,500 + kit $102,120 (own pad, no transfer).
- Revenue: swarm/candidates.py constants, 0.42 MW x 8.64 h x coupling x sunlit x 0.82; coupling/sunlit
  sso_polar 0.88/0.93, leo_freeflyer and leo_return 0.62/0.66. Price $350.78/MWh = beamed_energy clearing price in
  research/macro_latest.json. The launch gate also needs the price at or above $350 for every step up to build_kit.
- Risk and debris: logs/risk_history.jsonl, 74 rows, ticks 3,573 to 5,345 (21:30 to 22:45 UTC). "Risk now" is the
  last row; "min seen" is the minimum over those 74 rows. Last tick below 100%: leo_freeflyer 5,223,
  leo_return 4,353, sso_polar never in this window.
- Lab: tools/lab_check_esrange.py (esrange_beam_v1 readme), tools/lab_check_tenerife.py (caller's figure for
  tenerife_ascent_v1 to 560 km), tools/lab_check_tenerife_multi.py for leo_return: flight_sw/tenerife_ascent_v1.py
  unchanged (sha256 a4399c561629), payload 0/8/10.5/13.5 t, shear 0/15/30/45/60 m/s, nominal + 24 seeds = 500 runs
  per mode x 4 modes (base, --auto-seco, --corrupt 0.05, --alt-offset 2390) = 2,000/2,000; min dv margin after
  plane change and climb to 400 km +1,662 m/s; insertion periapsis 183 to 200 km.

Launch gate in all three playbooks (read from the files): risk at the destination node at or below 20% over the last 5 samples, not after tick
8,600 (esrange_beam_v1 also has weather_clear); market and risk gates (10% over 20 samples, price $350) hold every step up to build_kit (not after 7,700).

Known gap for leo_return: daemon/config.py ROUTE.launch_origin_for_destination pins only leo_freeflyer to
earth_tenerife. leo_return is unpinned, so send_batch does not by itself block a launch from the Esrange pad if the pulse
lags; the playbook order (transfer, bind_pad, then launch) and the in-transit refusal are the guard. Adding
`"leo_return": "earth_tenerife"` to that map (config change, not made here) closes it.

Blueprint name: tenerife_leo_return_beam_v1 registers its own `magicals_beam_lr1`. It is not in
config ROUTE["blueprints"], so the build_kit quote comes from daemon/budget._registered_blueprint (the reg_bp
row in action_batches): checked offline, quote_build without a DB = None, with magicals_beam_tf1 = $113,220. If reg_bp
has not run, build_kit stays "cash floor: no quote" (blocked, no spend).
