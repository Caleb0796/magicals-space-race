"""Fly an ascent program in the launch-lab simulator at the Tenerife configuration, any target node (local, $0).

Multi-destination copy of tools/lab_check_tenerife.py (2026-12-12): adds --target <node> (leo_freeflyer |
leo_return), --target-alt-km, --inc; --az still overrides. The margin rule climbs to the chosen node's
altitude and pays the plane change to the chosen node's inclination. Physics and pass rule unchanged.
  leo_return : az 44.75 (tools/astro.py --lat 28.3 --min-az 20 --max-az 195: inc_achieved 51.693,
               v_rot 288.3 m/s, dv_plane 7.15 m/s), 400 km, inc 51.64.

Usage: python tools/lab_check_tenerife_multi.py <file> [--target leo_return] [--target-alt-km 400] [--az 44.75]
           [--inc 51.64] [--seeds 24] [--payloads 0,8,10.5,13.5]
           [--shears 0,15,30,45,60 | --shear 30] [--hidden-dry 4.21] [--max-q 52000] [--auto-seco]
           [--corrupt 0.05] [--alt-offset 2390] [--az 86.5] [--target-alt 560000]
stdout: one JSON line; exit 0 iff every run reaches orbit with zero return-dict violations, throttle 0
only at/after the program's own SECO latch, and a positive dv margin after paying the plane change AND
the Hohmann climb from the insertion orbit to the 560 km shell (margin_all_ms > 0).

Copied from tools/lab_check_esrange.py (same simulator, same calibration); only the site config, the
default shear sweep and the margin rule differ.
Simulator: the lab's sim/physics.py (read-only, imported from $REF/launch-lab; nothing is written there).
Program loading and return checks: tools/vm_shim.py. This is a quick local check, not a server stand.

Config (ops/live/catalog.json earth_spaceports + ops/live/SKILL_live.md):
  earth_tenerife lat 28.3, elevation 2,390 m, azimuth corridor 20..195.
  leo_freeflyer : az 86.5 (tools/astro.py --lat 28.3 --min-az 20 --max-az 195: inc_achieved 28.498,
                  v_rot = 465.1 cos(lat) sin(az) = 408.75 m/s, dv_plane 0.29 m/s), target_alt_m 560 km,
                  inc 28.5.
  Wind shear: no live Tenerife telemetry_pulse is available, so the default is a sweep 0,15,30,45,60 m/s
  (60 > 1.65 x 34.79, the largest scrub shear seen at Esrange). --shear / --shears override it.
  max_q: blueprint 54,000 Pa, live SKILL 4.1 faired default 52,000 Pa -> the lower, 52,000.
  hidden dry mass: 4.21 t of blueprint dry mass rides on S2 to orbit (calibrated against the SZX server
  nominal stand, see research/flight/esrange_ascent.md). Lab payload = payload_mass_t + 4.21.
Margin (per run, after SECO): dv_avail = Isp_vac(S2) * g0 * ln((m_s + fuel) / m_s),
  m_s = S2 dry + hidden + payload (+ fairing if still attached); dv_plane = 2 v_orb sin(d_inc / 2) with
  v_orb = circular speed at the achieved periapsis; dv_raise = Hohmann from a circle at the achieved mean
  altitude to 560 km. margin_all_ms = dv_avail - dv_plane - dv_raise must be > 0 for a pass.
--alt-offset 2390: feeds the program alt_m measured from sea level instead of from the pad (in case the
  server reports alt_m that way). The physics is unchanged; only the program's view of alt_m shifts.
--auto-seco: emulate SKILL 4.1 auto-SECO (orbit envelope met for 4 consecutive thrusting steps).
--corrupt p: each step, with probability p, deletes v_radial_ms or sets r_m NaN before step() sees it.
"""
import hashlib
import json
import math
import os
import random
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vm_shim  # noqa: E402

REF = os.environ.get("REF", "/Users/calebwei/Desktop/anthropic hackthon/site-review")
sys.path.insert(0, os.path.join(REF, "launch-lab"))
from sim import physics as ph  # noqa: E402

LAT = 28.3
ELEV = 2390.0
TARGETS = {
    "leo_freeflyer": dict(name="leo_freeflyer", az_deg=86.5, target_alt_m=560000.0, inc_deg=28.5),
    "leo_return": dict(name="leo_return", az_deg=44.75, target_alt_m=400000.0, inc_deg=51.64),
}
TARGET = TARGETS["leo_freeflyer"]
FAIRING_T = 1.615
MAX_Q_PA = 52000.0
HIDDEN_DRY_T = 4.21
DEFAULT_SHEARS = "0,15,30,45,60"


