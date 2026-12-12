"""Launch azimuth for the home spaceport (ascent line).

`evaluate_earth_azimuth` is copied verbatim from the official cookbook
spacerace-docs/cookbooks__astrodynamics-workbench.md (ground_segment/astro.py).

Usage:
    python tools/astro.py                 # self-check + Hanle table (text)
    python tools/astro.py --json          # same, one JSON line
    python tools/astro.py --lat 32.779 --min-az 50 --max-az 165
Exit 0 only if the cookbook self-check passes.
"""
import json
import math
import sys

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

# ---- end of verbatim cookbook code ----

SELF_CHECK_IN = (28.57, 35.0, 120.0, 51.64)
SELF_CHECK_OUT = (45.0, 288.83, 3.95)

# Hanle High-Altitude Spaceport (earth_ladakh), ops/catalog.json earth_spaceports[]
HOME = {"spaceport_id": "earth_esrange", "lat_deg": 67.893, "min_az_deg": -15.0, "max_az_deg": 95.0,
        "elevation_m": 330.0}

# Earth orbital shells, PHYSICS_SPEC.md section 2 (altitude km, inclination deg)
SHELLS = [("leo_equatorial", 400.0, 2.5), ("leo_return", 400.0, 51.64),
          ("leo_freeflyer", 560.0, 28.5), ("sso_polar", 620.0, 97.6)]


def achieved_inclination(lat_deg, az_deg):
    c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def table(lat_deg, min_az, max_az):
    rows = []
    for node, alt_km, inc in SHELLS:
        az, vrot, dvp = evaluate_earth_azimuth(lat_deg, min_az, max_az, inc)
        rows.append({"node": node, "alt_km": alt_km, "inc_deg": inc, "launch_azimuth_deg": az,
                     "v_rot_ms": vrot, "dv_plane_ms": dvp,
                     "inc_achieved_deg": round(achieved_inclination(lat_deg, az), 3)})
    return rows


def main(argv):
    lat, lo, hi = HOME["lat_deg"], HOME["min_az_deg"], HOME["max_az_deg"]
    as_json = "--json" in argv
    for flag in ("--lat", "--min-az", "--max-az"):
        if flag in argv:
            v = float(argv[argv.index(flag) + 1])
            if flag == "--lat":
                lat = v
            elif flag == "--min-az":
                lo = v
            else:
                hi = v
    got = evaluate_earth_azimuth(*SELF_CHECK_IN)
    ok = got == SELF_CHECK_OUT
    rows = table(lat, lo, hi)
    best = min(rows, key=lambda r: r["dv_plane_ms"])
    out = {"self_check": {"input": list(SELF_CHECK_IN), "got": list(got), "expected": list(SELF_CHECK_OUT),
                          "pass": ok},
           "site": {"lat_deg": lat, "min_az_deg": lo, "max_az_deg": hi}, "shells": rows,
           "first_target": best["node"], "first_target_azimuth_deg": best["launch_azimuth_deg"]}
    if as_json:
        print(json.dumps(out))
    else:
        print(f"self-check evaluate_earth_azimuth{SELF_CHECK_IN} = {got} expected {SELF_CHECK_OUT} -> "
              f"{'PASS' if ok else 'FAIL'}")
        print(f"site lat {lat} corridor {lo}-{hi}")
        print(f"{'node':<16}{'inc':>7}{'az':>9}{'v_rot':>9}{'dv_plane':>10}{'inc_ach':>9}")
        for r in rows:
            print(f"{r['node']:<16}{r['inc_deg']:>7}{r['launch_azimuth_deg']:>9}{r['v_rot_ms']:>9}"
                  f"{r['dv_plane_ms']:>10}{r['inc_achieved_deg']:>9}")
        print(f"first target (min dv_plane): {best['node']} az {best['launch_azimuth_deg']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
