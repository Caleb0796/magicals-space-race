"""Behavior frames for an ascent step(telem, mem) program (plan section 8 frames, section 10 A9).

Usage: python tools/frames.py <file>
stdout: one JSON line {"ok", "file", "sha256", "cases": [{"name", "pass", "detail"}]}; exit 0 iff all pass.
Each case uses a fresh mem. Only the section 8 telemetry keys are used.
"""
import hashlib
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vm_shim  # noqa: E402

NAN = float("nan")

# "in orbit" frame (plan section 8): 200 km circular-ish, stage 2
ORBIT = {"r_m": 6571000.0, "v_radial_ms": 0.0, "v_tangential_ms": 7790.0, "body_mu_m3_s2": 3.986004418e14,
         "body_radius_m": 6371000.0, "alt_m": 200000.0, "target_alt_m": 400000.0, "stage_idx": 1,
         "mass_t": 30.0, "max_thrust_kn": 1160.0, "stage_fuel_t": 10.0}
# "burning" frame: same but sub-orbital
BURN = dict(ORBIT, v_tangential_ms=7000.0, v_radial_ms=300.0)


def s1_frame(fuel_t, alt_m=80000.0, fairing=True):
    # stage 1 near burnout, 80 km, climbing
    return {"r_m": 6371000.0 + alt_m, "v_radial_ms": 900.0, "v_tangential_ms": 2600.0,
            "body_mu_m3_s2": 3.986004418e14, "body_radius_m": 6371000.0, "alt_m": alt_m,
            "target_alt_m": 400000.0, "stage_idx": 0, "mass_t": 200.0, "max_thrust_kn": 8010.0,
            "stage_fuel_t": fuel_t, "dyn_pressure_pa": 800.0, "max_q_limit_pa": 54000.0,
            "fairing_attached": fairing, "engine_count": 9}


def without(frame, key):
    f = dict(frame)
    f.pop(key, None)
    return f


def thr_ok(t):
    return isinstance(t, (int, float)) and not isinstance(t, bool) and not math.isnan(t) and (
        t == 0.0 or 0.32 <= t <= 1.0)


class Run:
    def __init__(self, step):
        self.step = step
        self.mem = {}
        self.outs = []
        self.viol = []

    def feed(self, telem):
        out = self.step(dict(telem), self.mem)
        self.outs.append(out)
        for v in vm_shim.check_return(out, "ascent", telem.get("engine_count")):
            self.viol.append("frame %d: %s" % (len(self.outs), v))
        return out


def same_cmd(a, b):
    return a.get("throttle") == b.get("throttle") and a.get("pitch_deg") == b.get("pitch_deg")


def no_events(o):
    return "stage_sep" not in o and "fairing_jettison" not in o


