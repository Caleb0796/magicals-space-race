"""Fly an ascent program in the launch lab simulator at the Hanle configuration (local, $0).

Usage: python tools/lab_check.py <file> [--seeds N] [--payloads 0,13.5,17.71] [--corrupt 0.05] [--alt-offset 3450]
stdout: one JSON line; exit 0 iff every run reaches orbit with zero return-dict violations and
throttle 0 appears only at/after SECO.

The simulator is the lab's sim/physics.py (read-only, imported from $REF/launch-lab; no files are
written there). Program loading and return checks use tools/vm_shim.py. This is NOT the twin line's
official 50-seed scan; it is the ascent line's quick check.
Config (CONTRACT.md live facts): lat 32.779, elevation 3450 m, live wind shear 6.04 m/s, az 132.5,
target_alt_m 400 km (leo_return), fairing 1.615 t, max_q 54,000 Pa. Payload 17.71 t = 13.5 t cargo
+ the 4.21 t of blueprint dry mass the stage and fairing dries do not explain (worst case).
--corrupt p: each step, with probability p, deletes v_radial_ms or sets r_m NaN before step() sees it
(tests bad-frame hold in the loop; the simulator still flies the true state).
--alt-offset m: add m to the alt_m the program sees (models a server that measures alt_m from sea level).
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

HANLE = dict(lat_deg=32.779, az_deg=132.5, elev_m=3450.0, live_shear=6.04, target_alt_m=400000.0)
FAIRING_T = 1.615
MAX_Q_PA = 54000.0


class Wrapped:
    def __init__(self, fn, corrupt, seed, alt_offset=0.0):
        self.fn = fn
        self.alt_offset = alt_offset
        self.corrupt = corrupt
        self.rng = random.Random(seed)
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
        return out


def fly(src, payload, seed, corrupt=0.0, alt_offset=0.0):
    fn = vm_shim.load(src, "step")
    counter = vm_shim.OpCounter(fn)
    w = Wrapped(counter, corrupt, 1000 + (seed or 0), alt_offset)
    o = ph.Opts(**HANLE)
    veh = ph.starter_lifter(payload_t=payload, fairing_mass_t=FAIRING_T, max_q_pa=MAX_Q_PA)
    res = ph.fly_ascent(w, veh, ph.draw_disp(seed), o)
    sep = res.get("sep") or {}
    return {"payload_t": payload, "seed": seed, "outcome": res["outcome"], "reason": res["reason"],
            "peri_km": round(res["peri"] / 1000, 1), "apo_km": round(res["apo"] / 1000, 1),
            "ecc": round(res["e"], 4), "t_end_s": res["t_end"], "s2_fuel_t": round(res["s2_fuel"], 2),
            "peak_q_kpa": round(res["peak_q"] / 1000, 2), "peak_g": round(res["peak_g"], 2),
            "sep_t_s": sep.get("t"), "sep_alt_km": round(sep["alt"] / 1000, 1) if sep else None,
            "events": res["events"], "violations": w.viol[:5], "zero_before_seco": w.zero_before_seco[:5],
            "ops_max": max(counter.per_step) if counter.per_step else 0, "corrupted_frames": w.ncorrupt}


def good(r):
    return r["outcome"] == "orbit" and not r["violations"] and not r["zero_before_seco"]


def main(argv):
    path = argv[0]
    nseeds = int(argv[argv.index("--seeds") + 1]) if "--seeds" in argv else 20
    payloads = [float(x) for x in argv[argv.index("--payloads") + 1].split(",")] if "--payloads" in argv \
        else [0.0, 13.5, 17.71]
    corrupt = float(argv[argv.index("--corrupt") + 1]) if "--corrupt" in argv else 0.0
    alt_off = float(argv[argv.index("--alt-offset") + 1]) if "--alt-offset" in argv else 0.0
    raw = open(path, "rb").read()
    src = raw.decode("utf-8")
    runs = []
    for p in payloads:
        runs.append(fly(src, p, None, corrupt, alt_off))
        for s in range(1, nseeds + 1):
            runs.append(fly(src, p, s, corrupt, alt_off))
    summary = {}
    for p in payloads:
        rs = [r for r in runs if r["payload_t"] == p]
        nom = [r for r in rs if r["seed"] is None][0]
        summary[str(p)] = {
            "nominal": {k: nom[k] for k in ("outcome", "peri_km", "apo_km", "ecc", "t_end_s", "s2_fuel_t",
                                             "peak_q_kpa", "peak_g", "sep_t_s", "sep_alt_km", "ops_max")},
            "pass": "%d/%d" % (sum(good(r) for r in rs), len(rs)),
            "peri_km_range": [min(r["peri_km"] for r in rs), max(r["peri_km"] for r in rs)],
            "apo_km_range": [min(r["apo_km"] for r in rs), max(r["apo_km"] for r in rs)],
            "peak_q_kpa_max": max(r["peak_q_kpa"] for r in rs), "peak_g_max": max(r["peak_g"] for r in rs),
            "s2_fuel_t_min": min(r["s2_fuel_t"] for r in rs), "ops_max": max(r["ops_max"] for r in rs),
        }
    failures = [r for r in runs if not good(r)]
    out = {"ok": not failures, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "config": HANLE,
           "fairing_t": FAIRING_T, "seeds": "nominal + 1..%d (random.Random(seed), lab draw_disp)" % nseeds,
           "corrupt": corrupt, "alt_offset_m": alt_off, "summary": summary, "failures": failures[:5]}
    print(json.dumps(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
