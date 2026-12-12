"""2D polar 0.5 s RK4 flight engine, written from docs/physics sections 1-4 only.

Integrator structure follows the cookbook reference `rk4_step` (thrust, mass, rho, Cd*A, wind
held constant across the 0.5 s step). Every value not fixed by the spec is a named switch in
`Opts`; see ASSUMPTIONS.md.
"""
import math
import random

MU = 3.986004418e14
R_E = 6_371_000.0
G0 = 9.80665
RHO0 = 1.225
H_SCALE = 8400.0
ATM_TOP = 110_000.0
T0_K = 288.0
GAMMA_R = 401.8
K_SG = 1.7415e-4
P0 = 101_325.0          # ASSUMPTION: p_0 not given; loss formula normalises by 101325
DT = 0.5
JET = (11500.0, 4200.0, 26.0)   # Earth jet stream (peak_alt, width, amp)
ISP_BASE = {"methalox": 378.0, "hydrolox": 455.0, "kerolox": 342.0}
TANK_FRAC = {"methalox": 0.048, "hydrolox": 0.075, "kerolox": 0.042}


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def isp_vac(prop, eps):
    eps_norm = clamp(math.log(eps / 8.0) / math.log(15.0), 0.0, 1.0)
    return ISP_BASE[prop] * (0.91 + 0.13 * eps_norm)


def dry_mass(prop_t, prop, n_eng, f_kn, eps, reusable, vacuum_built=False):
    m_eng = max(n_eng * f_kn / 1150.0, 0.08 * n_eng)
    m_reu = min(4.5, 0.6 + 0.012 * prop_t) if reusable else 0.0
    return max(0.6, prop_t * TANK_FRAC[prop] * (0.82 if vacuum_built else 1.0) + m_eng
               + 0.004 * (eps - 8) + m_reu + 0.45)


def make_stage(name, prop, prop_t, n, f_kn, eps, reusable, vacuum_built=False):
    return dict(name=name, prop=prop, prop_t=prop_t, n=n, f_kn=f_kn, eps=eps, reusable=reusable,
                isp_vac=isp_vac(prop, eps),
                dry_t=dry_mass(prop_t, prop, n, f_kn, eps, reusable, vacuum_built))


def starter_lifter(payload_t=0.0, fairing_mass_t=2.0, s2_vacuum_built=False, max_q_pa=54000.0):
    return dict(
        stages=[make_stage("Booster-S1", "methalox", 410.0, 9, 890.0, 16.0, True),
                make_stage("Upper-S2", "hydrolox", 110.0, 2, 580.0, 78.0, False, s2_vacuum_built)],
        fairing=dict(D=4.8, L=12.5, mass_t=fairing_mass_t, max_q_pa=max_q_pa),
        payload_t=payload_t)


def atmosphere(h_asl, atm_disp=1.0):
    """Returns rho, p_amb, T, a_sound (spec 4.2)."""
    if h_asl >= ATM_TOP:
        return 0.0, 0.0, 190.0, 300.0
    h_eff = (1.04 if h_asl < 12000.0 else 0.90) * H_SCALE
    tau = clamp((ATM_TOP - h_asl) / 6000.0, 0.0, 1.0)
    dec = math.exp(-h_asl / h_eff) * tau * atm_disp
    temp = max(190.0, T0_K - 0.0055 * min(h_asl, 12000.0))
    return RHO0 * dec, P0 * dec, temp, max(180.0, math.sqrt(GAMMA_R * temp))


def wind(h_asl, wind_disp, live_shear):
    if h_asl >= ATM_TOP:
        return 0.0
    z = (h_asl - JET[0]) / JET[1]
    if live_shear != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = clamp((ATM_TOP - h_asl) / 35000.0, 0.0, 1.0)
        return sign * live_shear * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * JET[2] * math.exp(-0.5 * z * z)


def cd_ascent(mach, f, fairing_attached):
    cb = clamp(0.34 / math.sqrt(f), 0.14, 0.34)
    ct = 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
    cs = 0.13 / math.sqrt(max(0.3, mach * mach - 0.85)) if mach > 1.25 else 0.0
    return (cb + ct + cs) * (1.0 if fairing_attached else 2.75)


