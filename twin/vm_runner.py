"""Run a step(telem, mem) program the way the onboard VM would (docs/flight-vm sections 1-2).

- static lint: spec grammar blacklist + whitelist of called names (35 builtins incl. clamp)
- exec with ONLY the whitelisted builtins; `math` exposes only pi/e/tau
- return-dict validation against 2.2 keys/ranges (ascent, booster_landing)
- optional op counting (bytecode instructions executed inside the program, approximate)
"""
import ast
import math
import sys
import types

BUILTIN_FUNCS = ["abs", "fabs", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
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
VM_MATH = types.SimpleNamespace(pi=math.pi, e=math.e, tau=math.tau)

FORBIDDEN = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal, ast.Delete,
             ast.Assert, ast.Yield, ast.YieldFrom)
WARN_NODES = (ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.JoinedStr)

RETURN_KEYS = {
    "ascent": {"throttle", "active_engines", "pitch_deg", "stage_sep", "fairing_jettison"},
    "booster_landing": {"throttle", "active_engines", "pitch_deg"},
}
PITCH_RANGE = {"ascent": (-90.0, 90.0), "booster_landing": (-180.0, 180.0)}


def lint(src, entry="step"):
    """Returns (errors, warnings). errors = would be 400 compile_error (or certain runtime error)."""
    errs, warns = [], []
    if len(src.encode()) > 24576:
        errs.append("source > 24,576 bytes")
    tree = ast.parse(src)
    defs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if entry not in defs:
        errs.append(f"missing def {entry}")
    for n in ast.walk(tree):
        ln = getattr(n, "lineno", "?")
        if isinstance(n, FORBIDDEN):
            errs.append(f"L{ln} forbidden {type(n).__name__}")
        elif isinstance(n, ast.Compare) and any(isinstance(op, (ast.Is, ast.IsNot)) for op in n.ops):
            errs.append(f"L{ln} is/is not")
        elif isinstance(n, ast.AugAssign) and isinstance(n.op, (ast.FloorDiv, ast.Mod, ast.Pow)):
            errs.append(f"L{ln} augmented {type(n.op).__name__}")
        elif isinstance(n, ast.Import) and any(a.name != "math" for a in n.names):
            errs.append(f"L{ln} import other than math")
        elif isinstance(n, ast.ImportFrom):
            errs.append(f"L{ln} from-import")
        elif isinstance(n, WARN_NODES):
            warns.append(f"L{ln} {type(n).__name__} not listed in VM grammar")
        elif isinstance(n, ast.Tuple):
            warns.append(f"L{ln} tuple (not listed in VM types)")
        elif isinstance(n, ast.Attribute):
            if isinstance(n.value, ast.Name) and n.value.id == "math" and n.attr not in MATH_CONSTS:
                warns.append(f"L{ln} math.{n.attr} not listed (only math.pi/e/tau) -> runtime error in our VM")
            elif not (isinstance(n.value, ast.Name) and n.value.id == "math") and n.attr != "get":
                warns.append(f"L{ln} attribute .{n.attr} not listed")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            if n.func.id not in SAFE and n.func.id not in defs:
                errs.append(f"L{ln} call to non-whitelisted name {n.func.id}")
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Pow):
            pass
    return errs, warns


def _import(name, *a, **k):
    if name == "math":
        return VM_MATH
    raise ImportError(name)


def load(src, entry="step"):
    ns = {"__builtins__": dict(SAFE, __import__=_import), "math": VM_MATH}
    exec(compile(src, "<vm>", "exec"), ns)
    return ns[entry]


class OpCounter:
    """Counts bytecode instructions executed inside <vm> code per step() call (approximate ops)."""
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


class Validated:
    """Wraps a step fn: validates every return dict against Flight VM 2.2 and records violations."""
    def __init__(self, fn, phase, n_engines_fn=None):
        self.fn = fn
        self.phase = phase
        self.violations = []

    def __call__(self, telem, mem):
        out = self.fn(telem, mem)
        if not isinstance(out, dict):
            self.violations.append((telem["t"], "non-dict"))
            return out
        bad = set(out) - RETURN_KEYS[self.phase]
        if bad:
            self.violations.append((telem["t"], f"unknown keys {sorted(bad)}"))
        thr = out.get("throttle")
        if thr is None or not isinstance(thr, (int, float)) or isinstance(thr, bool) or math.isnan(thr):
            self.violations.append((telem["t"], f"throttle invalid {thr!r}"))
        elif not (thr == 0.0 or 0.32 <= thr <= 1.0):
            self.violations.append((telem["t"], f"throttle {thr} outside 0 | 0.32..1"))
        p = out.get("pitch_deg")
        lo, hi = PITCH_RANGE[self.phase]
        if p is None:
            if self.phase == "booster_landing":
                self.violations.append((telem["t"], "pitch_deg omitted (defaults +90)"))
        elif isinstance(p, float) and math.isnan(p) or not (lo <= p <= hi):
            self.violations.append((telem["t"], f"pitch {p} outside {lo}..{hi}"))
        ae = out.get("active_engines")
        if ae is not None and not (isinstance(ae, int) and 1 <= ae <= telem["engine_count"]):
            self.violations.append((telem["t"], f"active_engines {ae!r}"))
        return out


def vm_step(src, phase="ascent", count_ops=False):
    """Compile+wrap. Returns (callable, counter_or_None, validator)."""
    fn = load(src)
    counter = OpCounter(fn) if count_ops else None
    val = Validated(counter or fn, phase)
    return val, counter, val
