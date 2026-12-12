Source: https://mntnview-hack.durableintel.com/cookbooks/astrodynamics-workbench

J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench · Systems of Intelligence                        

Durable Intellıgence </> 

- Event </>

- The Sim </sim>

- Quickstart </quickstart>

- Docs & API </docs>

- Cookbooks </cookbooks>

- Resources </resources>

Search ⌘K Quickstart → </quickstart> Menu 

Event→ </>The Sim→ </sim>Quickstart→ </quickstart>Docs & API→ </docs>Cookbooks→ </cookbooks>Resources→ </resources> Search docs, schedule & actions⌘K 

← All Cookbooks </cookbooks> How-To · Astrodynamics & Mission Design 

# J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench

Compute explicit launch_azimuth_deg and patched-conic tof_hours locally from GET /v1/catalog.

Solving Earth Launch Azimuth & Plane-Change Penalty3D J2000 Keplerian Propagation from /v1/catalogPorkchop Sweep & Verification 

Prerequisites

- Python 3.11+ standard library (`math`)

- Cached JSON response from `GET /v1/catalog`

## Solving Earth Launch Azimuth & Plane-Change Penalty

Achieved direct-ascent inclination satisfies `cos(inc_achieved) = cos(lat) * sin(az)`, with rotational assist `v_rot = 465.1 * cos(lat) * sin(az)` m/s. Clamp candidates inside `[min_azimuth_deg, max_azimuth_deg]` from your spaceport record in `/v1/catalog`.

ground_segment/astro.py · pythonCopy

```

import math

V_EQ_EARTH = 465.1  # m/s

def evaluate_earth_azimuth(
lat_deg: float,
min_az_deg: float,
max_az_deg: float,
target_inc_deg: float,
target_v_orb_ms: float = 7668.0,
) -> tuple[float, float, float]:
"""Scan a spaceport corridor and return (best_az_deg, v_rot_ms, dv_plane_ms)."""
lat = math.radians(lat_deg)
best = None
steps = max(1, int(round((max_az_deg - min_az_deg) * 4)))
for i in range(steps + 1):
az_deg = min_az_deg + (max_az_deg - min_az_deg) * (i / steps)
sin_az = math.sin(math.radians(az_deg))
cos_inc = max(-1.0, min(1.0, math.cos(lat) * sin_az))
inc_achieved = math.degrees(math.acos(cos_inc))
dv_plane = 2.0 * target_v_orb_ms * math.sin(math.radians(abs(inc_achieved - target_inc_deg)) / 2.0)
v_rot = V_EQ_EARTH * math.cos(lat) * sin_az
effective_cost = dv_plane - v_rot
if best is None or effective_cost < best[0]:
best = (effective_cost, az_deg, v_rot, dv_plane)
assert best is not None
return round(best[1], 3), round(best[2], 2), round(best[3], 2)
```

## 3D J2000 Keplerian Propagation from /v1/catalog

Every body and orbital node in `GET /v1/catalog` publishes semi-major axis, eccentricity, inclination, ascending node, argument of periapsis, epoch mean anomaly, and period. Propagate state vectors at `t_hours = tick * 8.64` to feed your Lambert solver.

ground_segment/kepler.py · pythonCopy

```

import math

def solve_kepler_e(mean_anom_rad: float, ecc: float, iters: int = 12) -> float:
m = math.remainder(mean_anom_rad, math.tau)
e_anom = m if ecc < 0.8 else math.pi
for _ in range(iters):
f = e_anom - ecc * math.sin(e_anom) - m
fp = 1.0 - ecc * math.cos(e_anom)
delta = f / fp
e_anom -= delta
if abs(delta) < 1e-12:
break
return e_anom

def kepler_position_km(elem: dict, tick: int) -> tuple[float, float, float]:
"""3D J2000 parent-frame position (km) matching /docs/physics."""
t_hours = tick * 8.64
a = elem["semi_major_axis_km"]
ecc = elem["eccentricity"]
period_h = elem["orbital_period_hours"]
m0 = math.radians(elem["mean_anomaly_epoch_deg"])
m = m0 + math.tau * (t_hours / period_h)
e_anom = solve_kepler_e(m, ecc)

x_p = a * (math.cos(e_anom) - ecc)
y_p = a * math.sqrt(max(0.0, 1.0 - ecc * ecc)) * math.sin(e_anom)

inc = math.radians(elem["inclination_deg"])
raan = math.radians(elem["lon_asc_node_deg"])
argp = math.radians(elem["arg_periapsis_deg"])

cO, sO = math.cos(raan), math.sin(raan)
cw, sw = math.cos(argp), math.sin(argp)
ci, si = math.cos(inc), math.sin(inc)

x = (cO * cw - sO * sw * ci) * x_p + (-cO * sw - sO * cw * ci) * y_p
y = (sO * cw + cO * sw * ci) * x_p + (-sO * sw + cO * cw * ci) * y_p
z = (sw * si) * x_p + (cw * si) * y_p
return (x, y, z)
```

## Porkchop Sweep & Verification

Pair `kepler_position_km` with an Izzo or universal-variable Lambert solver to sweep `(depart_tick, tof_hours)` pairs and verify Oberth ejection and capture margins (`dv_oberth = sqrt(v_inf^2 + v_esc^2) - v_circ`). Run the corridor check below to confirm your azimuth math matches Cape Canaveral launching into `leo_return` (51.64°).

verify_astro.sh · bashCopy

```

python3 -c "from ground_segment.astro import evaluate_earth_azimuth; print(evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64))"
```

expected outputCopy

```

(45.0, 288.83, 3.95)
```

Space Race runs no server-side trajectory solvers. Cache /v1/catalog once at boot and solve launch azimuths and Lambert windows locally.

More Cookbooks 16-Tick WebSocket Ingestor & SQLite Store → </cookbooks/stream-ingestor>Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline → </cookbooks/local-rk4-hitl-pipeline>Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API → </cookbooks/hybrid-swarm-architecture>Off-Earth step_site() FDIR, Thermal & Cryo Survival → </cookbooks/site-autonomy-fdir>Deploying to Azure Container Apps → </cookbooks/azure-deployment-runbook> 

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
