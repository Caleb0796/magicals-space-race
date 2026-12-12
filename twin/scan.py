#!/usr/bin/env python3
"""Twin scan: python twin/scan.py <program_file> <manifest.json>
Flies the program through the 0.5 s polar RK4 ascent twin (PHYSICS_SPEC 4.1-4.3) for every
(payload, wind, seed) in the manifest. Exit 0 iff every run reaches orbit (explicit SECO, no RUD).
stdout: one JSON line. Full results: twin/results/<program_sha>.json"""
import hashlib, json, os, subprocess, sys, multiprocessing as mp
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import physics as P
import vm_runner as V


def program_sha(path):
    src = open(path, "rb").read()
    content = hashlib.sha256(src).hexdigest()
    try:
        d = os.path.dirname(os.path.abspath(path))
        top = subprocess.check_output(["git", "-C", d, "rev-parse", "--show-toplevel"], text=True, stderr=subprocess.DEVNULL).strip()
        rel = os.path.relpath(os.path.abspath(path), top)
        dirty = subprocess.check_output(["git", "-C", top, "status", "--porcelain", "--", rel], text=True).strip()
        sha = subprocess.check_output(["git", "-C", top, "log", "-1", "--format=%H", "--", rel], text=True).strip()
        if sha and not dirty:
            return sha, content
    except Exception:
        pass
    return content[:40], content


def vehicle(m, payload):
    f = m["fairing"]
    v = P.starter_lifter(payload_t=payload, fairing_mass_t=f["mass_t"], max_q_pa=f["max_q_pa"])
    v["fairing"].update(D=f["D_m"], L=f["L_m"])
    return v


def run_one(args):
    src, m, payload, wind, seed = args
    site = m["site"]
    o = P.Opts(lat_deg=site["lat_deg"], az_deg=m["azimuth_deg"], elev_m=site["elev_m"],
               target_alt_m=m["target_alt_m"], live_shear=float(wind),
               sep_min_fuel_t=m.get("sep_min_fuel_t", 0.1))
    for k, val in (m.get("opts") or {}).items():
        setattr(o, k, val)
    step = V.vm_step(src, "ascent")[0]
    r = P.fly_ascent(step, vehicle(m, payload), P.draw_disp(seed), o)
    viol = [v[1] for v in step.violations[:3]]
    sep = r.get("sep") or {}
    seco = r.get("seco") or {}
    return dict(payload=payload, wind=wind, seed=seed, outcome=r["outcome"], reason=r["reason"],
                peak_q=r["peak_q"], peak_g=r["peak_g"], s2_fuel=r.get("s2_fuel"),
                apo=r.get("apo"), peri=r.get("peri"), e=r.get("e"), t_end=r.get("t_end"),
                t_sep=sep.get("t"), alt_sep=sep.get("alt"), t_seco=seco.get("t"), violations=viol)


def summarize(rows):
    ok = [r for r in rows if r["outcome"] == "orbit" and not r["violations"]]
    def mx(k): return max((r[k] for r in rows), default=None)
    fuels = [r["s2_fuel"] for r in rows if r["s2_fuel"] is not None]
    od = [r for r in ok]
    return dict(n=len(rows), n_ok=len(ok), worst_peak_q=mx("peak_q"), peak_g=mx("peak_g"),
                min_s2_fuel_t=min(fuels) if fuels else None,
                apo_km=[min(r["apo"] for r in od) / 1e3, max(r["apo"] for r in od) / 1e3] if od else None,
                peri_km=[min(r["peri"] for r in od) / 1e3, max(r["peri"] for r in od) / 1e3] if od else None,
                failures=[dict(payload=r["payload"], wind=r["wind"], seed=r["seed"], outcome=r["outcome"],
                               reason=r["reason"] or "; ".join(r["violations"])) for r in rows if r not in ok][:20])


def main():
    prog, man = sys.argv[1], sys.argv[2]
    src = open(prog).read()
    m = json.load(open(man))
    errs, warns = V.lint(src)
    if errs:
        print(json.dumps(dict(n_ok=0, n=0, lint_errors=errs))); return 2
    pays = m["payload_t"] if isinstance(m["payload_t"], list) else [m["payload_t"]]
    winds = m["wind_shear_ms"] if isinstance(m["wind_shear_ms"], list) else [m["wind_shear_ms"]]
    jobs = [(src, m, p, w, s) for p in pays for w in winds for s in m["seeds"]]
    with mp.Pool() as pool:
        rows = pool.map(run_one, jobs, chunksize=4)
    sha, content = program_sha(prog)
    configs = {}
    for p in pays:
        for w in winds:
            configs[f"payload{p}_wind{w}"] = summarize([r for r in rows if r["payload"] == p and r["wind"] == w])
    tot = summarize(rows)
    out = dict(program=os.path.abspath(prog), program_sha=sha, content_sha256=content, manifest=os.path.abspath(man),
               manifest_name=m.get("name"), lint_warnings=warns, total=tot, configs=configs, runs=rows)
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    rp = os.path.join(HERE, "results", f"{sha}.json" if not m.get("result_suffix") else f"{sha}_{m['result_suffix']}.json")
    json.dump(out, open(rp, "w"), indent=1)
    line = dict(program_sha=sha, n_ok=tot["n_ok"], n=tot["n"], worst_peak_q=tot["worst_peak_q"], peak_g=tot["peak_g"],
                min_s2_fuel_t=tot["min_s2_fuel_t"], apo_km=tot["apo_km"], peri_km=tot["peri_km"],
                failures=tot["failures"][:5], per_config={k: f"{v['n_ok']}/{v['n']}" for k, v in configs.items()}, result=rp)
    print(json.dumps(line))
    return 0 if tot["n_ok"] == tot["n"] and tot["n"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
