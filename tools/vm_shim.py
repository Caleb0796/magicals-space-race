"""Local stand-in for the Space Race onboard VM builtins (FLIGHT_VM_SPEC.md section 1-2).

Adapted from the launch lab's sim/vm_runner.py. Stdlib only. Imported by the twin line
and by tools/frames.py; keep the API small and stable:

    SAFE                      dict of the VM builtins, bound to bare names
    VM_MATH                   `math` as the VM exposes it: only pi, e, tau
    load(src, entry="step")   compile source with ONLY those builtins, return the entry fn
    load_file(path, entry)    same, from a file path
    check_return(out, phase, engine_count=None) -> list[str]   return-dict violations (2.2)
    OpCounter(fn)             wraps a step fn, counts executed bytecode ops (approximate)

Anything not in SAFE (print, str, math.sqrt, list.append, ...) raises at runtime here,
as it would on the server (where a runtime error is still billed).
"""
import math
import sys
import types

BUILTIN_NAMES = ["abs", "fabs", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
                 "exp", "log", "log10", "pow", "floor", "ceil", "round", "radians", "degrees", "clamp",
                 "min", "max", "sum", "len", "int", "float", "bool", "isnan", "isinf", "range"]
MATH_CONSTS = ["pi", "e", "tau"]


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


SAFE = {"abs": abs, "fabs": math.fabs, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
        "asin": math.asin, "acos": math.acos, "atan": math.atan, "atan2": math.atan2, "hypot": math.hypot,
        "exp": math.exp, "log": math.log, "log10": math.log10, "pow": math.pow, "floor": math.floor,
        "ceil": math.ceil, "round": round, "radians": math.radians, "degrees": math.degrees, "clamp": _clamp,
        "min": min, "max": max, "sum": sum, "len": len, "int": int, "float": float, "bool": bool,
        "isnan": math.isnan, "isinf": math.isinf, "range": range}
assert sorted(SAFE) == sorted(BUILTIN_NAMES)
VM_MATH = types.SimpleNamespace(pi=math.pi, e=math.e, tau=math.tau)

# FLIGHT_VM_SPEC 2.2: allowed return keys and numeric ranges per phase
RETURN_KEYS = {
    "ascent": {"throttle", "active_engines", "pitch_deg", "stage_sep", "fairing_jettison"},
    "booster_landing": {"throttle", "active_engines", "pitch_deg"},
    "powered_descent": {"throttle", "active_engines", "pitch_deg", "divert_cmd_ms", "anchor_grapple"},
    "atmospheric_reentry": {"aoa_cmd_deg", "bank_deg", "throttle", "active_engines"},
    "orbital_docking": {"thrust_x", "thrust_y"},
}
REQUIRED_KEYS = {
    "ascent": {"throttle", "pitch_deg"},       # plan section 8: both every step
    "booster_landing": {"throttle", "pitch_deg"},
    "powered_descent": {"throttle", "pitch_deg"},
    "atmospheric_reentry": {"aoa_cmd_deg", "bank_deg"},
    "orbital_docking": {"thrust_x", "thrust_y"},
}
RANGES = {
    "ascent": {"pitch_deg": (-90.0, 90.0)},
    "booster_landing": {"pitch_deg": (-180.0, 180.0)},
    "powered_descent": {"pitch_deg": (-180.0, 180.0), "divert_cmd_ms": (0.0, 12.0)},
    "atmospheric_reentry": {"aoa_cmd_deg": (-30.0, 30.0), "bank_deg": (-180.0, 180.0)},
    "orbital_docking": {"thrust_x": (-1.0, 1.0), "thrust_y": (-1.0, 1.0)},
}
BOOL_KEYS = {"stage_sep", "fairing_jettison", "anchor_grapple"}


def _import(name, *a, **k):
    if name == "math":
        return VM_MATH
    raise ImportError("VM: only 'import math' is permitted (got %r)" % name)


def load(src, entry="step"):
    """Compile `src` with only the VM builtins; return the entry function."""
    ns = {"__builtins__": dict(SAFE, __import__=_import), "math": VM_MATH}
    exec(compile(src, "<vm>", "exec"), ns)
    if entry not in ns:
        raise NameError("missing entry point def %s(telem, mem)" % entry)
    return ns[entry]


def load_file(path, entry="step"):
    with open(path, encoding="utf-8") as f:
        return load(f.read(), entry)


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def check_return(out, phase="ascent", engine_count=None):
    """Return a list of violations of FLIGHT_VM_SPEC 2.2 for one step() return value."""
    v = []
    if not isinstance(out, dict):
        return ["return is %s, not dict" % type(out).__name__]
    extra = set(out) - RETURN_KEYS[phase]
    if extra:
        v.append("unknown keys %s" % sorted(extra))
    for k in sorted(REQUIRED_KEYS[phase] - set(out)):
        v.append("missing %s" % k)
    if "throttle" in out:
        t = out["throttle"]
        if not _num(t) or math.isnan(t) or not (t == 0.0 or 0.32 <= t <= 1.0):
            v.append("throttle %r not 0 or 0.32..1" % (t,))
    for k, (lo, hi) in RANGES[phase].items():
        if k in out:
            x = out[k]
            if not _num(x) or math.isnan(x) or not (lo <= x <= hi):
                v.append("%s %r outside %s..%s" % (k, x, lo, hi))
    for k in BOOL_KEYS & set(out):
        if not isinstance(out[k], bool):
            v.append("%s %r not bool" % (k, out[k]))
    if "active_engines" in out:
        ae = out["active_engines"]
        n = engine_count if engine_count is not None else 1 << 30
        if not (isinstance(ae, int) and not isinstance(ae, bool) and 1 <= ae <= n):
            v.append("active_engines %r not in 1..%s" % (ae, engine_count))
    return v


class OpCounter:
    """Counts bytecode instructions executed inside <vm> code per call (approximate VM ops)."""

    def __init__(self, fn):
        self.fn = fn
        self.n = 0
        self.per_step = []

    def _tr(self, frame, event, arg):
        if frame.f_code.co_filename != "<vm>":
            return None
        frame.f_trace_opcodes = True
        if event == "opcode":
            self.n += 1
        return self._tr

    def __call__(self, telem, mem):
        self.n = 0
        old = sys.gettrace()
        sys.settrace(self._tr)
        try:
            out = self.fn(telem, mem)
        finally:
            sys.settrace(old)
        self.per_step.append(self.n)
        return out


if __name__ == "__main__":
    # smoke test: a tiny legal program and an illegal math.sqrt call
    ok = load("def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': degrees(asin(0.5))}\n")
    r = ok({}, {})
    assert check_return(r) == [], r
    bad = load("def step(telem, mem):\n    return {'throttle': math.sqrt(1.0), 'pitch_deg': 90.0}\n")
    try:
        bad({}, {})
        raise SystemExit("FAIL: math.sqrt should raise")
    except AttributeError:
        pass
    assert check_return({"throttle": 0.1, "pitch_deg": 95.0, "x": 1}) != []
    print("vm_shim OK")
