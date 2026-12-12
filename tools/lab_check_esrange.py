"""Fly an ascent program in the launch-lab simulator at the Esrange configuration (local, $0).

Usage: python tools/lab_check_esrange.py <file> [--target sso_polar|leo_return] [--seeds 24]
           [--payloads 0,8,10.5,13.5] [--shear 34.79 | --shears 0,15,34.79] [--hidden-dry 4.21]
           [--max-q 52000] [--auto-seco] [--corrupt 0.05] [--alt-offset 330] [--az -14.9]
stdout: one JSON line; exit 0 iff every run reaches orbit with zero return-dict violations, throttle 0
only at/after the program's own SECO latch, and (sso_polar only) a positive plane-change dv margin.

Simulator: the lab's sim/physics.py (read-only, imported from $REF/launch-lab; nothing is written there).
Program loading and return checks: tools/vm_shim.py. This is a quick local check, not a server stand.

Config (team-MagicalS facts, ops/live/whoami.json + ops/live/SKILL_live.md):
  earth_esrange lat 67.893, elevation 330 m, azimuth corridor -15..95.
  sso_polar  : az -15 (v_rot = 465.1 cos(lat) sin(az) = -45.3 m/s), target_alt_m 620 km, inc 97.6.
  leo_return : az 90 (v_rot = +175.0 m/s; best corridor az for 51.64 deg), target_alt_m 400 km.
  Live wind shear: newest telemetry_pulse home_weather.wind_shear_ms from the local mirror PG
  (localhost:55433 spacerace_magicals, read-only SELECT); --shear / --shears override it.
  max_q: blueprint 54,000 Pa, live SKILL 4.1 faired default 52,000 Pa -> the lower, 52,000.
  hidden dry mass: the server's stand starts at mass_t = 520 + blueprint dry_mass_t 47.443 t
  (SZX ops/first_flight/stand_nominal_resp.json, payload 0: mass_t 567.443 at T+0; S2 mass at SECO
  39.705 = 9.989 S2 dry + 4.21 + 25.504 t fuel left), so the 4.21 t the stage and fairing dries do not
  explain rides on the upper stage to orbit. The lab models it as extra payload: lab payload =
  payload_mass_t + 4.21 (--hidden-dry 0 turns it off).
Plane-change margin (per run, after SECO): dv_avail = Isp_vac(S2) * g0 * ln((m_s + fuel) / m_s),
  m_s = S2 dry + hidden + payload (+ fairing if still attached); dv_plane = 2 v_orb sin(d_inc / 2) with
  v_orb = circular speed at the achieved periapsis (conservative, highest plausible v_orb);
  dv_raise = Hohmann from a circle at the achieved mean altitude to the shell altitude (only counted in
  margin_all_ms, in case the server also charges the climb to the shell).
--auto-seco: emulate SKILL 4.1 auto-SECO (orbit envelope met for 4 consecutive thrusting steps ->
  throttle 0 forced) on top of the program; reports both behaviours when combined with a normal run.
--corrupt p: each step, with probability p, deletes v_radial_ms or sets r_m NaN before step() sees it.
"""
import hashlib
import json
import math
import os
import random
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vm_shim  # noqa: E402

REF = os.environ.get("REF", "/Users/calebwei/Desktop/anthropic hackthon/site-review")
sys.path.insert(0, os.path.join(REF, "launch-lab"))
from sim import physics as ph  # noqa: E402

LAT = 67.893
ELEV = 330.0
TARGETS = {
    "sso_polar": dict(az_deg=-15.0, target_alt_m=620000.0, inc_deg=97.6),
    "leo_return": dict(az_deg=90.0, target_alt_m=400000.0, inc_deg=51.64),
}
FAIRING_T = 1.615
MAX_Q_PA = 52000.0
HIDDEN_DRY_T = 4.21
PSQL = "/opt/homebrew/Cellar/postgresql@17/17.11_1/bin/psql"
SHEAR_SQL = ("select packet->'data'->'home_weather' from stream_packets where kind='telemetry_pulse' "
             "order by seq desc limit 1")


def live_shear():
    """Newest home_weather from the local mirror PG (read-only). Returns (shear, weather) or (None, err)."""
    try:
        p = subprocess.run([PSQL, "-h", "localhost", "-p", "55433", "-U", "match", "-d", "spacerace_magicals",
                            "-Atc", SHEAR_SQL], capture_output=True, text=True, timeout=10)
        w = json.loads(p.stdout.strip())
        return float(w["wind_shear_ms"]), w
    except Exception as ex:  # noqa: BLE001
        return None, repr(ex)[:200]


