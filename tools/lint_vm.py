"""Pre-upload linter for Space Race onboard VM programs (ascent line).

    python tools/lint_vm.py <file> [--entry step|step_site] [--phase ascent|booster_landing|...]
    python tools/lint_vm.py --self-test

stdout: exactly one JSON line {"ok", "file", "sha256", "bytes", "entry", "phase", "errors", "warnings"}.
Exit 0 iff there are no errors.

Rules = the official cookbook lint (spacerace-docs/cookbooks__local-rk4-hitl-pipeline.md:
byte limit, entry def, forbidden syntax, is/is not, //= %= **=, imports) plus plan section 7/8
and acceptance row A8:
  - module level holds only `import math` and `def`s (no constants, no docstring)
  - no tuples, comprehensions, f-strings, sets, starred, walrus, decorators, async, bit ops
  - calls only to bare VM builtins, functions defined in this file, or x.get(key, default)
  - attribute access only math.pi / math.e / math.tau (math.sqrt etc. is a runtime error)
  - telem read only via telem.get("<documented key>", default); return keys/ranges per FLIGHT_VM_SPEC 2.2/3
  - range() in loops: int constants, at most 10 iterations per level
  - no undefined names, no keyword arguments, collection literals <= 256 elements
Stdlib only. Never relaxes a rule to let a file pass.
"""
import ast
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vm_shim import BUILTIN_NAMES, RETURN_KEYS, REQUIRED_KEYS, RANGES, BOOL_KEYS  # noqa: E402

MAX_BYTES = 24_576
MAX_COLLECTION = 256
MAX_RANGE = 10
MATH_CONSTS = {"pi", "e", "tau"}

# FLIGHT_VM_SPEC 2.1 (= plan section 8)
FLIGHT_KEYS = {
    "phase", "body_id", "t", "alt_m", "r_m", "body_radius_m", "body_mu_m3_s2", "body_g_ms2", "gravity_ms2",
    "local_g_ms2", "rot_vel_ms", "escape_vel_ms", "target_alt_m", "downrange_m", "pad_error_m", "v_radial_ms",
    "v_tangential_ms", "v_rel_tangential_ms", "v_surface_ms", "v_air_ms", "wind_shear_ms", "orbital_speed_ms",
    "speed_ms",
    "mach", "dyn_pressure_pa", "max_q_limit_pa", "aoa_deg", "atm_pressure_pa", "heat_flux_wm2",
    "convective_heat_wm2", "radiative_heat_wm2", "ablator_remaining_t", "g_load", "mass_t", "stage_idx",
    "stage_fuel_t", "engine_count", "single_engine_thrust_kn", "min_throttle", "max_thrust_kn", "isp_eff_s",
    "nozzle_eps", "fairing_attached",
    "max_touchdown_speed_ms", "chutes_deployed", "chute_max_mass_t", "terrain_slope_deg", "boulder_hazard",
    "anchor_required_above_ms", "anchor_grapple_armed", "rel_x_m", "rel_y_m", "rel_vx_ms", "rel_vy_ms",
    "range_m", "closing_speed_ms", "cone_angle_deg", "mean_motion_rad_s", "max_rcs_accel_ms2", "rcs_fuel_t",
}
# documented as NOT present in telem (spec 2.1 + plan section 8)
ABSENT_KEYS = {"apoapsis_m", "periapsis_m", "eccentricity", "altitude_m", "stage", "twr_local", "stopping_dist_m",
               "target_orb_vel_ms", "max_accel_ms2", "mars_retro_required"}

# FLIGHT_VM_SPEC 3
COMMODITIES = {"avionics", "lch4", "lh2", "lox", "metals", "pgms", "rare_earths", "refined_rare", "regolith", "rp1",
               "silicon", "structural_parts", "thorium_isotopes", "water_ice", "xenon", "zblan_fiber",
               "zero_g_biopharma", "zero_g_semiconductors"}
