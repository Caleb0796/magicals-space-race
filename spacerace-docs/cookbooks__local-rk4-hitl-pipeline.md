Source: https://mntnview-hack.durableintel.com/cookbooks/local-rk4-hitl-pipeline

Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline · Systems of Intelligence                        

Durable Intellıgence </> 

- Event </>

- The Sim </sim>

- Quickstart </quickstart>

- Docs & API </docs>

- Cookbooks </cookbooks>

- Resources </resources>

Search ⌘K Quickstart → </quickstart> Menu 

Event→ </>The Sim→ </sim>Quickstart→ </quickstart>Docs & API→ </docs>Cookbooks→ </cookbooks>Resources→ </resources> Search docs, schedule & actions⌘K 

← All Cookbooks </cookbooks> How-To · Onboard GNC & FDIR 

# Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline

Lint VM syntax, simulate 0.5 s polar RK4 ascent locally for $0, and write explicit vis-viva SECO guidance.

Pre-Flight Python-Subset VM Static LinterMinimal 0.5 s Polar RK4 Ascent IntegratorRaw Onboard Vis-Viva & Explicit SECO ControllerVerify It Works 

Prerequisites

- Python 3.11+ standard library (`ast`, `math`, `pathlib`)

- Local repository directory `flight_sw/` for versioned controllers

## Pre-Flight Python-Subset VM Static Linter

Check every onboard script against the Space Race VM grammar rules locally (no `is` / `is not`, no `try` / `except`, no `lambda` or `class`, max 24,576 bytes, required `step` or `step_site` function).

tools/lint_vm.py · pythonCopy

```

import ast, sys
from pathlib import Path

FORBIDDEN_NODES = (
ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global,
ast.Nonlocal, ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom,
)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)

def lint_vm_source(path: Path, expected_entry: str) -> list[str]:
src = path.read_text()
errs = []
if len(src.encode("utf-8")) > 24_576:
errs.append(f"Source exceeds 24,576 bytes ({len(src.encode('utf-8'))} B)")
tree = ast.parse(src, filename=str(path))
if not any(isinstance(n, ast.FunctionDef) and n.name == expected_entry for n in tree.body):
errs.append(f"Missing top-level entry point: def {expected_entry}(telem, mem):")
for node in ast.walk(tree):
if isinstance(node, FORBIDDEN_NODES):
errs.append(f"Line {node.lineno}: unsupported VM syntax {type(node).__name__}")
elif isinstance(node, ast.Compare) and any(isinstance(op, FORBIDDEN_OPS) for op in node.ops):
errs.append(f"Line {node.lineno}: use == None / != None instead of is / is not")
elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
errs.append(f"Line {node.lineno}: augmented {type(node.op).__name__} not supported")
elif isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
errs.append(f"Line {node.lineno}: only 'import math' is permitted")
elif isinstance(node, ast.ImportFrom):
errs.append(f"Line {node.lineno}: 'from ... import' not permitted; use 'import math'")
return errs

if __name__ == "__main__":
p = Path(sys.argv[1])
entry = sys.argv[2] if len(sys.argv) > 2 else "step"
issues = lint_vm_source(p, entry)
if issues:
for msg in issues:
print("VM LINT ERROR:", msg)
sys.exit(1)
print(f"OK: {p} passes Space Race Python-subset VM checks")
```

## Minimal 0.5 s Polar RK4 Ascent Integrator

Test pitch schedules, Max-Q throttling, fairing jettison, staging, and SECO on your laptop or Azure CPU workers for $0 before calling `POST /v1/company/test-stand/flight`.

tools/local_rk4_ascent.py · pythonCopy

```

import math

MU_EARTH = 3.986004418e14
R_EARTH = 6_371_000.0
G0 = 9.80665

def earth_atm(alt_m: float, atm_disp: float = 1.0) -> tuple[float, float, float]:
h = max(0.0, alt_m)
if h >= 110_000.0:
return (0.0, 0.0, 300.0)
h_eff = 1.04 * 8400.0 if h < 12_000.0 else 0.90 * 8400.0
tau = max(0.0, min(1.0, (110_000.0 - h) / 6000.0))
decay = math.exp(-h / h_eff) * tau * atm_disp
rho = 1.225 * decay
p_amb = 101_325.0 * decay
temp = max(190.0, 288.0 - 0.0055 * min(h, 12_000.0))
a_sound = max(180.0, math.sqrt(401.8 * temp))
return (rho, p_amb, a_sound)

def rk4_step(r: float, th: float, vr: float, vt: float, m_kg: float, f_r: float, f_t: float, cd_area: float, rho: float, v_rot: float, dt: float = 0.5):
def deriv(rr, vv_r, vv_t):
v_air_t = vv_t - v_rot * (rr / R_EARTH)
v_air = math.hypot(vv_r, v_air_t)
drag = 0.5 * rho * v_air * v_air * cd_area
d_r = -drag * (vv_r / v_air) if v_air > 1e-6 else 0.0
d_t = -drag * (v_air_t / v_air) if v_air > 1e-6 else 0.0
a_r = (f_r + d_r) / m_kg - MU_EARTH / (rr * rr) + (vv_t * vv_t) / rr
a_t = (f_t + d_t) / m_kg - (vv_r * vv_t) / rr
return (vv_r, vv_t / rr - v_rot / R_EARTH, a_r, a_t)

k1 = deriv(r, vr, vt)
k2 = deriv(r + 0.5 * dt * k1[0], vr + 0.5 * dt * k1[2], vt + 0.5 * dt * k1[3])
k3 = deriv(r + 0.5 * dt * k2[0], vr + 0.5 * dt * k2[2], vt + 0.5 * dt * k2[3])
k4 = deriv(r + dt * k3[0], vr + dt * k3[2], vt + dt * k3[3])
return (
r + (dt / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
th + (dt / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
vr + (dt / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]),
vt + (dt / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3]),
)
```