def inc_achieved(az_deg):
    c = math.cos(math.radians(LAT)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


class Wrapped:
    def __init__(self, fn, corrupt, seed, alt_offset=0.0, auto_seco=False, target_alt=620000.0):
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
    """dv available from S2 fuel left after SECO vs the plane change (and the climb to the shell)."""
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


def good(r, need_margin):
    ok = r["outcome"] == "orbit" and not r["violations"] and not r["zero_before_seco"]
    if need_margin:
        ok = ok and r["margin_plane_ms"] > 0.0
    return ok


def arg(argv, name, default):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv):
    path = argv[0]
    tname = arg(argv, "--target", "sso_polar")
    tgt = dict(TARGETS[tname])
    if "--az" in argv:
        tgt["az_deg"] = float(arg(argv, "--az", "0"))
    nseeds = int(arg(argv, "--seeds", "24"))
    payloads = [float(x) for x in arg(argv, "--payloads", "0,8,10.5,13.5").split(",")]
    weather = None
    if "--shears" in argv:
        shears = [float(x) for x in arg(argv, "--shears", "").split(",")]
    elif "--shear" in argv:
        shears = [float(arg(argv, "--shear", "0"))]
    else:
        s, weather = live_shear()
        if s is None:
            print(json.dumps({"ok": False, "error": "no live shear from PG; pass --shear", "detail": weather}))
            return 2
        shears = [round(s, 2)]
    cfg = {"tgt": tgt, "corrupt": float(arg(argv, "--corrupt", "0")), "alt_offset": float(arg(argv, "--alt-offset", "0")),
           "auto_seco": "--auto-seco" in argv, "hidden": float(arg(argv, "--hidden-dry", str(HIDDEN_DRY_T))),
           "max_q": float(arg(argv, "--max-q", str(MAX_Q_PA)))}
    need_margin = tname == "sso_polar"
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
                                                 "dv_avail_ms", "dv_plane_ms", "margin_plane_ms", "margin_all_ms",
                                                 "peak_q_kpa", "peak_g", "sep_t_s", "sep_alt_km", "ops_max")},
                "pass": "%d/%d" % (sum(good(r, need_margin) for r in rs), len(rs)),
                "orbit": "%d/%d" % (len(orb), len(rs)),
                "peri_km_range": [min(r["peri_km"] for r in rs), max(r["peri_km"] for r in rs)],
                "apo_km_range": [min(r["apo_km"] for r in rs), max(r["apo_km"] for r in rs)],
                "peak_q_kpa_max": max(r["peak_q_kpa"] for r in rs),
                "peak_qalpha_kpa_max": max(r["peak_qalpha_kpa"] for r in rs),
                "peak_g_max": max(r["peak_g"] for r in rs),
                "s2_fuel_t_min": min(r["s2_fuel_t"] for r in rs),
                "margin_plane_ms_min": min(r["margin_plane_ms"] for r in rs),
                "margin_all_ms_min": min(r["margin_all_ms"] for r in rs),
                "ops_max": max(r["ops_max"] for r in rs),
            }
    failures = [r for r in runs if not good(r, need_margin)]
    total_pass = sum(good(r, need_margin) for r in runs)
    out = {"ok": not failures, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "target": tname,
           "config": {"lat_deg": LAT, "elev_m": ELEV, "az_deg": tgt["az_deg"], "target_alt_m": tgt["target_alt_m"],
                      "inc_target_deg": tgt["inc_deg"], "inc_achieved_deg": round(inc_achieved(tgt["az_deg"]), 3),
                      "v_rot_ms": round(ph.v_rot_of(LAT, tgt["az_deg"]), 2), "shears": shears,
                      "live_weather": weather, "max_q_pa": cfg["max_q"], "fairing_t": FAIRING_T,
                      "hidden_dry_t": cfg["hidden"], "auto_seco": cfg["auto_seco"]},
           "seeds": "nominal + 1..%d (random.Random(seed), lab draw_disp)" % nseeds,
           "corrupt": cfg["corrupt"], "alt_offset_m": cfg["alt_offset"], "pass_total": "%d/%d" % (total_pass, len(runs)),
           "summary": summary, "failures": failures[:5]}
    print(json.dumps(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
