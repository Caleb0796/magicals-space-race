import math


def rd(v, fallback):
    # None or NaN -> fallback. "v != v" is the NaN test that also works on ints and bools
    # (isnan() on an int raised on the server, KNOWN_ISSUES #13).
    if v == None:
        return fallback
    if v != v:
        return fallback
    return v


def step_site(telem, mem):
    # SZX-Beam-1 (frame_orbital + 2 solar_power_transmitter + 2 radiator) at leo_return.
    # Derived from site/compute_v2.py (edge-37272, stand-qualified): same evade / strike / loop
    # isolation / SEU / heater / battery / storm / survival / cryo ladder. Changes for beaming:
    # thermal derate starts at 335 K so a hot rig settles below the 345 K server throttle line,
    # softer battery ladder, NaN-safe reads, and the beam target stays with set_policy (not set here).
    # Parameters are locals (no module-level constants). Every telem read is .get with a default.
    risk_evade_pct = 1.2       # same as compute_v2 (official template); leo_return 18.5 -> evade
    health_survival = 0.2      # survival mode below this
    health_repair = 0.92       # auto_repair below this (uses co-located structural_parts)
    strike_drop = 0.05         # health drop in one tick treated as a debris strike
    t_nominal = 290.0          # K, assumed bus temp if never reported
    t_heat_on = 245.0          # K, heater on below (freeze < 218, battery derate < 238)
    t_heat_target = 252.0      # K
    t_derate_start = 335.0     # K, bus nominal 238..345; server throttles 345..410 (2R design <= 316 K)
    t_derate_slope = 0.03      # duty lost per K above t_derate_start (0 at ~368 K)
    t_hot_stop = 380.0         # K, beam off; runaway damage > 395 K
    batt_crit = 0.15
    batt_low = 0.30
    batt_eclipse = 0.45
    duty_crit = 0.25
    duty_low = 0.6
    duty_eclipse = 0.85
    duty_max = 1.0             # no overdrive (> 1.0 adds heat ^2 and wear ^2.6)
    cme_window = 2.0           # ticks; cme_eta_ticks == -1 means no CME
    storm_duty = 0.15
    survival_duty = 0.3
    beam_target_node = ""      # "" = leave policy target alone (Earth market); see ops/beam/design.md

    mem["n"] = mem.get("n", 0) + 1

    # --- readings, hold last known when missing or NaN ---
    t_bus = rd(telem.get("bus_temp_k", None), None)
    if t_bus == None:
        t_bus = mem.get("t_bus", t_nominal)
    else:
        mem["t_bus"] = t_bus

    batt = None
    kwh = rd(telem.get("battery_kwh", None), None)
    cap = rd(telem.get("battery_cap_kwh", None), None)
    if kwh != None and cap != None:
        if cap > 0.0:
            batt = kwh / cap
    if batt == None:
        pct = rd(telem.get("battery_pct", None), None)
        if pct != None:
            batt = pct / 100.0 if pct > 1.0 else pct
    if batt == None:
        batt = mem.get("batt", 1.0)
    else:
        mem["batt"] = batt

    health = rd(telem.get("health", None), None)
    if health == None:
        health = mem.get("health", 1.0)
    prev_health = mem.get("health", health)
    mem["health"] = health

    risk = rd(telem.get("collision_risk_pct", None), None)
    if risk == None:
        risk = mem.get("risk", 100.0)   # unknown risk -> evade (survival beats duty)
    else:
        mem["risk"] = risk

    flux = rd(telem.get("solar_flux", None), None)
    if flux == None:
        flux = mem.get("flux", 1.0)
    else:
        mem["flux"] = flux

    power_ratio = rd(telem.get("last_power_ratio", None), 1.0)

    cme_eta = rd(telem.get("cme_eta_ticks", -1.0), -1.0)
    flare = telem.get("flare_active", False) == True
    in_conj = telem.get("in_conjunction", False) == True
    sel = telem.get("sel_latched", False) == True
    seu = rd(telem.get("edac_seu_count", 0), 0)

    # --- 1. debris / conjunction: evade on any risk above the template threshold ---
    if prev_health - health > strike_drop:
        mem["strike_hold"] = 3
    hold = mem.get("strike_hold", 0)
    if hold > 0:
        mem["strike_hold"] = hold - 1
    survival = health < health_survival
    evade = in_conj or risk > risk_evade_pct or hold > 0 or survival

    # --- coolant loop leak isolation (KNOWN_ISSUES #3: loop A leaks 4-9 ticks after arrival) ---
    la = rd(telem.get("loop_a_kpa", 250.0), 250.0)
    lb = rd(telem.get("loop_b_kpa", 250.0), 250.0)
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
        "duty_cycle": duty_max,
        "heater_kw": 0.0,
        "cryocooler_kw": 0.0,
        "coolant_loop": loop_sel,
        "edac_scrub": seu > 0,
        "auto_repair": health < health_repair,
        "evade_conjunction": evade,
    }
    if beam_target_node != "":
        cmd["power_beam_target_node"] = beam_target_node

    # --- 2. radiation latch-up: power cycle, duty 0, return now (evade stays set) ---
    if sel:
        cmd["avionics_power_cycle"] = True
        cmd["duty_cycle"] = 0.0
        mem["duty"] = 0.0
        return cmd

    duty = duty_max

    # --- 3. thermal envelope ---
    if t_bus < t_heat_on:
        cmd["heater_kw"] = clamp((t_heat_target - t_bus) * 3.5, 5.0, 90.0)
        cmd["coolant_loop"] = "stowed"
    elif t_bus > t_derate_start:
        duty = clamp(duty_max - (t_bus - t_derate_start) * t_derate_slope, 0.0, duty_max)
        if t_bus >= t_hot_stop:
            duty = 0.0

    # --- 4. battery reserve (bus loads ~31 kW, battery only 170 kWh) ---
    if batt < batt_crit:
        duty = min(duty, duty_crit)
    elif batt < batt_low:
        duty = min(duty, duty_low)
    elif batt < batt_eclipse:
        if flux < 0.1 or power_ratio < 0.98:
            duty = min(duty, duty_eclipse)

    # --- 5. space weather: only on a real flare or a CME due within cme_window ticks ---
    if flare or (cme_eta >= 0.0 and cme_eta <= cme_window):
        duty = min(duty, storm_duty)

    # --- 6. survival mode ---
    if survival:
        duty = min(duty, survival_duty)

    # --- 7. cryo (no tanks on this kit; only acts if ullage is reported high) ---
    lox_u = rd(telem.get("lox_ullage_kpa", 0.0), 0.0)
    lh2_u = rd(telem.get("lh2_ullage_kpa", 0.0), 0.0)
    lch4_u = rd(telem.get("lch4_ullage_kpa", 0.0), 0.0)
    max_ullage = max(lox_u, lh2_u, lch4_u)
    if max_ullage > 225.0 and batt > 0.30 and t_bus < 340.0:
        cmd["cryocooler_kw"] = clamp((max_ullage - 220.0) * 1.4, 8.0, 95.0)

    cmd["duty_cycle"] = duty
    mem["duty"] = duty
    return cmd