def nozzle_eta(p_amb, eps):
    loss = clamp((p_amb / 101325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72)
    return max(0.20, 1.0 - loss)


def apsides(r, vr, vt):
    en = 0.5 * (vr * vr + vt * vt) - MU / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (MU * MU)))
    if en >= 0:
        return 1e12, (r - R_E), e
    a = -MU / (2.0 * en)
    return a * (1 + e) - R_E, a * (1 - e) - R_E, e


def v_rot_of(lat_deg, az_deg):
    return 465.1 * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))


def draw_disp(seed):
    if seed is None:
        return dict(atm_disp=1.0, thrust_disp=1.0, wind_disp=0.0)
    rng = random.Random(seed)
    return dict(atm_disp=rng.uniform(0.985, 1.015), thrust_disp=rng.uniform(0.99, 1.01),
                wind_disp=rng.uniform(-1.0, 1.0))


class Opts:
    """Switches for every place the spec is open. Defaults = our chosen reading."""
    def __init__(self, **kw):
        self.lat_deg = 28.57
        self.az_deg = 45.0
        self.elev_m = 3.0                 # ASSUMPTION pad elevation
        self.target_alt_m = 400_000.0     # leo_return shell altitude
        self.live_shear = 0.0             # 0 -> wind_disp*26 m/s jet branch
        self.seco_mode = "final_terminal"  # final_terminal | any_terminal | check
        self.sep_min_fuel_t = -1.0        # -1: sep always allowed; plan reading: 0.1 (refused at <= 0.1 t)
        self.auto_sep_on_depletion = False
        self.unfaired_aref = 16.0
        self.unfaired_f = 2.8
        self.gload_mode = "vector"        # vector (thrust+drag) | thrust
        self.t_max = 1500.0
        self.on_error = "fail"            # fail | hold | zero  (VM runtime error handling)
        self.drop_rate = 0.0              # probability a step errors (for robustness tests)
        self.drop_seed = 1
        self.trace = False
        for k, v in kw.items():
            if not hasattr(self, k):
                raise KeyError(k)
            setattr(self, k, v)


def _rk4(r, th, vr, vt, m, fr, ft, cda, rho, vrot, vw):
    def d(rr, vvr, vvt):
        vat = vvt - vrot * (rr / R_E) - vw
        va = math.hypot(vvr, vat)
        if va > 1e-6:
            dr_ = -0.5 * rho * va * cda * vvr
            dt_ = -0.5 * rho * va * cda * vat
        else:
            dr_ = dt_ = 0.0
        return (vvr, vvt / rr - vrot / R_E,
                (fr + dr_) / m - MU / (rr * rr) + vvt * vvt / rr,
                (ft + dt_) / m - vvr * vvt / rr)
    h = DT
    k1 = d(r, vr, vt)
    k2 = d(r + 0.5 * h * k1[0], vr + 0.5 * h * k1[2], vt + 0.5 * h * k1[3])
    k3 = d(r + 0.5 * h * k2[0], vr + 0.5 * h * k2[2], vt + 0.5 * h * k2[3])
    k4 = d(r + h * k3[0], vr + h * k3[2], vt + h * k3[3])
    s = h / 6.0
    return (r + s * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
            th + s * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
            vr + s * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]),
            vt + s * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3]))


def _engine(stage, thr_cmd, active, p_amb, thrust_disp, fuel_t):
    """Returns F (N), mdot (kg/s), eta_p.  throttle<=0 -> off; >0 -> clamp(0.32,1)."""
    eta = nozzle_eta(p_amb, stage["eps"])
    if thr_cmd is None or thr_cmd <= 0.0 or fuel_t <= 0.0:
        return 0.0, 0.0, eta
    thr = clamp(thr_cmd, 0.32, 1.0)
    fmax = stage["n"] * stage["f_kn"] * 1000.0 * eta * thrust_disp
    f = fmax * thr * (active / stage["n"])
    mdot = f / (stage["isp_vac"] * eta * G0)
    if mdot * DT > fuel_t * 1000.0:        # last partial step: scale burn to fuel left
        frac = fuel_t * 1000.0 / (mdot * DT)
        f *= frac
        mdot *= frac
    return f, mdot, eta