DEPOSITS = {"regolith", "water_ice", "rare_earths", "thorium_isotopes", "pgms"}
SITE_KEYS = {
    "tick", "node_id", "in_transit", "solar_flux", "ticks_to_lighting_change", "env_temp_k", "ambient_temp_k",
    "bus_temp_k", "solar_gen_kw", "nuclear_gen_kw", "base_draw_kw", "recipe_energy_mult", "full_duty_draw_kw",
    "heat_gen_kw", "heat_reject_kw", "battery_kwh", "battery_cap_kwh", "battery_pct", "last_power_ratio",
    "last_thermal_ratio",
    "loop_a_kpa", "loop_b_kpa", "coolant_loop_cmd", "heater_kw_cmd", "cryocooler_kw_cmd", "lox_ullage_kpa",
    "lh2_ullage_kpa", "lch4_ullage_kpa", "fuel_lox_t", "fuel_lh2_t", "fuel_lch4_t", "drill_rpm",
    "drill_bit_temp_k", "auger_glaze_mm", "auger_motor_amps", "stack_fouling", "stack_temp_k", "cell_voltage_v",
    "solar_dust_coat", "gimbal_az_deg", "edac_seu_count", "sel_latched", "health", "tps_integrity",
    "repair_parts_needed_t", "flare_active", "cme_eta_ticks", "in_conjunction", "has_active_fault",
    "anomaly_code", "fault_stress", "recipe_streak", "orbital_debris_t", "collision_risk_pct", "public_beacon",
    "storage_used_t", "storage_cap_t",
} | {"inv_" + c for c in COMMODITIES} | {"dep_" + d for d in DEPOSITS}
SITE_RETURN_KEYS = {"duty_cycle", "enabled", "priority", "recipe", "extract_target", "power_beam_target_node",
                    "auto_repair", "repair_kw", "heater_kw", "cryocooler_kw", "coolant_loop", "drill_rpm",
                    "bakeout_kw", "purge_valve_open", "eds_dust_sweep_kw", "gimbal_dither", "edac_scrub",
                    "avionics_power_cycle", "evade_conjunction", "vent"}
SITE_RANGES = {"duty_cycle": (0.0, 1.5), "priority": (1, 5), "repair_kw": (0.0, float("inf")),
               "heater_kw": (0.0, 150.0), "cryocooler_kw": (0.0, 120.0), "drill_rpm": (-120.0, 180.0),
               "bakeout_kw": (0.0, 50.0), "eds_dust_sweep_kw": (0.0, 25.0)}
SITE_BOOL_KEYS = {"enabled", "auto_repair", "purge_valve_open", "gimbal_dither", "edac_scrub",
                  "avionics_power_cycle", "evade_conjunction"}

FORBIDDEN = {
    "Lambda": "lambda", "ClassDef": "class", "Try": "try/except", "TryStar": "try/except*", "With": "with",
    "AsyncWith": "async with", "Global": "global", "Nonlocal": "nonlocal", "Delete": "del", "Assert": "assert",
    "Yield": "yield", "YieldFrom": "yield from", "Await": "await", "AsyncFunctionDef": "async def",
    "AsyncFor": "async for", "Raise": "raise", "ListComp": "list comprehension", "SetComp": "set comprehension",
    "DictComp": "dict comprehension", "GeneratorExp": "generator expression", "JoinedStr": "f-string",
    "Set": "set literal", "Starred": "starred expression", "NamedExpr": "walrus :=", "Match": "match",
    "Tuple": "tuple (use a list)", "ImportFrom": "'from ... import' (use 'import math')",
}
BAD_BINOPS = (ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift, ast.MatMult)
OK_AUG = (ast.Add, ast.Sub, ast.Mult, ast.Div)


