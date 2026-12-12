# reentry_v1 - zero-g goods return capsule, phase atmospheric_reentry, Earth.
# VM rules: bare math names, telem.get only, no module-level constants, no tuples,
# all parameters are locals of step(). ASCII only.
#
# Command law (PHYSICS_SPEC 4.3): C_D_belly = 1.35 + 0.95 * |aoa| / 30 and
# L_vert = D * (L/D)max * (aoa / 30) * cos(bank). So aoa_cmd_deg is held at +30 (max drag,
# full lift magnitude) and bank_deg alone sets the vertical-lift fraction f = cos(bank):
#   f = +1 lift up (bank 0), f = 0 neutral (bank 90), f = -1 lift down (bank 180).
# f is the max of three "lift up" demands, then the skip guard may override it:
#   sink-rate hold : f_vr = (vr_ref - v_radial) / vr_tau  (descending faster than vr_ref -> lift up)
#   g-load guard   : g_load >= g_soft ramps f to +1 by g_hard (limit is 14.5 g)
#   heat guard     : heat_flux_wm2 >= q_soft ramps f to +1 by q_hard (keeps the capsule high)
#   skip guard     : above alt_skip while climbing (v_radial > vr_skip) -> f = min(f, -0.5)
# Low and slow (alt < alt_low or v_air < v_low): f = +1, aoa 30 (max drag, lowest sink for chutes).
# Lift-sign self-check: while f > 0.6 the measured radial aero accel must point up; 6 frames the
# wrong way flip the bank mapping once (cos(bank) = -f). Local sim: an inverted convention without
# this check gives 22-33 g; L/D = 0 at fpa -6 deg gives 17 g, so fly fpa about -2 deg, L/D 0.30.
# throttle is 0 except a guarded terminal retro fallback: chutes reported NOT deployed (explicit
# False), alt < 2.5 km, sink > 20 m/s, and local thrust-to-weight > 1.3. There is no chute command
# key; chutes are automatic and land <= 14.0 t on Earth.
# Bad frame (alt_m or v_radial_ms missing / None / NaN / inf): hold the last bank, aoa 30, throttle 0.


def bad(x):
    if x == None:
        return True
    return isnan(x) or isinf(x)


def num(x, d):
    if bad(x):
        return d
    return x


def step(telem, mem):
    # ---- parameters (locals only) ----
    aoa = 30.0
    vr_ref = -40.0
    vr_tau = 60.0
    g_soft = 7.0
    g_hard = 10.0
    q_soft = 900000.0
    q_hard = 1400000.0
    alt_skip = 75000.0
    vr_skip = 15.0
    alt_low = 12000.0
    v_low = 600.0
    retro_alt = 2500.0
    retro_sink = 20.0
    retro_twr = 1.3
    g0 = 9.80665

    alt_raw = telem.get("alt_m", None)
    vr_raw = telem.get("v_radial_ms", None)
    if bad(alt_raw) or bad(vr_raw):
        hold = mem.get("bank", 0.0)
        return {"aoa_cmd_deg": aoa, "bank_deg": hold, "throttle": 0.0}

    alt = alt_raw
    vr = vr_raw
    g = num(telem.get("g_load", None), 0.0)
    q = num(telem.get("heat_flux_wm2", None), 0.0)
    vair = num(telem.get("v_air_ms", None), 8000.0)

    # ---- lift-sign check (once): measured radial aero accel vs the lift we asked for ----
    # lift_r = dvr/dt - (-mu/r^2 + vt^2/r) - drag_r, drag_r ~ -g*g0*vr/v_air. If we asked for
    # lift up (cos(bank) > 0.6) and lift_r < -0.1*g*g0 for 6 frames, the convention is inverted:
    # flip sgn (latched). 6 frames the other way latch sgn = +1 as confirmed.
    sgn = mem.get("sgn", 1.0)
    lock = mem.get("lock", 0)
    t_now = num(telem.get("t", None), -1.0)
    r_m = num(telem.get("r_m", None), 0.0)
    vt = num(telem.get("v_tangential_ms", None), 0.0)
    mu = num(telem.get("body_mu_m3_s2", None), 3.986004418e14)
    t_prev = mem.get("tp", -1.0)
    if lock == 0 and t_prev >= 0.0 and t_now > t_prev and r_m > 0.0 and vair > 1500.0 and g > 0.8:
        a_aero = g * g0
        ar_meas = (vr - mem.get("vrp", vr)) / (t_now - t_prev)
        lift_r = ar_meas - (vt * vt / r_m - mu / (r_m * r_m)) + a_aero * vr / vair
        if mem.get("fc", 0.0) > 0.6:
            if lift_r < -0.1 * a_aero:
                mem["nw"] = mem.get("nw", 0) + 1
                mem["nr"] = 0
            elif lift_r > 0.1 * a_aero:
                mem["nr"] = mem.get("nr", 0) + 1
                mem["nw"] = 0
            if mem.get("nw", 0) >= 6:
                sgn = -sgn
                mem["sgn"] = sgn
                mem["lock"] = 1
            elif mem.get("nr", 0) >= 6:
                mem["lock"] = 1
    mem["tp"] = t_now
    mem["vrp"] = vr

    # ---- vertical-lift fraction ----
    f = (vr_ref - vr) / vr_tau
    if g >= g_soft:
        fg = (g - g_soft) / (g_hard - g_soft)
        if fg > f:
            f = fg
    if q >= q_soft:
        fq = (q - q_soft) / (q_hard - q_soft)
        if fq > f:
            f = fq
    f = clamp(f, -1.0, 1.0)
    if alt > alt_skip and vr > vr_skip:
        if f > -0.5:
            f = -0.5
    if alt < alt_low or vair < v_low:
        f = 1.0

    fc = clamp(f * sgn, -1.0, 1.0)
    bank = degrees(acos(fc))
    mem["bank"] = bank
    mem["fc"] = f

    # ---- terminal retro fallback (normally never fires) ----
    thr = 0.0
    chutes = telem.get("chutes_deployed", None)
    if chutes == False and alt < retro_alt and vr < -retro_sink:
        m_t = num(telem.get("mass_t", None), 0.0)
        f_kn = num(telem.get("max_thrust_kn", None), 0.0)
        fuel = num(telem.get("stage_fuel_t", None), 0.0)
        if m_t > 0.0 and fuel > 0.0:
            twr = f_kn / (m_t * g0)
            if twr > retro_twr:
                thr = 1.0

    return {"aoa_cmd_deg": aoa, "bank_deg": bank, "throttle": thr}
