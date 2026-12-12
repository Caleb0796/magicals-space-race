import math


def step_site(telem, mem):
    # Safe-hold FDIR for a Starter Lifter Mk-I left in orbit (heat_reject ~15 kW, battery 60 kWh,
    # solar 4.48 kW, cryo propellant onboard). Official FDIR template, hardened: every telem read
    # is .get with a sane default; a missing reading holds the last known value from mem.
    # Power is tiny (one tick = 8.64 h), so cryocooler and heater are capped by the solar surplus
    # and ullage is kept < 285 kPa by venting vapor instead. Parameters are locals.
    risk_evade_pct = 1.2       # official template threshold
    health_survival = 0.2
    health_repair = 0.92
    strike_drop = 0.05
    t_nominal = 290.0
    t_heat_on = 245.0
    t_heat_target = 252.0
    t_hot = 332.0
    t_runaway = 360.0
    heater_max_kw = 4.0
    solar_nominal_kw = 4.48
    base_draw_default_kw = 1.0
    ullage_cool_kpa = 225.0
    ullage_vent_kpa = 260.0
    vent_t_per_kpa = 0.02
    vent_max_t = 0.3
    batt_crit = 0.25
    batt_low = 0.45
    cme_window = 2.0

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
        risk = mem.get("risk", 100.0)   # unknown risk -> evade
    else:
        mem["risk"] = risk

    flux = telem.get("solar_flux", None)
    if flux == None:
        flux = mem.get("flux", 1.0)
    else:
        mem["flux"] = flux

    solar_kw = telem.get("solar_gen_kw", None)
    if solar_kw == None:
        solar_kw = mem.get("solar_kw", solar_nominal_kw * 0.66)
    else:
        mem["solar_kw"] = solar_kw
    base_kw = telem.get("base_draw_kw", None)
    if base_kw == None:
        base_kw = mem.get("base_kw", base_draw_default_kw)
    else:
        mem["base_kw"] = base_kw
    surplus_kw = max(0.0, solar_kw - base_kw)

    cme_eta = telem.get("cme_eta_ticks", -1.0)
    if cme_eta == None:
        cme_eta = -1.0
    flare = telem.get("flare_active", False) == True
    in_conj = telem.get("in_conjunction", False) == True
    sel = telem.get("sel_latched", False) == True
    seu = telem.get("edac_seu_count", 0)
    if seu == None:
        seu = 0

    # --- 1. debris / conjunction ---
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

    # --- 2. radiation latch-up ---
    if sel:
        cmd["avionics_power_cycle"] = True
        cmd["duty_cycle"] = 0.0
        return cmd

    duty = 1.0

    # --- 3. load shed: storm, battery ---
    if flare or (cme_eta >= 0.0 and cme_eta <= cme_window):
        duty = 0.15
    elif batt < batt_crit:
        duty = 0.10
    elif batt < batt_low and flux < 0.1:
        duty = 0.35
    if survival:
        duty = min(duty, 0.3)

    # --- 4. thermal envelope 245..335 K, heater capped by solar surplus ---
    if t_bus < t_heat_on:
        heat_cap = min(heater_max_kw, surplus_kw)
        if t_bus < 225.0:
            heat_cap = heater_max_kw   # freeze < 218 K beats battery
        if heat_cap > 0.2:
            cmd["heater_kw"] = clamp((t_heat_target - t_bus) * 0.5, 0.2, heat_cap)
        cmd["coolant_loop"] = "stowed"
    elif t_bus > t_hot:
        duty = min(duty, 0.45 if t_bus < t_runaway else 0.0)
        cmd["coolant_loop"] = "dual"

    # --- 5. cryo: small cryocooler only from solar surplus when cool; else vent vapor ---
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
    if max_ullage > ullage_cool_kpa and batt > 0.6 and t_bus < 320.0:
        cryo_cap = surplus_kw - cmd["heater_kw"]
        if cryo_cap > 0.5:
            cmd["cryocooler_kw"] = clamp((max_ullage - 220.0) * 0.1, 0.5, cryo_cap)
    lox_t = telem.get("fuel_lox_t", 1.0)
    lh2_t = telem.get("fuel_lh2_t", 1.0)
    lch4_t = telem.get("fuel_lch4_t", 1.0)
    if lox_t == None:
        lox_t = 1.0
    if lh2_t == None:
        lh2_t = 1.0
    if lch4_t == None:
        lch4_t = 1.0
    vent = {}
    if lox_u > ullage_vent_kpa and lox_t > 0.1:
        vent["lox"] = min(vent_max_t, (lox_u - ullage_vent_kpa + 1.0) * vent_t_per_kpa)
    if lh2_u > ullage_vent_kpa and lh2_t > 0.1:
        vent["lh2"] = min(vent_max_t, (lh2_u - ullage_vent_kpa + 1.0) * vent_t_per_kpa)
    if lch4_u > ullage_vent_kpa and lch4_t > 0.1:
        vent["lch4"] = min(vent_max_t, (lch4_u - ullage_vent_kpa + 1.0) * vent_t_per_kpa)
    if len(vent) > 0:
        cmd["vent"] = vent

    cmd["duty_cycle"] = duty
    return cmd
