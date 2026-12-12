import math


def step_site(telem, mem):
    # SZX-Compute-1 (frame_orbital + compute_cluster + 3 solar_array + 2 radiator + battery_bank)
    # at leo_return. Based on the official FDIR template; every telem read is .get with a sane
    # default, and a missing reading holds the last known value from mem (never 0 for
    # temperature, battery, health or ETA). Parameters are locals (no module-level constants).
    risk_evade_pct = 1.2       # official template threshold; leo_return sits at 5.4+ -> evade
    health_survival = 0.2      # survival mode below this
    health_repair = 0.92       # auto_repair below this
    strike_drop = 0.05         # health drop in one tick treated as a debris strike
    t_nominal = 290.0          # K, assumed bus temp if never reported
    t_heat_on = 245.0          # K, heater on below (freeze < 218, battery derate < 238)
    t_heat_target = 252.0      # K
    t_derate_start = 330.0     # K, compute full output 218..335 K
    t_hot_stop = 385.0         # K, compute output 0 above 385; runaway > 395
    batt_crit = 0.15
    batt_low = 0.30
    batt_eclipse = 0.45
    cme_window = 2.0           # ticks; cme_eta_ticks == -1 means no CME
    storm_duty = 0.15
    survival_duty = 0.3

    mem["n"] = mem.get("n", 0) + 1

    # --- readings, hold last known when missing ---
    t_bus = telem.get("bus_temp_k", None)
    if t_bus == None:
        t_bus = mem.get("t_bus", t_nominal)
    else:
        mem["t_bus"] = t_bus

    batt = None
    kwh = telem.get("battery_kwh", None)
    cap = telem.get("battery_cap_kwh", None)
    if kwh != None and cap != None:
        if cap > 0.0:
            batt = kwh / cap
    if batt == None:
        pct = telem.get("battery_pct", None)
        if pct != None:
            batt = pct / 100.0 if pct > 1.0 else pct
    if batt == None:
        batt = mem.get("batt", 1.0)
    else:
        mem["batt"] = batt

    health = telem.get("health", None)
    if health == None:
        health = mem.get("health", 1.0)
    prev_health = mem.get("health", health)
    mem["health"] = health

    risk = telem.get("collision_risk_pct", None)
    if risk == None:
        risk = mem.get("risk", 100.0)   # unknown risk -> evade (survival beats duty)
    else:
        mem["risk"] = risk

    flux = telem.get("solar_flux", None)
    if flux == None:
        flux = mem.get("flux", 1.0)
    else:
        mem["flux"] = flux

    power_ratio = telem.get("last_power_ratio", None)
    if power_ratio == None:
        power_ratio = 1.0

    cme_eta = telem.get("cme_eta_ticks", -1.0)
    if cme_eta == None:
        cme_eta = -1.0
    flare = telem.get("flare_active", False) == True
    in_conj = telem.get("in_conjunction", False) == True
    sel = telem.get("sel_latched", False) == True
    seu = telem.get("edac_seu_count", 0)
    if seu == None:
        seu = 0

    # --- 1. debris / conjunction: evade on any risk above the template threshold ---
    if prev_health - health > strike_drop:
        mem["strike_hold"] = 3
    hold = mem.get("strike_hold", 0)
    if hold > 0:
        mem["strike_hold"] = hold - 1
    survival = health < health_survival
    evade = in_conj or risk > risk_evade_pct or hold > 0 or survival

    # --- coolant loop leak isolation (server advice: switch coolant_loop=2 / loop_b) ---
    la = telem.get("loop_a_kpa", 250.0)
    lb = telem.get("loop_b_kpa", 250.0)
    if la == None:
        la = 250.0
    if lb == None:
        lb = 250.0
    prev_la = mem.get("la_prev", la)
    prev_lb = mem.get("lb_prev", lb)
    mem["la_prev"] = la
    mem["lb_prev"] = lb
    loop_sel = mem.get("loop_sel", "dual")
    if la < 220.0 or la < prev_la - 4.0:
        loop_sel = "loop_b"
    if lb < 220.0 or lb < prev_lb - 4.0:
        if la >= 220.0 and la >= prev_la - 4.0:
            loop_sel = "loop_a"
    mem["loop_sel"] = loop_sel

    cmd = {
        "enabled": True,
        "duty_cycle": 1.0,
        "heater_kw": 0.0,
        "cryocooler_kw": 0.0,
        "coolant_loop": loop_sel,
        "edac_scrub": seu > 0,
        "auto_repair": health < health_repair,
        "evade_conjunction": evade,
    }

    # --- 2. radiation latch-up: power cycle, duty 0, return now (evade stays set) ---
    if sel:
        cmd["avionics_power_cycle"] = True
        cmd["duty_cycle"] = 0.0
        mem["duty"] = 0.0
        return cmd

    duty = 1.0

    # --- 3. thermal envelope (compute full output 218..335 K) ---
    if t_bus < t_heat_on:
        cmd["heater_kw"] = clamp((t_heat_target - t_bus) * 3.5, 5.0, 90.0)
        cmd["coolant_loop"] = "stowed"
    elif t_bus > t_derate_start:
        duty = clamp(1.0 - (t_bus - t_derate_start) * 0.03, 0.0, 1.0)
        if t_bus >= t_hot_stop:
            duty = 0.0

    # --- 4. battery reserve through eclipse / brownout ---
    if batt < batt_crit:
        duty = min(duty, 0.2)
    elif batt < batt_low:
        duty = min(duty, 0.5)
    elif batt < batt_eclipse:
        if flux < 0.1 or power_ratio < 0.98:
            duty = min(duty, 0.75)

    # --- 5. space weather: only on a real flare or a CME due within cme_window ticks ---
    if flare or (cme_eta >= 0.0 and cme_eta <= cme_window):
        duty = min(duty, storm_duty)

    # --- 6. survival mode ---
    if survival:
        duty = min(duty, survival_duty)

    # --- 7. cryo (no tanks on this kit; only acts if ullage is reported high) ---
    lox_u = telem.get("lox_ullage_kpa", 0.0)
    lh2_u = telem.get("lh2_ullage_kpa", 0.0)
    lch4_u = telem.get("lch4_ullage_kpa", 0.0)
    if lox_u == None:
        lox_u = 0.0
    if lh2_u == None:
        lh2_u = 0.0
    if lch4_u == None:
        lch4_u = 0.0
    max_ullage = max(lox_u, lh2_u, lch4_u)
    if max_ullage > 225.0 and batt > 0.30 and t_bus < 340.0:
        cmd["cryocooler_kw"] = clamp((max_ullage - 220.0) * 1.4, 8.0, 95.0)

    cmd["duty_cycle"] = duty
    mem["duty"] = duty
    return cmd
