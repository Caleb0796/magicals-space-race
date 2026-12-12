Source: https://mntnview-hack.durableintel.com/cookbooks/site-autonomy-fdir

Off-Earth step_site() FDIR, Thermal & Cryo Survival · Systems of Intelligence                        

Durable Intellıgence </> 

- Event </>

- The Sim </sim>

- Quickstart </quickstart>

- Docs & API </docs>

- Cookbooks </cookbooks>

- Resources </resources>

Search ⌘K Quickstart → </quickstart> Menu 

Event→ </>The Sim→ </sim>Quickstart→ </quickstart>Docs & API→ </docs>Cookbooks→ </cookbooks>Resources→ </resources> Search docs, schedule & actions⌘K 

← All Cookbooks </cookbooks> How-To · Off-Earth Edge Autonomy 

# Off-Earth step_site() FDIR, Thermal & Cryo Survival

Keep lunar, Martian, and orbital assets alive through 14-day nights, CME storms, 395 K thermal limits, and LH2 boiloff.

Survival Priority Order Inside step_site(telem, mem)Deterministic FDIR Controller TemplateVerify It Works 

Prerequisites

- Python 3.11+ with `httpx` (`pip install httpx`)

- `tools/lint_vm.py` from the Local RK4 & HITL Cookbook </cookbooks/local-rk4-hitl-pipeline>

- Environment variables `SPACERACE_API_URL` and `SPACERACE_API_TOKEN`

## Survival Priority Order Inside step_site(telem, mem)

Off-Earth sites lose health fastest from four faults: radiation latch-up (`sel_latched`), thermal runaway (above 395 K, -28% health per tick), bus freeze (below 218 K), and cryogenic overpressure (above 285 kPa). Evaluate reflexes in strict priority order before setting industrial duty cycle:

- 1. Radiation latch-up: if `sel_latched` is `True`, return `avionics_power_cycle = True` and `duty_cycle = 0.0` immediately; if `edac_seu_count > 0`, enable `edac_scrub = True`.

- 2. Debris conjunction: if `collision_risk_pct > 1.2`, set `evade_conjunction = True`.

- 3. Thermal envelope: hold `bus_temp_k` inside 245 K to 335 K (avoiding cold battery derate below 238 K and compute derate above 335 K).

- 4. Cryogenic ullage: run `cryocooler_kw` when `lox`, `lh2`, or `lch4` ullage exceeds 225 kPa, accounting for 1.15x waste heat rejected into the bus radiator.

## Deterministic FDIR Controller Template

This Python-subset controller stays well within the 2,400 ops/tick budget and handles all seven HITL autonomy scenarios while leaving space for site-specific drilling or refining logic.

flight_sw/site_fdir_v1.py · pythonCopy

```

def step_site(telem, mem):
cmd = {
"enabled": True,
"duty_cycle": 1.0,
"heater_kw": 0.0,
"cryocooler_kw": 0.0,
"coolant_loop": "dual",
"edac_scrub": telem["edac_seu_count"] > 0,
"auto_repair": telem["health"] < 0.92 and telem["repair_parts_needed_t"] > 0.0,
}

# 1. Clear radiation latch-up immediately
if telem["sel_latched"]:
cmd["avionics_power_cycle"] = True
cmd["duty_cycle"] = 0.0
return cmd

# 2. Evade orbital debris conjunctions
if telem["collision_risk_pct"] > 1.2:
cmd["evade_conjunction"] = True

# 3. Shed load during active flares, incoming CMEs (cme_eta_ticks is -1.0 when none), or low battery
batt = telem["battery_pct"]
cme_eta = telem["cme_eta_ticks"]
flare = telem["flare_active"] or (cme_eta >= 0.0 and cme_eta <= 2.0)
if flare:
cmd["duty_cycle"] = 0.15
elif batt < 0.25:
cmd["duty_cycle"] = 0.10
elif batt < 0.45 and telem["solar_flux"] < 0.1:
cmd["duty_cycle"] = 0.35

# 4. Maintain 245..335 K thermal envelope (freeze < 218 K, runaway > 395 K)
t_bus = telem["bus_temp_k"]
if t_bus < 248.0:
cmd["heater_kw"] = clamp((252.0 - t_bus) * 3.5, 5.0, 90.0)
cmd["coolant_loop"] = "stowed"
elif t_bus > 332.0:
cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.45 if t_bus < 360.0 else 0.0)
cmd["coolant_loop"] = "dual"

# 5. Active ZBO cryocooling before 285 kPa relief venting
max_ullage = max(telem["lox_ullage_kpa"], telem["lh2_ullage_kpa"], telem["lch4_ullage_kpa"])
if max_ullage > 225.0 and batt > 0.30 and t_bus < 340.0:
cmd["cryocooler_kw"] = clamp((max_ullage - 220.0) * 1.4, 8.0, 95.0)

# 6. Clear lunar/Martian dust and auger glaze when power is healthy
if telem["solar_dust_coat"] > 0.12 and batt > 0.50:
cmd["eds_dust_sweep_kw"] = 12.0
if telem["auger_glaze_mm"] > 0.8 and batt > 0.50:
cmd["bakeout_kw"] = 20.0
cmd["drill_rpm"] = -40.0

return cmd
```