def cases(step):
    res = []

    def add(name, ok, detail):
        res.append({"name": name, "pass": bool(ok), "detail": detail})

    # 1. orbit x2 -> second throttle exactly 0; then latched: burn frame and a NaN frame stay 0
    try:
        r = Run(step)
        o1, o2, o3, o4 = r.feed(ORBIT), r.feed(ORBIT), r.feed(BURN), r.feed(dict(BURN, r_m=NAN))
        add("orbit_x2_seco_then_latched",
            o1["throttle"] != 0.0 and o2["throttle"] == 0.0 and o3["throttle"] == 0.0 and o4["throttle"] == 0.0
            and not r.viol, [o1, o2, o3, o4, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_1_runtime_error", False, repr(ex)[:300])

    # 2. burn frame -> throttle >= 0.32
    try:
        r = Run(step)
        o = r.feed(BURN)
        add("burn_throttle_ge_0.32", o["throttle"] >= 0.32 and not r.viol, [o, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_2_runtime_error", False, repr(ex)[:300])

    # 3. burn, then two frames missing v_radial_ms -> hold last throttle and pitch, no sep/jettison
    try:
        r = Run(step)
        a, b, c = r.feed(BURN), r.feed(without(BURN, "v_radial_ms")), r.feed(without(BURN, "v_radial_ms"))
        add("burn_then_2_missing_vr_holds",
            same_cmd(a, b) and same_cmd(a, c) and b["throttle"] != 0.0 and no_events(b) and no_events(c)
            and not r.viol, [a, b, c, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_3_runtime_error", False, repr(ex)[:300])

    # 4. orbit, r_m NaN, orbit -> never 0 (bad frame resets the SECO count)
    try:
        r = Run(step)
        seq = [r.feed(ORBIT), r.feed(dict(ORBIT, r_m=NAN)), r.feed(ORBIT)]
        add("orbit_nan_orbit_no_zero", all(o["throttle"] != 0.0 for o in seq) and not r.viol, [seq, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_4_runtime_error", False, repr(ex)[:300])

    # 5. other critical keys bad, one at a time, after an orbit frame: never 0, count reset
    try:
        detail = []
        ok = True
        for key, val in (("v_tangential_ms", None), ("stage_idx", NAN), ("v_radial_ms", float("inf")),
                         ("r_m", -5.0), ("r_m", None)):
            r = Run(step)
            f = dict(ORBIT)
            if val is None and key != "r_m":
                f.pop(key)
            else:
                f[key] = val
            seq = [r.feed(ORBIT), r.feed(f), r.feed(ORBIT)]
            good = all(o["throttle"] != 0.0 for o in seq) and same_cmd(seq[0], seq[1]) and not r.viol
            ok = ok and good
            detail.append([key, repr(val), [o["throttle"] for o in seq], good])
        add("orbit_badkey_orbit_no_zero_and_hold", ok, detail)

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_5_runtime_error", False, repr(ex)[:300])

    # 6. empty first frame -> previous command is throttle 1, pitch 90
    try:
        r = Run(step)
        o = r.feed({})
        add("empty_first_frame_1_90", o.get("throttle") == 1.0 and o.get("pitch_deg") == 90.0 and no_events(o)
            and not r.viol, [o, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_6_runtime_error", False, repr(ex)[:300])

    # 7. burn frame then empty frame -> not 0, holds burn command
    try:
        r = Run(step)
        a, b = r.feed(BURN), r.feed({})
        add("burn_then_empty_holds", b["throttle"] != 0.0 and same_cmd(a, b) and no_events(b) and not r.viol,
            [a, b, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_7_runtime_error", False, repr(ex)[:300])

    # 8. stage-1 fuel 5 t -> 0 t: stage_sep sent at <= 3 t, and every good frame after until stage_idx changes
    try:
        r = Run(step)
        outs = [r.feed(s1_frame(x)) for x in (5.0, 4.0, 3.5, 3.0, 2.0, 1.0, 0.5, 0.0)]
        seps = [bool(o.get("stage_sep")) for o in outs]
        add("s1_fuel_5_to_0_stage_sep", seps == [False, False, False, True, True, True, True, True]
            and all(o["throttle"] >= 0.32 for o in outs) and not r.viol, [seps, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_8_runtime_error", False, repr(ex)[:300])

    # 9. stage_sep not resent on a bad frame; resumes on the next good frame
    try:
        r = Run(step)
        a, b, c = r.feed(s1_frame(2.0)), r.feed(dict(s1_frame(2.0), v_tangential_ms=NAN)), r.feed(s1_frame(1.5))
        add("bad_frame_no_sep_resend", a.get("stage_sep") is True and "stage_sep" not in b and c.get("stage_sep") is True
            and same_cmd(a, b) and not r.viol, [a, b, c, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_9_runtime_error", False, repr(ex)[:300])

    # 10. fairing jettison above 95 km with q < 50 Pa; not below; not when already off; not on bad frame
    try:
        r = Run(step)
        lo = r.feed(dict(s1_frame(50.0, alt_m=90000.0), dyn_pressure_pa=10.0))
        hi = r.feed(dict(s1_frame(50.0, alt_m=96000.0), dyn_pressure_pa=10.0))
        off = r.feed(dict(s1_frame(50.0, alt_m=97000.0, fairing=False), dyn_pressure_pa=10.0))
        badf = r.feed(dict(s1_frame(50.0, alt_m=98000.0), dyn_pressure_pa=10.0, r_m=NAN))
        nonbool = Run(step).feed(dict(s1_frame(50.0, alt_m=96000.0), dyn_pressure_pa=10.0, fairing_attached=None))
        add("fairing_jettison_rules", "fairing_jettison" not in lo and hi.get("fairing_jettison") is True
            and "fairing_jettison" not in off and "fairing_jettison" not in badf and "fairing_jettison" not in nonbool
            and not r.viol, [lo, hi, off, badf, nonbool, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_10_runtime_error", False, repr(ex)[:300])

    # 11. optional keys NaN / missing take defaults (not a bad frame): stage-2 burn still computes a command
    try:
        r = Run(step)
        f = dict(BURN, alt_m=NAN, mass_t=NAN, max_thrust_kn=None, stage_fuel_t=float("inf"), target_alt_m=None)
        f.pop("body_mu_m3_s2")
        o = r.feed(f)
        add("optional_keys_default", o["throttle"] >= 0.32 and not r.viol, [o, r.viol])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_11_runtime_error", False, repr(ex)[:300])

    # 12. throttle only ever 0 or 0.32..1 and pitch within -90..90 over all frames above + a sweep
    try:
        r = Run(step)
        for alt in range(0, 120001, 4000):
            for sidx in (0, 1):
                fr = dict(s1_frame(100.0, alt_m=float(alt)), stage_idx=sidx, dyn_pressure_pa=45000.0 if alt < 20000 else 0.0,
                          mass_t=40.0 if sidx else 500.0, max_thrust_kn=1160.0 if sidx else 8010.0)
                r.feed(fr)
        add("throttle_pitch_ranges_sweep", all(thr_ok(o["throttle"]) for o in r.outs) and not r.viol,
            [len(r.outs), r.viol[:5]])

    except Exception as ex:  # runtime error in step() = billed failure on the server
        add("case_12_runtime_error", False, repr(ex)[:300])

    return res


def main(argv):
    if not argv:
        print("usage: python tools/frames.py <file>", file=sys.stderr)
        return 2
    path = argv[0]
    with open(path, "rb") as f:
        raw = f.read()
    out = {"ok": False, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "cases": []}
    try:
        step = vm_shim.load(raw.decode("utf-8"), "step")
        res = cases(step)
    except Exception as ex:  # a runtime error inside step() is a failure (the server bills it)
        out["error"] = repr(ex)[:300]
        print(json.dumps(out, default=str))
        return 1
    out["cases"] = res
    out["ok"] = all(c["pass"] for c in res)
    out["failed"] = [c["name"] for c in res if not c["pass"]]
    print(json.dumps(out, default=str))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