def inc_achieved(az_deg):
    c = math.cos(math.radians(LAT)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


class Wrapped:
    def __init__(self, fn, corrupt, seed, alt_offset=0.0, auto_seco=False, target_alt=560000.0):
        self.fn = fn
        self.alt_offset = alt_offset
        self.corrupt = corrupt
        self.rng = random.Random(seed)
        self.auto_seco = auto_seco
        self.tgt = max(target_alt, ph.ATM_TOP + 35000.0)
        self.settled = 0
        self.auto_fired = None
        self.viol = []
        self.zero_before_seco = []
        self.ncorrupt = 0
        self.seco_t = None

    def __call__(self, telem, mem):
        t = dict(telem)
        t["alt_m"] = t["alt_m"] + self.alt_offset
        if self.corrupt > 0 and self.rng.random() < self.corrupt:
            self.ncorrupt += 1
            if self.rng.random() < 0.5:
                t.pop("v_radial_ms", None)
            else:
                t["r_m"] = float("nan")
        out = self.fn(t, mem)
        for v in vm_shim.check_return(out, "ascent", telem.get("engine_count")):
            self.viol.append("t=%.1f %s" % (telem["t"], v))
        if isinstance(out, dict) and out.get("throttle") == 0.0:
            if mem.get("seco", 0) != 1:
                self.zero_before_seco.append(telem["t"])
            elif self.seco_t is None:
                self.seco_t = telem["t"]
        if self.auto_seco and isinstance(out, dict) and out.get("throttle", 0.0) > 0.0:
            apo, peri, e = ph.apsides(telem["r_m"], telem["v_radial_ms"], telem["v_tangential_ms"])
            if peri >= ph.ATM_TOP + 35000.0 and e < 0.22 and apo < 4 * self.tgt:
                self.settled += 1
            else:
                self.settled = 0
            if self.settled >= 4:
                self.auto_fired = telem["t"]
                out = dict(out, throttle=0.0)
                mem["seco"] = 1
        return out


def margins(res, veh, payload_lab, tgt):
    """dv available from S2 fuel left after SECO vs the plane change and the climb to the shell."""
    s2 = veh["stages"][1]
    fuel = res["s2_fuel"]
    fair_on = not any("fairing jettison" in e for e in res["events"])
    m_s = s2["dry_t"] + payload_lab + (FAIRING_T if fair_on else 0.0)
    isp = s2["isp_vac"]
    dv_avail = isp * ph.G0 * math.log((m_s + fuel) / m_s) if fuel > 0 else 0.0
    peri, apo = res["peri"], res["apo"]
    v_orb = math.sqrt(ph.MU / (ph.R_E + max(peri, 0.0)))
    d_inc = abs(inc_achieved(tgt["az_deg"]) - tgt["inc_deg"])
    dv_plane = 2.0 * v_orb * math.sin(math.radians(d_inc) / 2.0)
    r1 = ph.R_E + 0.5 * (max(peri, 0.0) + min(apo, 5e6))
    r2 = ph.R_E + tgt["target_alt_m"]
    a_t = 0.5 * (r1 + r2)
    dv_raise = abs(math.sqrt(ph.MU / r1) * (math.sqrt(r2 / a_t) - 1.0)) + \
        abs(math.sqrt(ph.MU / r2) * (1.0 - math.sqrt(r1 / a_t)))
    return {"dv_avail_ms": round(dv_avail, 1), "dv_plane_ms": round(dv_plane, 1),
            "dv_raise_ms": round(dv_raise, 1), "margin_plane_ms": round(dv_avail - dv_plane, 1),
            "margin_all_ms": round(dv_avail - dv_plane - dv_raise, 1), "fairing_on_at_seco": fair_on}


def fly(src, payload, seed, cfg):
    fn = vm_shim.load(src, "step")
    counter = vm_shim.OpCounter(fn)
    tgt = cfg["tgt"]
    w = Wrapped(counter, cfg["corrupt"], 1000 + (seed or 0), cfg["alt_offset"], cfg["auto_seco"],
                tgt["target_alt_m"])
    o = ph.Opts(lat_deg=LAT, az_deg=tgt["az_deg"], elev_m=ELEV, live_shear=cfg["shear"],
                target_alt_m=tgt["target_alt_m"])
    payload_lab = payload + cfg["hidden"]
    veh = ph.starter_lifter(payload_t=payload_lab, fairing_mass_t=FAIRING_T, max_q_pa=cfg["max_q"])
    res = ph.fly_ascent(w, veh, ph.draw_disp(seed), o)
    sep = res.get("sep") or {}
    out = {"payload_t": payload, "shear": cfg["shear"], "seed": seed, "outcome": res["outcome"],
           "reason": res["reason"], "peri_km": round(res["peri"] / 1000, 1), "apo_km": round(res["apo"] / 1000, 1),
           "ecc": round(res["e"], 4), "t_end_s": res["t_end"], "s2_fuel_t": round(res["s2_fuel"], 2),
           "peak_q_kpa": round(res["peak_q"] / 1000, 2), "peak_qalpha_kpa": round(res["peak_qalpha"] / 1000, 2),
           "peak_g": round(res["peak_g"], 2), "sep_t_s": sep.get("t"),
           "sep_alt_km": round(sep["alt"] / 1000, 1) if sep else None,
           "sep_fuel_t": round(sep["fuel_t"], 2) if sep else None,
           "events": res["events"], "violations": w.viol[:5], "zero_before_seco": w.zero_before_seco[:5],
           "auto_seco_t": w.auto_fired,
           "ops_max": max(counter.per_step) if counter.per_step else 0, "corrupted_frames": w.ncorrupt}
    out.update(margins(res, veh, payload_lab, tgt))
    return out


def good(r):
    return (r["outcome"] == "orbit" and not r["violations"] and not r["zero_before_seco"]
            and r["margin_all_ms"] > 0.0)


def arg(argv, name, default):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv):
    path = argv[0]
    tgt = dict(TARGETS[arg(argv, "--target", "leo_freeflyer")])
    if "--target-alt-km" in argv:
        tgt["target_alt_m"] = 1000.0 * float(arg(argv, "--target-alt-km", "560"))
    if "--inc" in argv:
        tgt["inc_deg"] = float(arg(argv, "--inc", "28.5"))
    if "--az" in argv:
        tgt["az_deg"] = float(arg(argv, "--az", str(tgt["az_deg"])))
    if "--target-alt" in argv:
        tgt["target_alt_m"] = float(arg(argv, "--target-alt", "560000"))
    nseeds = int(arg(argv, "--seeds", "24"))
    payloads = [float(x) for x in arg(argv, "--payloads", "0,8,10.5,13.5").split(",")]
    if "--shear" in argv:
        shears = [float(arg(argv, "--shear", "0"))]
    else:
        shears = [float(x) for x in arg(argv, "--shears", DEFAULT_SHEARS).split(",")]
    cfg = {"tgt": tgt, "corrupt": float(arg(argv, "--corrupt", "0")), "alt_offset": float(arg(argv, "--alt-offset", "0")),
           "auto_seco": "--auto-seco" in argv, "hidden": float(arg(argv, "--hidden-dry", str(HIDDEN_DRY_T))),
           "max_q": float(arg(argv, "--max-q", str(MAX_Q_PA)))}
    raw = open(path, "rb").read()
    src = raw.decode("utf-8")
    runs = []
    for sh in shears:
        cfg["shear"] = sh
        for p in payloads:
            runs.append(fly(src, p, None, cfg))
            for s in range(1, nseeds + 1):
                runs.append(fly(src, p, s, cfg))
    summary = {}
    for sh in shears:
        for p in payloads:
            rs = [r for r in runs if r["payload_t"] == p and r["shear"] == sh]
            nom = [r for r in rs if r["seed"] is None][0]
            orb = [r for r in rs if r["outcome"] == "orbit"]
            summary["shear%g/p%g" % (sh, p)] = {
                "nominal": {k: nom[k] for k in ("outcome", "peri_km", "apo_km", "ecc", "t_end_s", "s2_fuel_t",
                                                 "dv_avail_ms", "dv_plane_ms", "dv_raise_ms", "margin_plane_ms",
                                                 "margin_all_ms", "peak_q_kpa", "peak_g", "sep_t_s", "sep_alt_km",
                                                 "ops_max")},
                "pass": "%d/%d" % (sum(good(r) for r in rs), len(rs)),
                "orbit": "%d/%d" % (len(orb), len(rs)),
                "peri_km_range": [min(r["peri_km"] for r in rs), max(r["peri_km"] for r in rs)],
                "apo_km_range": [min(r["apo_km"] for r in rs), max(r["apo_km"] for r in rs)],
                "peak_q_kpa_max": max(r["peak_q_kpa"] for r in rs),
                "peak_qalpha_kpa_max": max(r["peak_qalpha_kpa"] for r in rs),
                "peak_g_max": max(r["peak_g"] for r in rs),
                "s2_fuel_t_min": min(r["s2_fuel_t"] for r in rs),
                "margin_plane_ms_min": min(r["margin_plane_ms"] for r in rs),
                "margin_all_ms_min": min(r["margin_all_ms"] for r in rs),
                "auto_seco_fired": sum(1 for r in rs if r["auto_seco_t"] is not None),
                "ops_max": max(r["ops_max"] for r in rs),
            }
    failures = [r for r in runs if not good(r)]
    total_pass = sum(good(r) for r in runs)
    out = {"ok": not failures, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "target": tgt["name"],
           "config": {"lat_deg": LAT, "elev_m": ELEV, "az_deg": tgt["az_deg"], "target_alt_m": tgt["target_alt_m"],
                      "inc_target_deg": tgt["inc_deg"], "inc_achieved_deg": round(inc_achieved(tgt["az_deg"]), 3),
                      "v_rot_ms": round(ph.v_rot_of(LAT, tgt["az_deg"]), 2), "shears": shears,
                      "max_q_pa": cfg["max_q"], "fairing_t": FAIRING_T,
                      "hidden_dry_t": cfg["hidden"], "auto_seco": cfg["auto_seco"]},
           "seeds": "nominal + 1..%d (random.Random(seed), lab draw_disp)" % nseeds,
           "corrupt": cfg["corrupt"], "alt_offset_m": cfg["alt_offset"], "pass_total": "%d/%d" % (total_pass, len(runs)),
           "summary": summary, "failures": failures[:5]}
    print(json.dumps(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
