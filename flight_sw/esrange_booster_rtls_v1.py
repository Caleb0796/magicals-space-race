# esrange_booster_rtls_v1 - Starter Lifter Mk-I Stage 1 recovery, phase booster_landing.
# NAME SAYS RTLS BUT THIS IS AN ASDS PROFILE: no boostback; the core lands downrange
# (lab: about 300 km from the standalone stand start, 430-540 km after a reserve ascent),
# inside the ASDS corridor downrange_m 20..680 km. RTLS (pad_error_m <= 1,500 m) is not attempted.
# Adapted from site-review/launch-lab/programs/booster_dayof.py (E50/500, 1 landing engine,
# A_FRAC 0.6, LMA 10 km) plus a dynamic-pressure guard for the small-A_ref reading.
# VM rules: bare math names, telem.get only, no imports, no module-level constants,
# all parameters are locals of step(). pitch_deg is sent on EVERY step (the docs disagree on the
# omitted default: +90 in PHYSICS_SPEC/FLIGHT_VM_SPEC, retrograde in SKILL_live).
# Return dict: throttle 0.0 or 0.32..1.0, active_engines 1..engine_count, pitch_deg -180..180
#   (+90 radial up, 0 prograde, +/-180 retrograde, -90 radial down).
# Limits flown against (SKILL_live 4.1 item 4): Q <= 72 kPa, load <= 14.5 g, touchdown <= 3.5 m/s.
# Phases (mem["ph"]): 0 coast; 1 entry burn (retrograde, n_entry engines) from alt < entry_alt
#   while descending until surface speed <= entry_v; 2 coast, with a Q guard that re-fires the
#   entry burn when Q > q_guard and speed > guard_v above land_max_alt; 3 landing burn on the
#   profile v(h) = sqrt(v_td^2 + 2 a_des h), a_des = a_frac * (n_land * F1 / m - g), thrust split
#   into vertical tracking (P + I on the profile error) and horizontal nulling.
# Landing burn below the 0.32 floor: floor only while faster than the profile, else engine off.
# Bad frame (critical key missing/NaN/inf): hold the last command; never latch throttle 0 in the
# landing burn because a thrust key is missing (fall back to max_thrust_kn / engine_count, then 890 kN).
# Lab check: tools/lab_check_booster.py.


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
    n_entry = 3
    entry_alt = 50000.0
    entry_v = 500.0
    q_guard = 58000.0
    guard_v = 350.0
    n_land = 1
    a_frac = 0.6
    v_td = 1.5
    kp = 2.0
    tau_h = 4.0
    land_max_alt = 10000.0
    ki = 0.6
    ie_max = 15.0
    fuel_min = 0.5
    rb_e = 6371000.0
    fe_dflt = 890.0

    last = mem.get("last", None)
    if last == None:
        last = {"throttle": 0.0, "pitch_deg": 90.0}

    # ---- critical keys ----
    alt = telem.get("alt_m", None)
    vr = telem.get("v_radial_ms", None)
    m = telem.get("mass_t", None)
    if bad(alt) or bad(vr) or bad(m):
        return last
    if m <= 0.0:
        return last
    vh = telem.get("v_rel_tangential_ms", None)
    if bad(vh):
        vt = telem.get("v_tangential_ms", None)
        r = telem.get("r_m", None)
        rot = num(telem.get("rot_vel_ms", 0.0), 0.0)
        rb = num(telem.get("body_radius_m", rb_e), rb_e)
        if bad(vt) or bad(r) or rb <= 0.0:
            return last
        vh = vt - rot * (r / rb)

    # ---- optional keys ----
    nmax = int(num(telem.get("engine_count", 9), 9))
    if nmax < 1:
        nmax = 1
    fe = num(telem.get("single_engine_thrust_kn", 0.0), 0.0)
    if fe <= 0.0:
        fe = num(telem.get("max_thrust_kn", 0.0), 0.0) / nmax
    if fe <= 0.0:
        fe = fe_dflt
    g = num(telem.get("local_g_ms2", 9.80665), 9.80665)
    p = num(telem.get("atm_pressure_pa", 0.0), 0.0)
    eps = num(telem.get("nozzle_eps", 16.0), 16.0)
    fuel = num(telem.get("stage_fuel_t", 1.0), 1.0)
    q = num(telem.get("dyn_pressure_pa", 0.0), 0.0)

    # derated single-engine accel (nozzle backpressure loss, SKILL_live 4.1 item 3)
    eta = max(0.2, 1.0 - clamp((p / 101325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72))
    f1 = fe * eta / m
    speed = sqrt(vr * vr + vh * vh)
    retro = degrees(atan2(-vr, -vh))
    ph = mem.get("ph", 0)
    ne = min(n_entry, nmax)
    out = {"throttle": 0.0, "pitch_deg": retro}

    # ---- 0: coast until descending below entry_alt ----
    if ph == 0 and vr < 0.0 and alt < entry_alt:
        if speed > entry_v and fuel > fuel_min:
            ph = 1
        else:
            ph = 2
    # ---- 1: entry burn ----
    if ph == 1:
        if speed <= entry_v or fuel <= fuel_min:
            ph = 2
        else:
            out = {"throttle": 1.0, "pitch_deg": retro, "active_engines": ne}
    # ---- 2: coast with Q guard ----
    if ph == 2 and alt > land_max_alt and q > q_guard and speed > guard_v and fuel > fuel_min:
        out = {"throttle": 1.0, "pitch_deg": retro, "active_engines": ne}
    # ---- 2 -> 3: landing burn on the velocity profile ----
    if ph >= 2:
        n = min(n_land, nmax)
        amax = n * f1
        a_des = a_frac * max(amax - g, 0.5)
        h = max(alt, 0.0)
        vdown = -vr
        vprof = sqrt(v_td * v_td + 2.0 * a_des * h)
        if ph == 2 and alt < land_max_alt and vdown >= vprof:
            ph = 3
        if ph == 3:
            # integral on the profile error removes the hover equilibrium when the thrust estimate is
            # off (e.g. telemetry thrust already derated, so eta is applied twice)
            ie = clamp(mem.get("ie", 0.0) + (vdown - vprof) * 0.5, -ie_max, ie_max)
            mem["ie"] = ie
            av = g + a_des + kp * (vdown - vprof) + ki * ie
            ah = clamp(-vh / tau_h, -amax, amax)
            if av < 0.0:
                av = 0.0
            mag = sqrt(av * av + ah * ah)
            thr = mag / max(amax, 0.01)
            pitch = degrees(atan2(av, ah))
            # below the 0.32 floor: hold the floor only while faster than the profile; otherwise
            # cut and fall back onto it (avoids the floor-thrust > weight hover trap near empty)
            if thr < 0.32:
                if vdown > vprof:
                    thr = 0.32
                else:
                    thr = 0.0
            if thr > 0.0:
                thr = clamp(thr, 0.32, 1.0)
            out = {"throttle": thr, "pitch_deg": pitch, "active_engines": n}

    out["pitch_deg"] = clamp(out["pitch_deg"], -180.0, 180.0)
    mem["ph"] = ph
    mem["last"] = {"throttle": out["throttle"], "pitch_deg": out["pitch_deg"]}
    return out