def _base_telem(phase, t, r, th, vr, vt, vrot, h_asl, rho, p, a_snd, vw, target_alt):
    alt = r - R_E
    vat = vt - vrot * (r / R_E) - vw
    vair = math.hypot(vr, vat)
    vrel_t = vt - vrot * (r / R_E)
    g_loc = MU / (r * r)
    return {
        "phase": phase, "body_id": "earth", "t": t, "alt_m": alt, "r_m": r,
        "body_radius_m": R_E, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
        "local_g_ms2": g_loc, "rot_vel_ms": vrot, "escape_vel_ms": math.sqrt(2 * MU / r),
        "target_alt_m": target_alt, "downrange_m": th * R_E, "pad_error_m": abs(th * R_E),
        "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": vrel_t,
        "v_surface_ms": math.hypot(vr, vrel_t), "v_air_ms": vair, "wind_shear_ms": vw,
        "orbital_speed_ms": math.hypot(vr, vt),
        "speed_ms": math.hypot(vr, vt) if phase == "ascent" else math.hypot(vr, vrel_t),
        "mach": vair / a_snd, "dyn_pressure_pa": 0.5 * rho * vair * vair,
        "atm_pressure_pa": p,
    }, vat, vair


def fly_ascent(step, vehicle, disp=None, opts=None, mem=None):
    """Fly the ascent phase. `step(telem, mem)` is a callable (see vm_runner)."""
    o = opts or Opts()
    dsp = disp or draw_disp(None)
    st = vehicle["stages"]
    fair = vehicle["fairing"]
    fuel = [s["prop_t"] for s in st]
    sidx = 0
    fairing_on = True
    max_q_lim = fair["max_q_pa"]
    vrot = v_rot_of(o.lat_deg, o.az_deg)
    r, th, vr, vt = R_E, 0.0, 0.0, vrot
    t = 0.0
    mem = {} if mem is None else mem
    res = dict(outcome=None, reason="", peak_q=0.0, peak_qalpha=0.0, peak_g=0.0, peak_heat=0.0,
               t_maxq=0.0, sep=None, events=[], s2_ignited=False, ops_max=0, steps=0)
    last_cmd = {"throttle": 1.0, "pitch_deg": 90.0}
    pitch = 90.0
    gl = 1.0
    drop_rng = random.Random(o.drop_seed)
    trace = [] if o.trace else None
    s2_burned = False
    while True:
        alt = r - R_E
        h_asl = max(0.0, alt) + max(0.0, o.elev_m)
        rho, p, temp, a_snd = atmosphere(h_asl, dsp["atm_disp"])
        vw = wind(h_asl, dsp["wind_disp"], o.live_shear)
        tel, vat, vair = _base_telem("ascent", t, r, th, vr, vt, vrot, h_asl, rho, p, a_snd, vw, o.target_alt_m)
        q = tel["dyn_pressure_pa"]
        fpa = math.atan2(vr, vat) if vair > 15.0 else math.pi / 2
        aoa = min(math.pi, abs(math.radians(pitch) - fpa)) if vair > 40.0 else 0.0
        stg = st[sidx]
        m_t = sum(s["dry_t"] + fuel[i] for i, s in enumerate(st) if i >= sidx) + vehicle["payload_t"] \
            + (fair["mass_t"] if fairing_on else 0.0)
        eta = nozzle_eta(p, stg["eps"])
        heat = K_SG * math.sqrt(rho / 1.5) * vair ** 3 if not fairing_on else 0.0
        tel.update({"max_q_limit_pa": max_q_lim, "aoa_deg": math.degrees(aoa), "heat_flux_wm2": heat,
                    "convective_heat_wm2": heat, "radiative_heat_wm2": 0.0, "g_load": gl,
                    "mass_t": m_t, "stage_idx": sidx, "stage_fuel_t": fuel[sidx], "engine_count": stg["n"],
                    "single_engine_thrust_kn": stg["f_kn"], "min_throttle": 0.32,
                    "max_thrust_kn": stg["n"] * stg["f_kn"], "isp_eff_s": stg["isp_vac"] * eta,
                    "nozzle_eps": stg["eps"], "fairing_attached": fairing_on})
        # --- limits at this state
        res["peak_q"] = max(res["peak_q"], q)
        if q >= res["peak_q"]:
            res["t_maxq"] = t
        qa = q * math.sin(aoa)
        res["peak_qalpha"] = max(res["peak_qalpha"], qa if q > 5000.0 else 0.0)
        res["peak_heat"] = max(res["peak_heat"], heat)
        if q > max_q_lim:
            return _end(res, "rud", f"max_q {q:.0f}>{max_q_lim:.0f}", t, r, vr, vt, fuel, sidx, trace)
        if q > 5000.0 and qa > 0.30 * max_q_lim:
            return _end(res, "rud", f"q_alpha {qa:.0f}", t, r, vr, vt, fuel, sidx, trace)
        if heat > 280000.0:
            return _end(res, "rud", "unfaired heating", t, r, vr, vt, fuel, sidx, trace)
        if gl > 13.0:
            return _end(res, "rud", f"g_load {gl:.2f}", t, r, vr, vt, fuel, sidx, trace)
        if t > 1.0 and alt < 0.0:
            return _end(res, "crash", "ground impact", t, r, vr, vt, fuel, sidx, trace)
        if t > o.t_max:
            return _end(res, "fail", "timeout/no SECO", t, r, vr, vt, fuel, sidx, trace)
        # --- flight computer
        err = None
        if o.drop_rate > 0 and drop_rng.random() < o.drop_rate:
            err = "injected step error"
            cmd = None
        else:
            try:
                cmd = step(tel, mem)
                if not isinstance(cmd, dict):
                    err = "non-dict return"
                    cmd = None
            except Exception as ex:  # runtime VmError
                err = repr(ex)[:120]
                cmd = None
        res["steps"] += 1
        if cmd is None:
            if o.on_error == "fail":
                return _end(res, "script_error", err, t, r, vr, vt, fuel, sidx, trace)
            cmd = dict(last_cmd) if o.on_error == "hold" else {"throttle": 0.0, "pitch_deg": 90.0}
        thr_cmd = cmd.get("throttle", 0.0)
        if thr_cmd is None or (isinstance(thr_cmd, float) and math.isnan(thr_cmd)):
            thr_cmd = 0.0
        pitch = clamp(float(cmd.get("pitch_deg", 90.0)), -90.0, 90.0)
        last_cmd = dict(cmd)
        # --- discrete events
        if cmd.get("fairing_jettison") and fairing_on:
            fairing_on = False
            if h_asl < ATM_TOP:
                max_q_lim = 14000.0
            res["events"].append(f"T+{t:.1f} fairing jettison alt {alt/1000:.1f} km")
        want_sep = bool(cmd.get("stage_sep")) or (o.auto_sep_on_depletion and fuel[sidx] <= 0.0)
        if want_sep and sidx < len(st) - 1:
            if fuel[sidx] > o.sep_min_fuel_t:
                res["sep"] = dict(t=t, r=r, th=th, vr=vr, vt=vt, fuel_t=fuel[sidx], vrot=vrot,
                                  alt=alt, disp=dsp)
                res["events"].append(f"T+{t:.1f} stage sep alt {alt/1000:.1f} km fuel {fuel[sidx]:.2f} t")
                sidx += 1
                stg = st[sidx]
            else:
                res["events"].append(f"T+{t:.1f} stage sep refused (fuel {fuel[sidx]:.3f} t)")
        active = cmd.get("active_engines", stg["n"])
        active = int(clamp(int(active), 1, stg["n"]))
        thr_eff = 0.0 if thr_cmd <= 0.0 else clamp(thr_cmd, 0.32, 1.0)
        # --- SECO / insertion
        is_final = sidx == len(st) - 1
        if thr_eff == 0.0 and t > 0.0:
            seco_counts = (o.seco_mode == "any_terminal") or (is_final and s2_burned)
            if seco_counts:
                apo, peri, e = apsides(r, vr, vt)
                tgt = max(o.target_alt_m, ATM_TOP + 35000.0)
                ok = peri >= ATM_TOP + 35000.0 and e < 0.22 and apo < 4 * tgt
                res["seco"] = dict(t=t, apo=apo, peri=peri, e=e, fuel_left=fuel[sidx])
                if ok:
                    return _end(res, "orbit", f"orbit {peri/1000:.1f}x{apo/1000:.1f} km", t, r, vr, vt, fuel, sidx, trace)
                if o.seco_mode != "check":
                    return _end(res, "fail", f"SECO outside envelope peri {peri/1000:.1f} apo {apo/1000:.1f} e {e:.3f}",
                                t, r, vr, vt, fuel, sidx, trace)
        # --- forces
        f, mdot, eta = _engine(stg, thr_cmd, active, p, dsp["thrust_disp"], fuel[sidx])
        if f > 0 and is_final:
            s2_burned = True
            res["s2_ignited"] = True
        m = m_t * 1000.0
        pr = math.radians(pitch)
        fr, ft = f * math.sin(pr), f * math.cos(pr)
        if fairing_on:
            aref = math.pi * (max(1.0, fair["D"]) / 2) ** 2
            ff = clamp(fair["L"] / fair["D"], 1.5, 12.0)
        else:
            aref, ff = o.unfaired_aref, o.unfaired_f
        cda = cd_ascent(vair / a_snd, ff, fairing_on) * aref
        drag = 0.5 * rho * vair * vair * cda
        if o.gload_mode == "vector":
            dr_ = -drag * vr / vair if vair > 1e-6 else 0.0
            dt_ = -drag * vat / vair if vair > 1e-6 else 0.0
            gl = math.hypot(fr + dr_, ft + dt_) / m / G0
        else:
            gl = f / m / G0
        res["peak_g"] = max(res["peak_g"], gl)
        if trace is not None:
            trace.append((t, alt, vr, vt, q, m_t, sidx, fuel[sidx], thr_eff, pitch, gl))
        r2, th2, vr2, vt2 = _rk4(r, th, vr, vt, m, fr, ft, cda, rho, vrot, vw)
        if t < 5.0 and r2 < R_E:      # held down on pad until TWR > 1
            r2, vr2 = R_E, 0.0
        r, th, vr, vt = r2, th2, vr2, vt2
        fuel[sidx] = max(0.0, fuel[sidx] - mdot * DT / 1000.0)
        t += DT


