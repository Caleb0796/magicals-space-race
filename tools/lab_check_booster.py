"""Fly a booster_landing program in the launch-lab simulator at the Esrange configuration (local, $0).

Usage: python tools/lab_check_booster.py <booster.py> [--seeds 24] [--fuel-fractions 0.09,0.11]
           [--ascent flight_sw/esrange_ascent_v1.py --sep-fuels 3,45,50,55 --payload 0 --shear 12.89]
stdout: one JSON line per cell; exit 0 iff every standalone cell at the first fuel fraction passes
under the "design" A_ref reading (the other cells are reported, not gated).

Two experiments:
 1. standalone stand (what POST /v1/company/test-stand/flight phase booster_landing flies):
    SKILL_live start state 62 km alt, 95 km downrange, v_r +380, v_t = v_rot + 1550, with
    v_rot = 465.1 cos(67.893) sin(-15) = -45.3 m/s, elevation 330 m, fuel = 410 t * fuel_fraction
    (server default 0.09, min 3 t).
 2. end-to-end (what a live launch flies): the ascent program is flown first; the booster program
    starts from the lab's real stage_sep state. --sep-fuels patches the line `sep_fuel_t = 3.0`
    of the ascent source IN MEMORY ONLY (the file on disk is not changed) to show what Stage-1
    reserve recovery needs. S2 plane-change margin for sso_polar is reported from
    lab_check_esrange.margins (positive = enough S2 fuel left for dv_plane).
Readings swept (unknown server choices, site-review/launch-lab/ASSUMPTIONS.md #18):
    aref_reading design (A_ref from 410 t -> 24.95 m^2) | fuel (A_ref from fuel at sep -> ~7-9 m^2)
    thrust_telem vacuum | derated (what single_engine_thrust_kn reports)
Return dicts are checked with tools/vm_shim.check_return(phase "booster_landing").
Simulator: $REF/launch-lab/sim/physics.py, imported read-only; nothing is written there.
"""
import json
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vm_shim  # noqa: E402
import lab_check_esrange as lce  # noqa: E402

ph = lce.ph
LAT = lce.LAT
ELEV = lce.ELEV
AZ = -15.0
STAGE = ph.starter_lifter()["stages"][0]


def arg(argv, name, default):
    return argv[argv.index(name) + 1] if name in argv else default


class BWrap:
    def __init__(self, fn):
        self.fn = fn
        self.viol = []

    def __call__(self, telem, mem):
        out = self.fn(telem, mem)
        for v in vm_shim.check_return(out, "booster_landing", telem.get("engine_count")):
            self.viol.append("t=%.1f %s" % (telem["t"], v))
        return out


def fly_b(bsrc, sep, seed, aref, thr_tel):
    w = BWrap(vm_shim.load(bsrc, "step"))
    r = ph.fly_booster(w, STAGE, sep, ph.draw_disp(seed),
                       ph.BOpts(aref_reading=aref, elev_m=ELEV, thrust_telem=thr_tel))
    return r, w.viol


def summarize(rows):
    n = len(rows)
    ok = [r for r in rows if r["ok"]]
    fails = {}
    for r in rows:
        if not r["ok"]:
            fails[r["why"]] = fails.get(r["why"], 0) + 1
    def mx(k, src):
        v = [r[k] for r in src if r.get(k) is not None]
        return round(max(v), 2) if v else None
    def mn(k, src):
        v = [r[k] for r in src if r.get(k) is not None]
        return round(min(v), 2) if v else None
    return {"pass": "%d/%d" % (len(ok), n), "peak_q_kpa_max": mx("q", rows), "peak_g_max": mx("g", rows),
            "touchdown_max_ms": mx("td", ok), "fuel_left_min_t": mn("fl", ok),
            "downrange_km": [mn("dr", ok), mx("dr", ok)], "fails": fails}


def row(r, viol):
    ok = r["outcome"] == "landed" and not viol
    return {"ok": ok, "why": r["outcome"] if r["outcome"] != "landed" else ("viol" if viol else ""),
            "q": r["peak_q"] / 1000.0, "g": r["peak_g"], "td": r.get("touchdown"),
            "fl": r.get("fuel_left"), "dr": (r.get("downrange") or 0.0) / 1000.0}