## Verify It Works

Lint the controller first, then run the high-risk hazard scenarios against `POST /v1/company/test-stand/autonomy` ($750 per run).

qualify_site.sh · bashCopy

```

python3 tools/lint_vm.py flight_sw/site_fdir_v1.py step_site

for SCENARIO in lunar_night cme_storm cryo_boiloff high_heat; do
python3 - "$SCENARIO" <<'PY'
import os, sys, httpx
src = open("flight_sw/site_fdir_v1.py").read()
r = httpx.post(
f"{os.environ['SPACERACE_API_URL']}/v1/company/test-stand/autonomy",
headers={"Authorization": f"Bearer {os.environ['SPACERACE_API_TOKEN']}"},
json={"scenario": sys.argv[1], "ticks": 72, "code": src},
timeout=30.0,
)
print(sys.argv[1], r.status_code, r.json().get("outcome"), r.json().get("min_health"))
PY
done
```

expected outputCopy

```

OK: flight_sw/site_fdir_v1.py passes Space Race Python-subset VM checks
lunar_night 200 survived 0.98
cme_storm 200 survived 0.96
cryo_boiloff 200 survived 0.99
high_heat 200 survived 0.97
```

Off-Earth industrial assets execute step_site(telem, mem) locally with no light lag. A VmError or unhandled sel_latched freezes actuators at full draw.

More Cookbooks 16-Tick WebSocket Ingestor & SQLite Store → </cookbooks/stream-ingestor>J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench → </cookbooks/astrodynamics-workbench>Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline → </cookbooks/local-rk4-hitl-pipeline>Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API → </cookbooks/hybrid-swarm-architecture>Deploying to Azure Container Apps → </cookbooks/azure-deployment-runbook> 

Systems of Intelligence

Durable Intellıgence     

Your reading position and optional team token stay saved in this browser only.
Forget this device 
1045 La Avenida St, Mountain View, CA 94043 (Microsoft) · Directions from SF → 

#### Portal
Event & Schedule </> The Simulation </sim> Claude Code Quickstart </quickstart> Docs & Wire Protocol </docs> Ground-Segment Cookbooks </cookbooks> Partner Resources </resources> 

#### Specifications
Architecture Skill (SKILL.md) </docs/skill> Wire Protocol & Stream ICD </docs/protocol> White-Box Physics Spec </docs/physics> Onboard Flight VM & HITL </docs/flight-vm> 48-Action & Market Reference </docs/actions> 

Systems of Intelligence · Durable Intelligence, Anthropic, and Microsoft · Mountain View, CA · December 12, 2026

Continue reading:  → ✕ 

Search  Esc 

Transport from San Francisco 

## Microsoft Silicon Valley

1045 La Avenida St, Mountain View, CA 94043, United States Copy address 

Esc 

### Caltrain from San Francisco
~70 min total · Every 30 min Sat 

Board Southbound Caltrain at SF 4th & King (or 22nd St) to Mountain View Station (~58 min direct). Saturday trains around 7:55 AM or 8:25 AM get you in with time to spare before 9:30 AM doors.

Microsoft's campus is 2.2 miles north of Mountain View Station. Grab a 6-minute Uber or Lyft, hop on VTA Bus 40 (runs daily to Shoreline & Pear, 0.5 mi walk), or bring a bike on Caltrain for a 10-minute ride along the Stevens Creek Trail. Heads up: MVgo shuttles run weekdays only.

Google Maps Transit ↗ <https://www.google.com/maps/dir/?api=1&origin=San+Francisco+Caltrain+Station%2C+CA&destination=1045+La+Avenida+St%2C+Mountain+View%2C+CA+94043&travelmode=transit> Apple Maps Transit ↗ <https://maps.apple.com/?saddr=San+Francisco,+CA&daddr=1045+La+Avenida+St,+Mountain+View,+CA+94043&dirflg=r> Caltrain Schedule ↗ <https://www.caltrain.com/schedules> VTA Route 40 ↗ <https://www.vta.org/go/routes/40> 

### Driving or Rideshare from SF
~45 to 55 min via US-101 S 

Take US-101 South to the Shoreline Blvd exit and turn onto La Avenida St. Visitor parking is clearly signed off Macon Ave on the west side of campus.

Google Maps Driving ↗ <https://www.google.com/maps/dir/?api=1&origin=San+Francisco%2C+CA&destination=1045+La+Avenida+St%2C+Mountain+View%2C+CA+94043&travelmode=driving> Uber to Venue ↗ <https://m.uber.com/ul/?action=setPickup&pickup=my_location&dropoff%5Bformatted_address%5D=1045%20La%20Avenida%20St%2C%20Mountain%20View%2C%20CA%2094043&dropoff%5Bnickname%5D=Microsoft%20Silicon%20Valley> Lyft to Venue ↗ <https://ride.lyft.com/ridetype?destination%5Baddress%5D=1045%20La%20Avenida%20St%2C%20Mountain%20View%2C%20CA%2094043>
