# tenerife_ascent_v1 - Starter Lifter Mk-I, Tenerife (earth_tenerife, lat 28.3, elevation 2,390 m),
# az 86.5 (inc_achieved 28.498, v_rot 408.75 m/s), expendable S1, target leo_freeflyer (560 km, inc 28.5;
# parking ~200 km, the server pays the climb and a ~0.3 m/s plane change from S2 fuel).
# Guidance law = SZX ascent_v1 (Hanle) unchanged, same code as esrange_ascent_v1; only this header
# differs. Lab-checked with tools/lab_check_tenerife.py (payload + 4.21 t hidden blueprint dry mass,
# max_q 52 kPa, shear 0..60 m/s). VM rules: bare math names, telem.get only, no module-level constants,
# no tuples, all parameters are locals of step(). ASCII only.
#
# S1 pitch: 88 deg below 2 km alt_m; 88 - 66 * ((alt - 2 km) / 53 km) ^ 0.72 up to 55 km; 22 deg until sep.
#   alt_m note: the server stand reports alt_m 0.0 at T+0 (SZX stand, Hanle), so alt_m is above the pad
#   radius, not sea level. At 2,390 m a sea-level alt_m would skip the 88 deg hold and start the pitch
#   program at about 86 deg at liftoff; the lab flies that case too (--alt-offset 2390) and it still passes.
# Sep: stage_idx == 0 and stage_fuel_t <= 3 t -> stage_sep True on every good frame until stage_idx changes.
# S2: hold-altitude law (200 km), throttle 0.4 when full-thrust accel > 25 m/s^2 in a bound orbit.
# SECO: stage_idx >= 1, peri >= 165 km, e < 0.20, apo < 0.9 * 4 * max(target_alt_m, 145 km),
#   energy < 0; two consecutive good frames -> throttle 0, latched in mem.
# Bad frame (r_m, v_radial_ms, v_tangential_ms or stage_idx missing / None / NaN / inf, or r_m <= 0):
#   reset the SECO count, hold the last throttle and pitch, never send 0 unless already latched,
#   never resend stage_sep / fairing_jettison.

def bad(x):
    if x == None:
        return True
    return isnan(x) or isinf(x)


def num(x, d):
    # optional key: missing, None, NaN or inf -> fixed default
    if bad(x):
        return d
    return x


def step(telem, mem):
    # ---- parameters (locals only) ----
    mu_e = 3.986004418e14
    rb_e = 6371000.0
    alt_kick = 2000.0
    alt_end = 55000.0
    p_start = 88.0
    p_end = 22.0
    expn = 0.72
    sep_fuel_t = 3.0
    q_frac = 0.72
    q_thr = 0.65
    h_tgt = 200000.0
    kh = 0.0016
    kv = 0.08
    acc_cap = 25.0
    acc_thr = 0.4
    seco_peri = 165000.0
    seco_ecc = 0.20
    apo_frac = 0.9
    tgt_min = 145000.0
    confirm = 2
    jett_alt = 95000.0
    jett_q = 50.0

    # ---- SECO latch first: once latched always 0, good frame or bad ----
    if mem.get("seco", 0) == 1:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    last_thr = mem.get("lt", 1.0)
    last_pitch = mem.get("lp", 90.0)

    # ---- critical keys: no defaults, a bad frame holds ----
    r = telem.get("r_m", None)
    vr = telem.get("v_radial_ms", None)
    vt = telem.get("v_tangential_ms", None)
    sidx = telem.get("stage_idx", None)
    # stage_idx is likely an int: test it by range (NaN/inf fail the comparison), not isnan
    if bad(r) or bad(vr) or bad(vt) or sidx == None:
        mem["cnt"] = 0
        return {"throttle": last_thr, "pitch_deg": last_pitch}
    if not (sidx >= 0 and sidx < 16):
        mem["cnt"] = 0
        return {"throttle": last_thr, "pitch_deg": last_pitch}
    if r <= 0.0:
        mem["cnt"] = 0
        return {"throttle": last_thr, "pitch_deg": last_pitch}

    # ---- optional keys: fixed defaults ----
    mu = num(telem.get("body_mu_m3_s2", mu_e), mu_e)
    if mu <= 0.0:
        mu = mu_e
    rb = num(telem.get("body_radius_m", rb_e), rb_e)
    if rb <= 0.0:
        rb = rb_e
    tgt = num(telem.get("target_alt_m", tgt_min), tgt_min)
    if tgt <= 0.0:
        tgt = tgt_min
    tgt = max(tgt, tgt_min)
    sfuel = num(telem.get("stage_fuel_t", 999.0), 999.0)
    alt = num(telem.get("alt_m", r - rb), r - rb)
    q = num(telem.get("dyn_pressure_pa", 0.0), 0.0)
    qmax = num(telem.get("max_q_limit_pa", 52000.0), 52000.0)
    m = num(telem.get("mass_t", 0.0), 0.0)
    fk = num(telem.get("max_thrust_kn", 0.0), 0.0)
    acc = 0.1
    if m > 0.0 and fk > 0.0:
        acc = fk / m
    fair = telem.get("fairing_attached", False) == True

    # ---- orbit from vis-viva ----
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    disc = 1.0 + 2.0 * en * h * h / (mu * mu)
    ecc = 0.0
    if disc > 0.0:
        ecc = sqrt(disc)
    final = sidx >= 1

    # ---- SECO: four conditions, two consecutive good frames ----
    seco_ok = False
    if final and en < 0.0:
        sma = -mu / (2.0 * en)
        apo = sma * (1.0 + ecc) - rb
        peri = sma * (1.0 - ecc) - rb
        if peri >= seco_peri and ecc < seco_ecc and apo < apo_frac * 4.0 * tgt:
            seco_ok = True
    if seco_ok:
        mem["cnt"] = mem.get("cnt", 0) + 1
        if mem["cnt"] >= confirm:
            mem["seco"] = 1
            return {"throttle": 0.0, "pitch_deg": 0.0}
    else:
        mem["cnt"] = 0

    # ---- pitch ----
    if alt < alt_kick:
        pitch = p_start
    elif alt < alt_end:
        frac = (alt - alt_kick) / (alt_end - alt_kick)
        pitch = p_start - (p_start - p_end) * (frac ** expn)
    else:
        pitch = p_end

    # ---- throttle ----
    thr = 1.0
    if q > q_frac * qmax:
        thr = q_thr

    if final:
        need = (mu / (r * r) - vt * vt / r) + kh * (h_tgt - alt) - kv * vr
        pitch = degrees(asin(clamp(need / max(acc, 0.1), -0.35, 0.75)))
        if acc > acc_cap and en < 0.0 and ecc < 0.25:
            thr = acc_thr

    pitch = clamp(pitch, -90.0, 90.0)
    out = {"throttle": thr, "pitch_deg": pitch}
    if sidx == 0 and sfuel <= sep_fuel_t:
        out["stage_sep"] = True
    if fair and alt > jett_alt and q < jett_q:
        out["fairing_jettison"] = True

    mem["lt"] = thr
    mem["lp"] = pitch
    return out