def main(argv):
    bsrc = open(argv[0]).read()
    nseeds = int(arg(argv, "--seeds", "24"))
    seeds = [None] + list(range(1, nseeds + 1))
    ffs = [float(x) for x in arg(argv, "--fuel-fractions", "0.09,0.11,0.13").split(",")]
    gate_ok = True
    for ff in ffs:
        sep = ph.stand_start_state(STAGE, ff, lat_deg=LAT, az_deg=AZ)
        sep["fuel_t"] = max(3.0, sep["fuel_t"])
        for aref in ("design", "fuel"):
            for tt in ("vacuum", "derated"):
                rows = [row(*fly_b(bsrc, dict(sep), s, aref, tt)) for s in seeds]
                sm = summarize(rows)
                if ff == ffs[0] and aref == "design" and not all(r["ok"] for r in rows):
                    gate_ok = False
                print(json.dumps(dict({"exp": "standalone", "fuel_fraction": ff,
                                       "fuel_t": round(sep["fuel_t"], 1), "aref": aref, "thrust_telem": tt}, **sm)))
    if "--ascent" in argv:
        asrc0 = open(arg(argv, "--ascent", "")).read()
        payload = float(arg(argv, "--payload", "0"))
        shear = float(arg(argv, "--shear", "12.89"))
        tgt = dict(lce.TARGETS["sso_polar"])
        for sf in [float(x) for x in arg(argv, "--sep-fuels", "3,45,50,55").split(",")]:
            needle = "sep_fuel_t = 3.0"
            if needle not in asrc0:
                print(json.dumps({"exp": "e2e", "error": "ascent source has no line 'sep_fuel_t = 3.0'"}))
                break
            asrc = asrc0.replace(needle, "sep_fuel_t = %.1f" % sf)
            asc = []
            for s in seeds:
                o = ph.Opts(lat_deg=LAT, az_deg=tgt["az_deg"], elev_m=ELEV, live_shear=shear,
                            target_alt_m=tgt["target_alt_m"])
                payload_lab = payload + lce.HIDDEN_DRY_T
                veh = ph.starter_lifter(payload_t=payload_lab, fairing_mass_t=lce.FAIRING_T, max_q_pa=lce.MAX_Q_PA)
                a = ph.fly_ascent(vm_shim.load(asrc, "step"), veh, ph.draw_disp(s), o)
                mg = lce.margins(a, veh, payload_lab, tgt)
                asc.append((s, a, mg))
            for aref in ("design", "fuel"):
                for tt in ("vacuum", "derated"):
                    rows = []
                    for s, a, mg in asc:
                        orbit_ok = a["outcome"] == "orbit" and mg["margin_plane_ms"] > 0.0
                        if a.get("sep") is None or not orbit_ok:
                            rows.append({"ok": False, "why": "ascent:" + a["outcome"] + ("" if orbit_ok else "/margin"),
                                         "q": 0.0, "g": 0.0})
                            continue
                        rows.append(row(*fly_b(bsrc, dict(a["sep"]), s, aref, tt)))
                    sm = summarize(rows)
                    s0 = asc[0][1].get("sep") or {}
                    print(json.dumps(dict({"exp": "e2e", "sep_fuel_t": sf, "payload_t": payload, "shear": shear,
                                           "aref": aref, "thrust_telem": tt,
                                           "orbit": "%d/%d" % (sum(1 for _, a, _m in asc if a["outcome"] == "orbit"), len(asc)),
                                           "plane_margin_min_ms": min(m["margin_plane_ms"] for _, _a, m in asc),
                                           "sep_nominal": {"alt_km": round(s0.get("alt", 0) / 1000, 1),
                                                           "vr": round(s0.get("vr", 0)), "vt": round(s0.get("vt", 0)),
                                                           "fuel_t": round(s0.get("fuel_t", 0), 1)}}, **sm)))
    return 0 if gate_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
