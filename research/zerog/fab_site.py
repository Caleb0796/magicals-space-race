import math


def step_site(telem, mem):
    # MagicalS zero-g fab (frame_orbital + shipyard_core + solar_array + radiator) at sso_polar.
    # Runs the best recipe the node inventory can feed (biopharma > zblan > semiconductors).
    # Vibration-sensitive recipes need undisturbed microgravity, so while inputs remain we do NOT
    # evade on the background risk index (sso_polar sits at 100%); we evade only on an actual
    # conjunction, a debris strike (health drop), or low health. Once inputs are gone we stop
    # production and evade every tick. If an evade tick is seen to still produce output, the
    # program learns that (mem "evade_ok") and evades freely from then on.
    risk_evade_pct = 1.2       # FDIR template threshold, used only when not producing
    health_floor = 0.45        # below this, survival beats production
    health_survival = 0.2
    health_repair = 0.92
    strike_drop = 0.04         # health drop in one tick treated as a strike
    t_nominal = 285.0
    t_heat_on = 248.0          # battery derate < 238 K, freeze < 218 K
    t_heat_target = 258.0
    t_derate_start = 335.0     # thermal throttle 345..410; runaway > 395
    t_hot_stop = 375.0
    batt_crit = 0.12
    batt_low = 0.25
    cme_window = 2.0
    storm_duty = 0.3
    run_duty = 1.0             # no overdrive (wear exponent 2.6, heat exponent 2.0)
    min_batches = 0.04

    mem["n"] = mem.get("n", 0) + 1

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
        risk = mem.get("risk", 100.0)
    else:
        mem["risk"] = risk

    cme_eta = telem.get("cme_eta_ticks", -1.0)
    if cme_eta == None:
        cme_eta = -1.0
    flare = telem.get("flare_active", False) == True
    in_conj = telem.get("in_conjunction", False) == True
    sel = telem.get("sel_latched", False) == True
    seu = telem.get("edac_seu_count", 0)
    if seu == None:
        seu = 0

    # --- inventory: which recipe can we still feed? ---
    rr = telem.get("inv_refined_rare", None)
    si = telem.get("inv_silicon", None)
    wi = telem.get("inv_water_ice", None)
    recipe = mem.get("recipe", "zero_g_biopharma")
    batches = 1.0
    if rr != None and si != None and wi != None:
        b_bio = min(rr / 0.25, si / 0.2, wi / 0.8)
        b_zb = min(rr / 0.45, si / 0.7)
        b_semi = min(rr / 0.35, si / 0.9)
        if b_bio >= min_batches:
            recipe = "zero_g_biopharma"
            batches = b_bio
        elif b_zb >= min_batches:
            recipe = "zblan_optical_fiber"
            batches = b_zb
        elif b_semi >= min_batches:
            recipe = "fabricate_zero_g_semiconductors"
            batches = b_semi
        else:
            batches = 0.0
    elif mem.get("done", 0) == 1:
        batches = 0.0
    producing = batches >= min_batches
    if not producing:
        mem["done"] = 1
    mem["recipe"] = recipe

    # --- output tracking: did the last evade tick still produce? ---
    out = telem.get("inv_zero_g_biopharma", 0.0)
    o2 = telem.get("inv_zblan_fiber", 0.0)
    o3 = telem.get("inv_zero_g_semiconductors", 0.0)
    if out == None:
        out = 0.0
    if o2 == None:
        o2 = 0.0
    if o3 == None:
        o3 = 0.0
    total_out = out + o2 + o3
    prev_out = mem.get("out", total_out)
    mem["out"] = total_out
    # need two evade ticks in a row (output may post one tick late) before trusting it
    if mem.get("last_evade", 0) == 1 and mem.get("last_evade2", 0) == 1 and total_out > prev_out + 0.001:
        mem["evade_ok"] = 1
    if mem.get("last_evade", 0) == 0 and producing and total_out <= prev_out + 0.0001:
        mem["stall"] = mem.get("stall", 0) + 1
    elif total_out > prev_out + 0.0001:
        mem["stall"] = 0

    # --- evasion: weigh microgravity against debris ---
    if prev_health - health > strike_drop:
        mem["strike_hold"] = 2
    hold = mem.get("strike_hold", 0)
    if hold > 0:
        mem["strike_hold"] = hold - 1
    survival = health < health_survival
    if producing and mem.get("evade_ok", 0) == 0:
        evade = in_conj or hold > 0 or health < health_floor
    else:
        evade = in_conj or risk > risk_evade_pct or hold > 0 or survival
    mem["last_evade2"] = mem.get("last_evade", 0)
    mem["last_evade"] = 1 if evade else 0

    # --- coolant loop leak isolation ---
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
    a_bad = la < 220.0 or la < prev_la - 4.0
    b_bad = lb < 220.0 or lb < prev_lb - 4.0
    if a_bad and not b_bad:
        loop_sel = "loop_b"
    elif b_bad and not a_bad:
        loop_sel = "loop_a"
    mem["loop_sel"] = loop_sel

    cmd = {
        "enabled": True,
        "recipe": recipe,
        "priority": 1,
        "duty_cycle": 0.0,
        "heater_kw": 0.0,
        "cryocooler_kw": 0.0,
        "coolant_loop": loop_sel,
        "edac_scrub": seu > 0,
        "auto_repair": health < health_repair,
        "evade_conjunction": evade,
    }

    # --- radiation latch-up: power cycle, duty 0, return now ---
    if sel:
        cmd["avionics_power_cycle"] = True
        mem["duty"] = 0.0
        return cmd

    duty = run_duty if producing else 0.0

    # --- thermal: expect a cold bus (~35 kW heat vs ~196 kW rejection) ---
    if t_bus < t_heat_on:
        cmd["heater_kw"] = clamp((t_heat_target - t_bus) * 3.0, 4.0, 60.0)
        cmd["coolant_loop"] = "stowed"
    elif t_bus > t_derate_start:
        duty = min(duty, clamp(1.0 - (t_bus - t_derate_start) * 0.025, 0.0, 1.0))
        if t_bus >= t_hot_stop:
            duty = 0.0

    # --- battery reserve ---
    if batt < batt_crit:
        duty = min(duty, 0.2)
        cmd["heater_kw"] = min(cmd["heater_kw"], 10.0)
    elif batt < batt_low:
        duty = min(duty, 0.6)

    # --- space weather ---
    if flare or (cme_eta >= 0.0 and cme_eta <= cme_window):
        duty = min(duty, storm_duty)

    if survival:
        duty = min(duty, 0.3)

    cmd["duty_cycle"] = duty
    mem["duty"] = duty
    return cmd