def _end(res, outcome, reason, t, r, vr, vt, fuel, sidx, trace):
    apo, peri, e = apsides(r, vr, vt)
    res.update(outcome=outcome, reason=reason, t_end=t, apo=apo, peri=peri, e=e,
               fuel=list(fuel), sidx=sidx, s2_fuel=fuel[-1])
    if trace is not None:
        res["trace"] = trace
    return res


# ---------------------------------------------------------------- booster recovery
class BOpts:
    def __init__(self, **kw):
        self.aref_reading = "design"   # design: m_prop_s1_t = 410 ; fuel: fuel at sep
        self.elev_m = 3.0
        self.t_max = 900.0
        self.trace = False
        self.thrust_telem = "vacuum"   # what single_engine_thrust_kn reports: vacuum | derated
        self.q_limit = 72000.0         # set huge to measure unconstrained peak Q
        for k, v in kw.items():
            if not hasattr(self, k):
                raise KeyError(k)
            setattr(self, k, v)


def fly_booster(step, stage, sep, disp=None, opts=None, mem=None):
    """Booster-only flight from separation state `sep` (r, th, vr, vt, fuel_t, vrot)."""
    o = opts or BOpts()
    dsp = disp or draw_disp(None)
    r, th, vr, vt = sep["r"], sep["th"], sep["vr"], sep["vt"]
    vrot = sep["vrot"]
    fuel = sep["fuel_t"]
    t = sep.get("t", 0.0)
    t0 = t
    mprop = stage["prop_t"] if o.aref_reading == "design" else sep["fuel_t"]
    aref = clamp(6.5 + 0.045 * mprop, 7.0, 28.0)
    cda = 1.15 * aref
    mem = {} if mem is None else mem
    res = dict(outcome=None, reason="", peak_q=0.0, peak_g=0.0, peak_heat=0.0, fuel_sep=fuel,
               entry_fuel=0.0, ign_alt=None, steps=0, aref=aref)
    gl = 0.0
    trace = [] if o.trace else None
    pitch = 90.0
    while True:
        alt = r - R_E
        h_asl = max(0.0, alt) + max(0.0, o.elev_m)
        rho, p, temp, a_snd = atmosphere(h_asl, dsp["atm_disp"])
        tel, vat, vair = _base_telem("booster_landing", t, r, th, vr, vt, vrot, h_asl, rho, p, a_snd, 0.0, 0.0)
        q = tel["dyn_pressure_pa"]
        m_t = stage["dry_t"] + fuel
        eta = nozzle_eta(p, stage["eps"])
        heat = K_SG * math.sqrt(rho / 2.0) * vair ** 3
        fpa = math.atan2(vr, vat) if vair > 15.0 else math.pi / 2
        sek = stage["f_kn"] * (eta if o.thrust_telem == "derated" else 1.0)
        tel.update({"max_q_limit_pa": 72000.0, "aoa_deg": 0.0, "heat_flux_wm2": heat, "g_load": gl,
                    "mass_t": m_t, "stage_idx": 0, "stage_fuel_t": fuel, "engine_count": stage["n"],
                    "single_engine_thrust_kn": sek, "min_throttle": 0.32, "max_thrust_kn": sek * stage["n"],
                    "isp_eff_s": stage["isp_vac"] * eta, "nozzle_eps": stage["eps"], "fairing_attached": False,
                    "max_touchdown_speed_ms": 3.5})
        res["peak_q"] = max(res["peak_q"], q)
        res["peak_heat"] = max(res["peak_heat"], heat)
        res["peak_g"] = max(res["peak_g"], gl)
        if alt <= 0.0 and t > t0:
            vs = tel["v_surface_ms"]
            dr = th * R_E
            res.update(touchdown=vs, downrange=dr, fuel_left=fuel, t_land=t)
            okpos = 20000.0 <= dr <= 680000.0 or abs(dr) <= 1500.0
            if vs <= 3.5 and okpos:
                return _bend(res, "landed", f"v {vs:.2f} m/s at {dr/1000:.0f} km", trace)
            return _bend(res, "crash", f"touchdown {vs:.1f} m/s at {dr/1000:.0f} km", trace)
        if q > o.q_limit:
            return _bend(res, "rud", f"Q {q:.0f}>72000 alt {alt/1000:.1f}", trace)
        if gl > 14.5:
            return _bend(res, "rud", f"g {gl:.1f}", trace)
        if t - t0 > o.t_max:
            return _bend(res, "fail", "timeout", trace)
        try:
            cmd = step(tel, mem)
            if not isinstance(cmd, dict):
                cmd = None
        except Exception as ex:
            return _bend(res, "script_error", repr(ex)[:120], trace)
        res["steps"] += 1
        thr_cmd = cmd.get("throttle", 0.0)
        pitch = clamp(float(cmd.get("pitch_deg", 90.0)), -180.0, 180.0)
        active = int(clamp(int(cmd.get("active_engines", stage["n"])), 1, stage["n"]))
        f, mdot, eta = _engine(stage, thr_cmd, active, p, dsp["thrust_disp"], fuel)
        if f > 0 and res["ign_alt"] is None and alt < 20000.0:
            res["ign_alt"] = alt
        m = m_t * 1000.0
        pr = math.radians(pitch)
        fr, ft = f * math.sin(pr), f * math.cos(pr)
        drag = 0.5 * rho * vair * vair * cda
        dr_ = -drag * vr / vair if vair > 1e-6 else 0.0
        dt_ = -drag * vat / vair if vair > 1e-6 else 0.0
        gl = math.hypot(fr + dr_, ft + dt_) / m / G0
        if trace is not None:
            trace.append((t, alt, vr, vat, q, fuel, f, pitch, gl))
        r, th, vr, vt = _rk4(r, th, vr, vt, m, fr, ft, cda, rho, vrot, 0.0)
        fuel = max(0.0, fuel - mdot * DT / 1000.0)
        t += DT


def _bend(res, outcome, reason, trace):
    res.update(outcome=outcome, reason=reason)
    if trace is not None:
        res["trace"] = trace
    return res


def stand_start_state(stage, fuel_fraction, lat_deg=28.57, az_deg=45.0):
    """Standalone booster_landing stand start: 62 km, 95 km downrange, vr=+380, vt=v_rot+1550."""
    vrot = v_rot_of(lat_deg, az_deg)
    return dict(t=0.0, r=R_E + 62000.0, th=95000.0 / R_E, vr=380.0, vt=vrot + 1550.0,
                fuel_t=stage["prop_t"] * fuel_fraction, vrot=vrot)