def _const_num(node):
    """Numeric value of a literal (incl. unary +/-), else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _const_num(node.operand)
        if v is not None:
            return -v if isinstance(node.op, ast.USub) else v
    return None


def _const_int(node):
    v = _const_num(node)
    return v if isinstance(v, int) else None


class Linter:
    def __init__(self, src, entry=None, phase=None):
        self.src = src
        self.errors = []
        self.warnings = []
        self.entry = entry
        self.phase = phase

    def err(self, node, msg):
        self.errors.append("L%s: %s" % (getattr(node, "lineno", "?"), msg))

    def warn(self, node, msg):
        self.warnings.append("L%s: %s" % (getattr(node, "lineno", "?"), msg))

    # ------------------------------------------------------------------ main
    def run(self):
        nbytes = len(self.src.encode("utf-8"))
        if nbytes > MAX_BYTES:
            self.errors.append("source is %d bytes > %d" % (nbytes, MAX_BYTES))
        try:
            self.src.encode("ascii")
        except UnicodeEncodeError:
            self.warnings.append("source has non-ASCII characters (keep it ASCII to be safe)")
        try:
            tree = ast.parse(self.src)
        except SyntaxError as e:
            self.errors.append("L%s: syntax error: %s" % (e.lineno, e.msg))
            return
        self.defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        # module-level names are already errors; keep them out of "undefined name" noise
        self.module_names = {t.id for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign))
                             for t in ast.walk(n) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}
        if self.entry is None:
            self.entry = "step" if "step" in self.defs or "step_site" not in self.defs else "step_site"
        if self.phase is None:
            self.phase = "site" if self.entry == "step_site" else "ascent"
        if self.phase != "site" and self.phase not in RETURN_KEYS:
            self.errors.append("unknown phase %r" % self.phase)
            return
        if self.entry not in self.defs:
            self.errors.append("missing top-level entry point: def %s(telem, mem):" % self.entry)
        self.has_import_math = False
        self.module_level(tree)
        self.walk_nodes(tree)
        for fn in self.defs.values():
            self.function(fn)
        if self.entry in self.defs:
            self.returns(self.defs[self.entry])

    def module_level(self, tree):
        for n in tree.body:
            if isinstance(n, ast.FunctionDef):
                continue
            if isinstance(n, ast.Import):
                if all(a.name == "math" and a.asname is None for a in n.names):
                    self.has_import_math = True
                    continue
                self.err(n, "only 'import math' is permitted")
                continue
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                self.err(n, "module-level docstring/string not allowed (use # comments)")
            elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                self.err(n, "module-level constant/assignment not allowed; make it a local in step()")
            else:
                self.err(n, "module level may hold only 'import math' and def (found %s)" % type(n).__name__)

    # ------------------------------------------------------------ syntax walk
    def walk_nodes(self, tree):
        parents = {}
        for p in ast.walk(tree):
            for c in ast.iter_child_nodes(p):
                parents[c] = p
        self.parents = parents
        for n in ast.walk(tree):
            name = type(n).__name__
            if name in FORBIDDEN:
                self.err(n, "unsupported VM syntax: %s" % FORBIDDEN[name])
            elif isinstance(n, ast.Compare):
                if any(isinstance(op, (ast.Is, ast.IsNot)) for op in n.ops):
                    self.err(n, "use == None / != None instead of is / is not")
            elif isinstance(n, ast.AugAssign):
                if not isinstance(n.op, OK_AUG):
                    self.err(n, "augmented %s not supported (only += -= *= /=)" % type(n.op).__name__)
            elif isinstance(n, ast.BinOp):
                if isinstance(n.op, BAD_BINOPS):
                    self.err(n, "operator %s not in VM grammar" % type(n.op).__name__)
            elif isinstance(n, ast.UnaryOp):
                if isinstance(n.op, ast.Invert):
                    self.err(n, "operator ~ not in VM grammar")
            elif isinstance(n, ast.Import):
                if any(a.name != "math" or a.asname is not None for a in n.names):
                    self.err(n, "only 'import math' is permitted")
            elif isinstance(n, ast.FunctionDef):
                if n.decorator_list:
                    self.err(n, "decorators not supported")
                a = n.args
                if a.defaults or a.kw_defaults:
                    self.warn(n, "default argument values in def %s (not listed in VM grammar)" % n.name)
                if a.vararg or a.kwarg or a.kwonlyargs or getattr(a, "posonlyargs", []):
                    self.err(n, "*args/**kwargs/keyword-only args not supported in def %s" % n.name)
                if n.returns is not None or any(x.annotation is not None for x in a.args):
                    self.err(n, "type annotations not in VM grammar (def %s)" % n.name)
            elif isinstance(n, ast.AnnAssign):
                self.err(n, "annotated assignment not in VM grammar")
            elif isinstance(n, ast.While):
                self.warn(n, "while loop: iteration count not statically bounded (4,000 ops/step budget)")
            elif isinstance(n, ast.Slice):
                self.warn(n, "slicing not listed in VM grammar")
            elif isinstance(n, ast.List) and len(n.elts) > MAX_COLLECTION:
                self.err(n, "list literal has %d > %d elements" % (len(n.elts), MAX_COLLECTION))
            elif isinstance(n, ast.Dict):
                if len(n.keys) > MAX_COLLECTION:
                    self.err(n, "dict literal has %d > %d entries" % (len(n.keys), MAX_COLLECTION))
                if any(k is None for k in n.keys):
                    self.err(n, "dict unpacking ** not supported")
            elif isinstance(n, ast.Call):
                self.call(n)
            elif isinstance(n, ast.Attribute):
                self.attribute(n)
            elif isinstance(n, ast.For):
                if n.orelse:
                    self.err(n, "for ... else not in VM grammar")
            if isinstance(n, ast.While) and n.orelse:
                self.err(n, "while ... else not in VM grammar")

    def call(self, n):
        if n.keywords:
            self.err(n, "keyword arguments not supported in calls")
        f = n.func
        if isinstance(f, ast.Name):
            if f.id == "range":
                self.range_call(n)
            elif f.id not in BUILTIN_NAMES and f.id not in self.defs:
                self.err(n, "call to %s: not a VM builtin or a def in this file" % f.id)
        elif isinstance(f, ast.Attribute):
            if f.attr != "get":
                if isinstance(f.value, ast.Name) and f.value.id == "math":
                    self.err(n, "math.%s() is not a VM builtin; use bare %s()" % (f.attr, f.attr))
                else:
                    self.err(n, "method call .%s() not supported (only dict.get(key, default))" % f.attr)
            elif len(n.args) != 2:
                self.err(n, ".get() needs exactly (key, default)")
        else:
            self.err(n, "call target %s not supported" % type(f).__name__)

    def attribute(self, n):
        parent = self.parents.get(n)
        if isinstance(parent, ast.Call) and parent.func is n:
            return  # judged in call()
        if isinstance(n.value, ast.Name) and n.value.id == "math":
            if n.attr not in MATH_CONSTS:
                self.err(n, "math.%s not available (math exposes only pi, e, tau)" % n.attr)
            elif not self.has_import_math:
                self.warn(n, "math.%s used without 'import math'" % n.attr)
        else:
            self.err(n, "attribute access .%s not supported" % n.attr)

    def range_call(self, n):
        vals = [_const_int(a) for a in n.args]
        if not n.args or len(n.args) > 3 or any(v is None for v in vals):
            self.err(n, "range() arguments must be int literals (iteration count statically known)")
            return
        if len(vals) == 3 and vals[2] == 0:
            self.err(n, "range() step 0")
            return
        cnt = len(range(*vals))
        if cnt > MAX_RANGE:
            self.err(n, "range() runs %d iterations > %d per level" % (cnt, MAX_RANGE))
        parent = self.parents.get(n)
        if not (isinstance(parent, ast.For) and parent.iter is n):
            self.warn(n, "range() used outside a for-loop header")

    # ------------------------------------------------------- per function
    def function(self, fn):
        params = [a.arg for a in fn.args.args]
        if fn.name == self.entry and len(params) != 2:
            self.err(fn, "entry %s must take exactly (telem, mem)" % fn.name)
        local = set(params)
        for n in ast.walk(fn):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                local.add(n.id)
            elif isinstance(n, ast.FunctionDef) and n is not fn:
                local.add(n.name)
                local.update(a.arg for a in n.args.args)
                self.warn(n, "nested def %s inside %s" % (n.name, fn.name))
        known = local | set(self.defs) | set(BUILTIN_NAMES) | {"math"} | self.module_names
        telem_names = {"telem"}
        if fn.name == self.entry and params:
            telem_names.add(params[0])
        telem_names &= set(params)
        keyset = SITE_KEYS if self.phase == "site" else FLIGHT_KEYS
        for n in ast.walk(fn):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                if n.id not in known:
                    self.err(n, "undefined name %s" % n.id)
                elif n.id == "math" and not self.has_import_math:
                    pass  # reported once via attribute()
            elif isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name) and f.id == fn.name:
                    self.warn(n, "recursion in %s (VM max depth 16)" % fn.name)
                if (isinstance(f, ast.Attribute) and f.attr == "get" and isinstance(f.value, ast.Name)
                        and f.value.id in telem_names and n.args):
                    k = n.args[0]
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        if k.value in ABSENT_KEYS:
                            self.err(n, "telem key %r is not provided (derive it via vis-viva)" % k.value)
                        elif k.value not in keyset:
                            self.err(n, "telem key %r not in the documented %s key list"
                                     % (k.value, "site" if self.phase == "site" else "flight"))
                    else:
                        self.warn(n, "telem.get with non-literal key (not checkable)")
            elif isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id in telem_names:
                self.err(n, "telem[...] subscript: use telem.get(key, default)")

    # ------------------------------------------------------- return dicts
    def returns(self, fn):
        if self.phase == "site":
            allowed, required, ranges, bools = SITE_RETURN_KEYS, set(), SITE_RANGES, SITE_BOOL_KEYS
        else:
            allowed = RETURN_KEYS[self.phase]
            required = REQUIRED_KEYS[self.phase]
            ranges = dict(RANGES[self.phase])
            bools = BOOL_KEYS
        # dict literals assigned to names, and name["k"] = v stores, inside the entry function
        built = {}
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name) and isinstance(n.value, ast.Dict):
                        built.setdefault(t.id, []).append(("dict", n.value))
                    elif (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                          and t.value.id not in ("mem",)):
                        built.setdefault(t.value.id, []).append(("store", t, n.value))
        rets = [n for n in ast.walk(fn) if isinstance(n, ast.Return)]
        if not rets:
            self.err(fn, "%s never returns a command dict" % fn.name)
        for r in rets:
            v = r.value
            if v is None or (isinstance(v, ast.Constant) and v.value is None):
                self.err(r, "%s returns None; must return a command dict" % fn.name)
            elif isinstance(v, ast.Dict):
                keys = self.dict_keys(v, allowed, ranges, bools)
                if keys is not None:
                    for k in sorted(required - keys):
                        self.err(r, "return dict missing required key %r" % k)
            elif isinstance(v, ast.Name) and v.id in built and any(b[0] == "dict" for b in built[v.id]):
                keys = set()
                checkable = True
                for b in built[v.id]:
                    if b[0] == "dict":
                        ks = self.dict_keys(b[1], allowed, ranges, bools)
                        if ks is None:
                            checkable = False
                        else:
                            keys |= ks
                    else:
                        t, val = b[1], b[2]
                        kn = t.slice
                        if isinstance(kn, ast.Constant) and isinstance(kn.value, str):
                            keys.add(kn.value)
                            self.key_value(t, kn.value, val, allowed, ranges, bools)
                        else:
                            self.warn(t, "non-literal key stored into returned dict %s" % v.id)
                if checkable:
                    for k in sorted(required - keys):
                        self.err(r, "returned dict %s never gets required key %r" % (v.id, k))
            elif isinstance(v, (ast.List, ast.Constant, ast.BinOp, ast.Compare, ast.BoolOp)):
                self.err(r, "%s must return a dict" % fn.name)
            else:
                self.warn(r, "return value of %s not statically checkable" % fn.name)

    def dict_keys(self, d, allowed, ranges, bools):
        keys = set()
        ok = True
        for k, val in zip(d.keys, d.values):
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                keys.add(k.value)
                self.key_value(k, k.value, val, allowed, ranges, bools)
            else:
                ok = False
                self.warn(d, "non-literal key in returned dict")
        return keys if ok else None

    def key_value(self, node, key, val, allowed, ranges, bools):
        if key not in allowed:
            self.err(node, "return key %r not valid for phase %s (allowed: %s)"
                     % (key, self.phase, ", ".join(sorted(allowed))))
            return
        num = _const_num(val)
        if key == "throttle" and num is not None and not (num == 0 or 0.32 <= num <= 1.0):
            self.err(node, "throttle literal %r must be 0 or 0.32..1" % num)
        if key in ranges and num is not None:
            lo, hi = ranges[key]
            if not (lo <= num <= hi):
                self.err(node, "%s literal %r outside %s..%s" % (key, num, lo, hi))
        if key in bools and isinstance(val, ast.Constant) and not isinstance(val.value, bool):
            self.err(node, "%s literal %r must be True/False" % (key, val.value))


def lint_source(src, entry=None, phase=None):
    L = Linter(src, entry, phase)
    L.run()
    return L


def lint_file(path, entry=None, phase=None):
    with open(path, "rb") as f:
        raw = f.read()
    try:
        src = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"ok": False, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                "entry": entry, "phase": phase, "errors": ["source is not valid UTF-8"], "warnings": []}
    L = lint_source(src, entry, phase)
    return {"ok": not L.errors, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "entry": L.entry, "phase": L.phase, "errors": L.errors, "warnings": L.warnings}


# ------------------------------------------------------------------ self-test
LEGAL = '''# legal flight program (self-test)
def bad(x):
    if x == None:
        return True
    return isnan(x) or isinf(x)


def step(telem, mem):
    lock_thr = 0.0
    if mem.get("seco", 0) == 1:
        return {"throttle": lock_thr, "pitch_deg": 0.0}
    r = telem.get("r_m", None)
    if bad(r) or r <= 0.0:
        return {"throttle": mem.get("lt", 1.0), "pitch_deg": mem.get("lp", 90.0)}
    acc = 0.0
    for i in range(3):
        acc += i * math.pi
    out = {"throttle": 1.0, "pitch_deg": degrees(asin(clamp(0.5, -0.35, 0.75)))}
    if telem.get("stage_fuel_t", 999.0) <= 3.0:
        out["stage_sep"] = True
    mem["lt"] = out["throttle"]
    return out
'''
ILLEGAL = [
    ("module constant", "K = 1.0\ndef step(telem, mem):\n    return {'throttle': K, 'pitch_deg': 0.0}\n",
     "module-level constant"),
    ("math.sqrt", "def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': math.sqrt(4.0)}\n",
     "math.sqrt()"),
    ("tuple", "def step(telem, mem):\n    a, b = [1.0, 2.0]\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n",
     "tuple"),
    ("telem subscript", "def step(telem, mem):\n    r = telem['r_m']\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n",
     "subscript"),
    ("unknown telem key", "def step(telem, mem):\n    a = telem.get('apoapsis_m', 0.0)\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "apoapsis_m"),
    ("throttle literal", "def step(telem, mem):\n    return {'throttle': 0.1, 'pitch_deg': 0.0}\n", "throttle literal"),
    ("pitch literal", "def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 120.0}\n", "pitch_deg literal"),
    ("missing pitch", "def step(telem, mem):\n    return {'throttle': 1.0}\n", "missing required key 'pitch_deg'"),
    ("bad return key", "def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 0.0, 'thrust': 1}\n",
     "return key 'thrust'"),
    ("is None", "def step(telem, mem):\n    x = None\n    if x is None:\n        x = 1\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "is / is not"),
    ("range too long", "def step(telem, mem):\n    s = 0\n    for i in range(20):\n        s += i\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "iterations"),
    ("range non-const", "def step(telem, mem):\n    n = 3\n    for i in range(n):\n        pass\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "int literals"),
    ("undefined name", "def step(telem, mem):\n    return {'throttle': thr, 'pitch_deg': 0.0}\n", "undefined name thr"),
    ("print", "def step(telem, mem):\n    print(1)\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "call to print"),
    ("list.append", "def step(telem, mem):\n    a = []\n    a.append(1)\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n",
     ".append()"),
    ("keyword arg", "def step(telem, mem):\n    x = round(1.25, ndigits=1)\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "keyword"),
    ("get one arg", "def step(telem, mem):\n    x = telem.get('r_m')\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n",
     "exactly (key, default)"),
    ("lambda", "def step(telem, mem):\n    f = lambda x: x\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "lambda"),
    ("try", "def step(telem, mem):\n    try:\n        x = 1\n    except Exception:\n        x = 2\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "try"),
    ("mod aug", "def step(telem, mem):\n    x = 5\n    x %= 2\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n",
     "augmented Mod"),
    ("import os", "import os\ndef step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "import math"),
    ("module docstring", "'''doc'''\ndef step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n",
     "docstring"),
    ("no entry", "def go(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "missing top-level entry"),
    ("comprehension", "def step(telem, mem):\n    a = [i for i in range(3)]\n"
     "    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "comprehension"),
    ("f-string", "def step(telem, mem):\n    s = f'{1}'\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n", "f-string"),
    ("returned var bad store", "def step(telem, mem):\n    out = {'throttle': 1.0, 'pitch_deg': 0.0}\n"
     "    out['stage_sep'] = 1\n    return out\n", "True/False"),
    ("too big", "def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 0.0}\n" + "#" * 24600 + "\n",
     "bytes >"),
]


def self_test():
    cases = []
    L = lint_source(LEGAL)
    cases.append({"name": "legal flight program", "expect": "ok", "errors": L.errors,
                  "pass": not L.errors})
    for name, src, needle in ILLEGAL:
        L = lint_source(src)
        hit = any(needle in e for e in L.errors)
        cases.append({"name": name, "expect": needle, "errors": L.errors[:3], "pass": hit})
    ok = all(c["pass"] for c in cases)
    failed = [c for c in cases if not c["pass"]]
    print(json.dumps({"ok": ok, "self_test": True, "cases": len(cases), "failed": failed}))
    return 0 if ok else 1


def main(argv):
    if "--self-test" in argv:
        return self_test()
    entry = phase = None
    files = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--entry":
            entry = argv[i + 1]
            i += 2
        elif a == "--phase":
            phase = argv[i + 1]
            i += 2
        else:
            files.append(a)
            i += 1
    if len(files) != 1:
        print(json.dumps({"ok": False, "errors": ["usage: python tools/lint_vm.py <file> [--entry E] [--phase P]"]}))
        return 2
    try:
        res = lint_file(files[0], entry, phase)
    except OSError as e:
        res = {"ok": False, "file": files[0], "sha256": None, "bytes": None, "entry": entry, "phase": phase,
               "errors": ["cannot read file: %s" % e], "warnings": []}
    print(json.dumps(res))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