## Raw Onboard Vis-Viva & Explicit SECO Controller

Flight telemetry omits `apoapsis_m`, `periapsis_m`, `stopping_dist_m`, and `twr_local`. Derive orbital elements onboard from `body_mu_m3_s2`, `r_m`, `body_radius_m`, `v_radial_ms`, and `v_tangential_ms`, then command `stage_sep`, `fairing_jettison`, and `throttle = 0.0` explicitly.

flight_sw/ascent_skeleton.py · pythonCopy

```

import math

def compute_apsides(telem):
"""Pure Python-subset vis-viva helper from raw kinematic telem keys."""
r = telem["r_m"]
r_body = telem["body_radius_m"]
mu = telem["body_mu_m3_s2"]
vr = telem["v_radial_ms"]
vt = telem["v_tangential_ms"]

energy = 0.5 * (vr * vr + vt * vt) - mu / r
ang_mom = r * vt
disc = 1.0 + (2.0 * energy * ang_mom * ang_mom) / (mu * mu)
ecc = math.sqrt(disc) if disc > 0.0 else 0.0

if energy >= -1e-6:
return (1e12, (r - r_body), ecc)

sma = -mu / (2.0 * energy)
return (sma * (1.0 + ecc) - r_body, sma * (1.0 - ecc) - r_body, ecc)

def step(telem, mem):
alt = telem["alt_m"]
q = telem["dyn_pressure_pa"]
max_q = telem["max_q_limit_pa"]
apo, peri, ecc = compute_apsides(telem)

# 1. Explicit SECO once inside a valid, non-reentering Earth orbit
if peri >= 152000.0 and ecc < 0.20:
return {"throttle": 0.0, "pitch_deg": 0.0}

# 2. Separate Stage 1 with reserve if you also bind a booster_landing program
stage_sep = False
if telem["stage_idx"] == 0 and telem["stage_fuel_t"] <= 28.0:
stage_sep = True

# 3. Jettison fairing only above sensible atmosphere to avoid 14 kPa Q limit
jettison = telem["fairing_attached"] and alt > 95000.0 and q < 50.0

# 4. Tune your gravity-turn pitch schedule + Max-Q throttle bucket on local RK4
if alt < 2000.0:
pitch = 88.0
elif alt < 55000.0:
frac = (alt - 2000.0) / 53000.0
pitch = 88.0 - 66.0 * (frac ** 0.72)
else:
pitch = clamp(18.0 - 0.025 * telem["v_radial_ms"], -6.0, 22.0)

throttle = 0.65 if q > 0.72 * max_q else 1.0
return {
"throttle": throttle,
"pitch_deg": pitch,
"stage_sep": stage_sep,
"fairing_jettison": jettison,
}
```

## Verify It Works

Lint your flight script locally, then sweep `atm_disp` in `[0.985, 1.015]`, `thrust_disp` in `[0.99, 1.01]`, and `wind_disp` in `[-1, 1]` before spending $2,000 on `POST /v1/company/test-stand/flight`.

verify_vm.sh · bashCopy

```

python3 tools/lint_vm.py flight_sw/ascent_skeleton.py step
```

expected outputCopy

```

OK: flight_sw/ascent_skeleton.py passes Space Race Python-subset VM checks
```

HITL Flight Stand runs cost $2,000 ($750 for Site Autonomy) with a 16-run / 10-tick cap. Run HITL only after local sweeps pass.

More Cookbooks 16-Tick WebSocket Ingestor & SQLite Store → </cookbooks/stream-ingestor>J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench → </cookbooks/astrodynamics-workbench>Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API → </cookbooks/hybrid-swarm-architecture>Off-Earth step_site() FDIR, Thermal & Cryo Survival → </cookbooks/site-autonomy-fdir>Deploying to Azure Container Apps → </cookbooks/azure-deployment-runbook> 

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
