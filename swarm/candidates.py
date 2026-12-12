#!/usr/bin/env python3
"""Runtime parallel candidates (owner plan section 15, E0 scout / E1 industry), MagicalS.

Every 120 ticks, or at once when meta 'black_swan_last' carries a new key of kind 'opportunity':
1. hypotheses = node {leo_freeflyer, leo_return, sso_polar} x payload {beam_station} x timing {now, wait200},
   trimmed to the 4 most relevant by current/projected node risk; 'hold' is always added as a code-only baseline.
   POST-SHOCK (owner 14:45): the shocked node (meta black_swan_last, else the node whose debris rose >= 1.5x)
   gets 'post_shock_clear' (wait until debris <= 50% of peak + 30 quiet ticks; rejected if debris is not falling),
   other nodes' 'now' becomes 'now_unaffected'; both keep a reserved slot. Revenue uses the life-average price
   with the post-shock premium (now vs pre-shock min in logs/macro_history.jsonl) decaying as rivals rebuild.
   Runs at once when black_swan_last has a new key with kind 'opportunity' or opportunity_check true.
2. up to 4 parallel claude-sonnet-5-5 calls (bounded ThreadPoolExecutor), prompt swarm/prompts/candidate.md,
   JSON-schema output; inputs are numbers and our own labels only (no text written by other teams).
3. DETERMINISTIC JUDGE (code) recomputes expected NEV change at tick 10080 from live files and clamps the LLM's
   assumptions: survival = min(llm, code survival from risk history), lifetime <= ticks left after wait+deploy,
   revenue = code beam model at the live clearing price (LLM value only if lower), cost = max(llm, playbook quote).
   Ranked by expected dNEV, also P(dNEV >= gap to rank 6). Rejects: missing data, over cap, below cash floor.
4. writes meta 'candidates_latest' (read by swarm/decider.candidates), one decisions row per candidate
   (role 'candidate'), one narration line. Never sends actions; never calls the game server.
Usage: .venv/bin/python swarm/candidates.py [--once] [--dry] [--every-ticks 120]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm.common import LIVE, LOGS, ROOT, env, jload  # noqa: E402

MODEL = "claude-sonnet-5-5"
PROMPT = Path(__file__).resolve().parent / "prompts" / "candidate.md"
RISK_HISTORY = LOGS / "risk_history.jsonl"
MACRO = LIVE / "macro.json"
LEADERBOARD = LIVE / "leaderboard.json"
STATUS = LOGS / "status.json"
NARRATION = LOGS / "narration.log"
PLAYBOOK_DIR = ROOT / "ops" / "playbooks"

END_TICK = 10080
MAX_PARALLEL = 4
WAIT_TICKS = 200
DEPLOY_TICKS = 20                      # launch + transfer + deploy before revenue starts
WEAR_LIFE_TICKS = 420                  # SZX measured: LEO stations die of wear in ~420 ticks (0.2-0.5%/tick) even
                                       # without collisions; repair unverified. Lifetime is capped by this, and an
                                       # asset that wears out before the end is a wreck (0.05x) at scoring.
NODES = ("leo_freeflyer", "leo_return", "sso_polar")
TIMINGS = (("now", 0), ("wait200", WAIT_TICKS))
PAYLOAD = "beam_station"
TRANSMITTER_KW = 420.0                 # 1 x solar_power_transmitter (playbooks)
HOURS_PER_TICK = 8.64
EFFICIENCY = 0.82                      # playbook beam model (unverified factor, kept conservative)
COUPLING = {"leo_freeflyer": (0.62, 0.66), "leo_return": (0.62, 0.66), "sso_polar": (0.88, 0.93)}
# node -> (playbook file, briefed quoted spend floor, appraisable kit value). Only the kit is an asset (1.10x/0.05x);
# transfer, stands and lease are sunk. tenerife_leo_return_beam_v1: same structure as tenerife_beam_v1 (origin
# earth_tenerife, own pad lease), so the same briefed spend/kit.
PLAYBOOKS = {"leo_freeflyer": ("tenerife_beam_v1", 351_456.47, 113_220.0),
             "leo_return": ("tenerife_leo_return_beam_v1", 351_456.47, 113_220.0),
             "sso_polar": ("esrange_beam_v1", 109_620.0, 102_120.0)}
APPRAISAL_ACTIVE, APPRAISAL_WRECK = 1.10, 0.05
STARTER_PAD_VALUE = 159_271.0          # lost if the existing Starter flies (both playbooks use it)
DEFAULT_CAP = 400_000.0
DEFAULT_GAP = 640_000.0
# post-shock (owner 14:45 "opportunity inside danger")
MACRO_HISTORY = LOGS / "macro_history.jsonl"
SHOCK_DEFAULT_NODE = "leo_return"      # the leo_return Kessler cascade
CLEAR_DEBRIS_FRACTION = 0.5            # wait until debris at the shocked node is <= 50% of its peak ...
CLEAR_QUIET_TICKS = 30                 # ... and no new collision (debris rise) for 30 ticks
REBUILD_TICKS = 600.0                  # assumed e-folding time for rivals to rebuild destroyed beam supply
_LBL = re.compile(r"[^A-Za-z0-9 ._:\-]")


def _lbl(s, n=60) -> str:
    return _LBL.sub("", str(s or ""))[:n].strip()


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


# ---------------------------------------------------------------- live inputs (local files / DB only)
def risk_series(path: Path = RISK_HISTORY, nodes=NODES, n: int = 30) -> dict:
    """{node: [(tick, risk_pct, debris), ...]} from the last n samples."""
    out = {k: [] for k in nodes}
    try:
        lines = Path(path).read_text().splitlines()[-n:]
    except OSError:
        return out
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        t = r.get("tick")
        if not isinstance(t, int):
            continue
        for k in nodes:
            rv = _f((r.get("risk") or {}).get(k))
            if rv is not None:
                out[k].append((t, rv, _f((r.get("debris_t") or {}).get(k))))
    return out


def trend_per_100(samples) -> float | None:
    """Least-squares slope of risk pct per 100 ticks."""
    if len(samples) < 2:
        return None
    xs, ys = [s[0] for s in samples], [s[1] for s in samples]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return None if den == 0 else 100.0 * sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def code_survival(samples, wait_ticks: int) -> float | None:
    """1 - projected risk/100 at launch time (risk now, or linear projection after the wait). None if no data."""
    if not samples:
        return None
    now = samples[-1][1]
    slope = trend_per_100(samples) or 0.0
    proj = now + slope * wait_ticks / 100.0 if wait_ticks else now
    return _clamp(1.0 - _clamp(proj, 0.0, 100.0) / 100.0, 0.0, 1.0)


def beam_price(path: Path = MACRO) -> dict:
    d = jload(path, {}) or {}
    secs = ((d.get("macro_economy") or {}).get("sectors") or d.get("sectors") or {}) if isinstance(d, dict) else {}
    s = secs.get("beamed_energy") if isinstance(secs, dict) else None
    s = s if isinstance(s, dict) else {}
    return {"price": _f(s.get("clearing_price_usd")), "base": _f(s.get("base_price_usd")),
            "saturation": _f(s.get("saturation_ratio"))}


def price_history(path: Path = MACRO_HISTORY, n: int = 400) -> list[tuple[int, float]]:
    """[(tick, beamed_energy price)] from the sentinel's macro_history.jsonl (absent -> [])."""
    try:
        lines = Path(path).read_text().splitlines()[-n:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        v = _f((r.get("price") or {}).get("beamed_energy")) if isinstance(r, dict) else None
        if v is not None and isinstance(r.get("tick"), int):
            out.append((r["tick"], v))
    return out


def avg_price(cur: float | None, pre: float | None, start: float, life: float, tau: float = REBUILD_TICKS):
    """Life-average price when the post-shock premium (cur - pre) decays as rivals rebuild:
    p(t) = pre + (cur - pre) * exp(-t / tau), averaged over t in [start, start + life]."""
    import math
    if cur is None:
        return None
    if pre is None or pre >= cur or life <= 0:
        return cur
    frac = tau * (math.exp(-start / tau) - math.exp(-(start + life) / tau)) / life
    return pre + (cur - pre) * frac


def post_shock_wait(samples) -> int | None:
    """Ticks until debris at the shocked node is <= 50% of its recent peak (linear debris trend) plus a
    30-tick quiet window (no debris rise). None when debris is not falling (cannot estimate)."""
    d = [(t, x) for t, _, x in samples if x is not None]
    if len(d) < 2:
        return None
    peak, (t_now, now) = max(x for _, x in d), d[-1]
    target = CLEAR_DEBRIS_FRACTION * peak
    last_rise = max((t for (t0, x0), (t, x) in zip(d, d[1:]) if x > x0), default=None)
    quiet = 0 if last_rise is None else max(0, CLEAR_QUIET_TICKS - (t_now - last_rise))
    if now <= target:
        return int(quiet)
    xs, ys = [t for t, _ in d], [x for _, x in d]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    slope = 0.0 if den == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    if slope >= 0:
        return None
    return int((now - target) / -slope) + CLEAR_QUIET_TICKS


def hyp_survival(h: dict, samples) -> float | None:
    """Code survival for a hypothesis. post_shock_clear: risk scales with debris (halved debris -> risk x target/now)."""
    if h.get("timing") != "post_shock_clear":
        return code_survival(samples, h.get("wait_ticks") or 0)
    if not samples or h.get("wait_ticks") is None:
        return None
    risk_now, debris_now = samples[-1][1], samples[-1][2]
    peak = max((x for _, _, x in samples if x is not None), default=None)
    if not debris_now or not peak:
        return None
    proj = risk_now * min(1.0, CLEAR_DEBRIS_FRACTION * peak / debris_now)
    return _clamp(1.0 - _clamp(proj, 0.0, 100.0) / 100.0, 0.0, 1.0)


def revenue_per_tick(node: str, price: float | None) -> float | None:
    if price is None or node not in COUPLING:
        return None
    c, sun = COUPLING[node]
    return TRANSMITTER_KW / 1000.0 * c * sun * HOURS_PER_TICK * EFFICIENCY * price


def playbook_quote(node: str, pb_dir: Path = PLAYBOOK_DIR) -> dict | None:
    if node not in PLAYBOOKS:
        return None
    pid, fallback, kit = PLAYBOOKS[node]
    pb = jload(Path(pb_dir) / f"{pid}.json", {}) or {}
    total = 0.0
    for s in pb.get("steps") or []:
        q = s.get("quote_usd") if isinstance(s, dict) else None
        for x in (q if isinstance(q, list) else [q]):
            total += _f(x) or 0.0
    # step quotes can omit the transfer leg (tenerife: $227,736): never below the playbook's briefed total
    return {"playbook_id": pid, "quoted": round(max(total, fallback), 2), "kit": kit,
            "cap": _f(pb.get("max_total_usd")) or DEFAULT_CAP}


def rank6_gap(path: Path = LEADERBOARD, company_id: str | None = None) -> tuple[float, float | None, float | None]:
    """(gap_usd, rank6_nev, our_nev). Falls back to the briefed $640k when files lack data."""
    d = jload(path, {}) or {}
    rows = d.get("leaderboard") if isinstance(d, dict) else d
    r6 = us = None
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        sc = r.get("score") or {}
        nev = _f(sc.get("net_economic_value", r.get("net_economic_value")))
        if r.get("rank") == 6:
            r6 = nev
        if company_id and (sc.get("company_id") or r.get("company_id")) == company_id:
            us = nev
    if r6 is not None and us is not None:
        return max(0.0, r6 - us), r6, us
    return DEFAULT_GAP, r6, us


# ---------------------------------------------------------------- hypotheses
def hypotheses(series: dict, k: int = MAX_PARALLEL, shock: dict | None = None) -> list[dict]:
    """Cross product node x payload x timing, ranked by code survival x coupling; top k (hold added separately).
    With a shock: the shocked node gets 'post_shock_clear' (wait for debris <= 50% + 30 quiet ticks) and other
    nodes' 'now' becomes 'now_unaffected'; the best of each post-shock kind keeps a reserved slot."""
    snode = (shock or {}).get("node")
    hs = []
    for node in NODES:
        timings = list(TIMINGS)
        if snode == node:
            timings.append(("post_shock_clear", post_shock_wait(series.get(node) or [])))
        for tname, wait in timings:
            if snode and node != snode and tname == "now":
                tname = "now_unaffected"
            h = {"id": f"{node}-{tname}", "node": node, "payload": PAYLOAD, "timing": tname, "wait_ticks": wait}
            s = hyp_survival(h, series.get(node) or [])
            c, sun = COUPLING[node]
            h["_score"] = ((s if s is not None else 0.0) * c * sun + (0.01 if node in PLAYBOOKS else 0.0)
                           - (wait if wait is not None else 1000) * 1e-5)
            hs.append(h)
    hs.sort(key=lambda h: -h["_score"])
    pick = []
    if snode:
        for kind in ("post_shock_clear", "now_unaffected"):
            best = next((h for h in hs if h["timing"] == kind), None)
            if best is not None:
                pick.append(best)
    pick += [h for h in hs if h not in pick]
    return [{k2: v for k2, v in h.items() if k2 != "_score"} for h in pick[:k]]


# ---------------------------------------------------------------- LLM
def schema() -> dict:
    num = {"type": "number"}
    return {"type": "object", "additionalProperties": False,
            "required": ["hypothesis_id", "assumptions", "missing", "reason"],
            "properties": {
                "hypothesis_id": {"type": "string"},
                "assumptions": {"type": "object", "additionalProperties": False,
                                "required": ["lifetime_ticks", "survival_prob", "revenue_per_tick_usd", "cost_usd"],
                                "properties": {"lifetime_ticks": num, "survival_prob": num,
                                               "revenue_per_tick_usd": num, "cost_usd": num}},
                "missing": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"}}}


def build_input(h: dict, ctx: dict) -> dict:
    """Numbers and our own labels only."""
    node = h["node"]
    smp = (ctx["series"].get(node) or [])[-10:]
    pq = ctx["quotes"].get(node)
    c, sun = COUPLING[node]
    return {"hypothesis": {k: h[k] for k in ("id", "node", "payload", "timing", "wait_ticks")},
            "now": {"tick": ctx["tick"], "ticks_left": ctx["ticks_left"], "cash_usd": ctx["cash"],
                    "floor_usd": ctx["floor"]},
            "node_risk": {"risk_pct": [round(s[1], 2) for s in smp],
                          "debris": [round(s[2], 3) if s[2] is not None else None for s in smp],
                          "trend_pct_per_100_ticks": (round(t, 3) if (t := trend_per_100(smp)) is not None else None)},
            "beam": {"transmitter_kw": TRANSMITTER_KW, "coupling": c, "sunlit": sun, "efficiency": EFFICIENCY,
                     "hours_per_tick": HOURS_PER_TICK, "price_usd_per_mwh": ctx["price"]["price"],
                     "base_price_usd": ctx["price"]["base"], "saturation_ratio": ctx["price"]["saturation"]},
            "playbook": ({"quoted_spend_usd": pq["quoted"], "cap_usd": pq["cap"]} if pq else None),
            "appraisal": {"active": APPRAISAL_ACTIVE, "wreck": APPRAISAL_WRECK},
            "starter_pad_value_usd": STARTER_PAD_VALUE,
            "shock": ({"node": ctx["shock"]["node"], "tick": ctx["shock"]["tick"],
                       "price_pre_shock_usd": ctx["price"].get("pre"), "price_now_usd": ctx["price"]["price"],
                       "rival_rebuild_efold_ticks": REBUILD_TICKS} if ctx.get("shock") else None)}


def _client():
    key = env.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    import anthropic
    return anthropic.Anthropic(api_key=key, timeout=180, max_retries=1)


def call_one(client, system: str, h: dict, ctx: dict) -> tuple[dict | None, str]:
    """(raw dict | None, why). No forced tool_choice, no thinking param (Sonnet 5.5 rejects them)."""
    if client is None:
        return None, "no api key"
    try:
        r = client.beta.messages.create(
            model=MODEL, max_tokens=4000, system=system,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema()}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content": "INPUT\n" + json.dumps(build_input(h, ctx))}])
    except Exception as e:  # noqa: BLE001  never print secrets
        return None, f"llm error {type(e).__name__}"
    if getattr(r, "stop_reason", None) == "refusal":
        return None, "refusal"
    if getattr(r, "stop_reason", None) == "max_tokens":
        return None, "max_tokens"
    txt = "".join(getattr(b, "text", "") for b in r.content if getattr(b, "type", "") == "text").strip()
    try:
        return json.loads(txt), "ok"
    except ValueError:
        return None, "unparseable output"


def run_parallel(client, hs: list[dict], ctx: dict, system: str, max_workers: int = MAX_PARALLEL) -> list:
    """Bounded fan-out. A hypothesis code already knows is infeasible (no wait estimate) gets no LLM call."""
    workers = max(1, min(MAX_PARALLEL, max_workers, len(hs) or 1))

    def one(h):
        if h.get("wait_ticks") is None:
            return {"hypothesis_id": h["id"], "assumptions": {}, "missing": [], "reason": ""}, "skipped: no wait"
        return call_one(client, system, h, ctx)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(one, hs))


# ---------------------------------------------------------------- deterministic judge
def clamp_assumptions(raw: dict | None, h: dict, ticks_left: int) -> dict:
    a = (raw or {}).get("assumptions") or {}
    life_cap = max(0, min(ticks_left - (h.get("wait_ticks") or 0) - DEPLOY_TICKS, WEAR_LIFE_TICKS))
    life = _f(a.get("lifetime_ticks"))
    surv = _f(a.get("survival_prob"))
    rev = _f(a.get("revenue_per_tick_usd"))
    cost = _f(a.get("cost_usd"))
    miss = raw.get("missing") if isinstance(raw, dict) and isinstance(raw.get("missing"), list) else []
    return {"lifetime_ticks": None if life is None else int(_clamp(life, 0, life_cap)),
            "survival_prob": None if surv is None else _clamp(surv, 0.0, 1.0),
            "revenue_per_tick_usd": None if rev is None else max(0.0, rev),
            "cost_usd": None if cost is None else max(0.0, cost),
            "missing": [_lbl(m, 32) for m in miss[:8]], "life_cap": life_cap}


def expected_life(life: int, p: float) -> float:
    """E[min(T, life)] under a constant hazard with P(T > life) = p: life*(1-p)/(-ln p); p=1 -> life, p=0 -> 0."""
    import math
    if life <= 0 or p <= 0.0:
        return 0.0
    if p >= 1.0:
        return float(life)
    return life * (1.0 - p) / (-math.log(p))


def judge(h: dict, raw: dict | None, why: str, ctx: dict) -> dict:
    """Expected dNEV at tick END_TICK. Constant-hazard loss: survive to the end (appraisal 1.10x) with p, else
    wreck (0.05x) after the conditional expected operating time. Hold = 0 by definition."""
    node, wait = h["node"], h.get("wait_ticks")
    row = {"id": h["id"], "node": node, "timing": h["timing"], "exp_dnev": None, "p_reach_rank6": None,
           "cost": None, "survival_prob_used": None, "rejected_reason": None}
    if raw is None:
        row["rejected_reason"] = _lbl(f"no llm output: {why}")
        return row
    if wait is None:
        row["rejected_reason"] = "missing: debris_not_falling"
        return row
    a = clamp_assumptions(raw, h, ctx["ticks_left"])
    pq = ctx["quotes"].get(node)
    s_code = hyp_survival(h, ctx["series"].get(node) or [])
    p_avg = avg_price(ctx["price"]["price"], ctx["price"].get("pre"), wait + DEPLOY_TICKS, a["lifetime_ticks"] or 0)
    rev_code = revenue_per_tick(node, p_avg)
    missing = list(a["missing"])
    if pq is None:
        missing.append("no_playbook_quote")
    if s_code is None:
        missing.append("no_risk_history")
    if rev_code is None:
        missing.append("no_price")
    if any(a[k] is None for k in ("lifetime_ticks", "survival_prob", "revenue_per_tick_usd", "cost_usd")):
        missing.append("llm_assumption_missing")
    cost = max(a["cost_usd"] or 0.0, pq["quoted"] if pq else 0.0)
    row["cost"] = round(cost, 2)
    if missing:
        row["rejected_reason"] = _lbl("missing: " + " ".join(dict.fromkeys(missing)), 160)
        return row
    p = min(a["survival_prob"], s_code)
    rev = min(a["revenue_per_tick_usd"], rev_code)
    life = a["lifetime_ticks"]
    e_life = expected_life(life, p)
    e_life_wreck = (e_life - p * life) / (1.0 - p) if p < 1.0 else 0.0
    exp_rev = rev * e_life
    kit = min(pq["kit"], cost)
    span = max(0, ctx["ticks_left"] - (h.get("wait_ticks") or 0) - DEPLOY_TICKS)
    end_val = APPRAISAL_ACTIVE if life >= span else APPRAISAL_WRECK   # worn out before scoring = wreck
    salvage = kit * (p * end_val + (1.0 - p) * APPRAISAL_WRECK)
    exp = -cost - STARTER_PAD_VALUE + exp_rev + salvage
    win = -cost - STARTER_PAD_VALUE + rev * life + kit * end_val
    lose = -cost - STARTER_PAD_VALUE + rev * e_life_wreck + kit * APPRAISAL_WRECK
    gap = ctx["gap"]
    p6 = (1.0 if lose >= gap else p) if win >= gap else 0.0
    row.update(exp_dnev=round(exp, 2), p_reach_rank6=round(p6, 4), survival_prob_used=round(p, 4))
    if cost > (pq["cap"] if pq else DEFAULT_CAP):
        row["rejected_reason"] = _lbl(f"over cap {cost:.0f} gt {pq['cap']:.0f}")
    elif ctx["cash"] is None or ctx["cash"] - cost < ctx["floor"]:
        row["rejected_reason"] = _lbl("below cash floor")
    elif life <= 0:
        row["rejected_reason"] = "no operating ticks left"
    return row


def hold_row() -> dict:
    return {"id": "hold", "node": "-", "timing": "hold", "exp_dnev": 0.0, "p_reach_rank6": 0.0, "cost": 0.0,
            "survival_prob_used": 1.0, "rejected_reason": None}


def rank(rows: list[dict]) -> tuple[list[dict], str]:
    ok = [r for r in rows if r["rejected_reason"] is None]
    bad = [r for r in rows if r["rejected_reason"] is not None]
    ok.sort(key=lambda r: (-(r["exp_dnev"] or 0.0), -(r["p_reach_rank6"] or 0.0)))
    return ok + bad, (ok[0]["id"] if ok else "hold")


# ---------------------------------------------------------------- orchestration
def context(conn, tick: int | None, *, status_path: Path = STATUS, history: Path = RISK_HISTORY,
            macro: Path = MACRO, leaderboard: Path = LEADERBOARD, pb_dir: Path = PLAYBOOK_DIR,
            macro_history: Path = MACRO_HISTORY) -> dict:
    st = jload(status_path, {}) or {}
    company = None
    floor = 3_000_000.0
    if conn is not None:
        try:
            from daemon import autogate
            floor = float(autogate.OUTER_FLOOR_USD)
        except Exception:  # noqa: BLE001
            pass
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'env'").fetchone()
            company = ((row or [{}])[0] or {}).get("company_id")
        except Exception:  # noqa: BLE001
            company = None
    tick = tick if isinstance(tick, int) else st.get("tick")
    tick = tick if isinstance(tick, int) else 0
    gap, r6, us = rank6_gap(leaderboard, company or "co-38557")
    price = beam_price(macro)
    hist = price_history(macro_history)
    price["pre"] = min((v for _, v in hist), default=None) if hist else None
    series = risk_series(history)
    shock = (shock_info(conn) if conn is not None else None) or detect_shock(series)
    return {"shock": shock, "tick": tick, "ticks_left": max(0, END_TICK - tick), "cash": _f(st.get("cash")), "floor": floor,
            "series": series, "price": price, "gap": gap, "rank6_nev": r6, "our_nev": us,
            "quotes": {n: playbook_quote(n, pb_dir) for n in NODES}}


def build(conn, tick: int | None = None, *, client=None, ctx: dict | None = None) -> tuple[dict, list[dict]]:
    ctx = ctx or context(conn, tick)
    hs = hypotheses(ctx["series"], shock=ctx.get("shock"))
    system = PROMPT.read_text()
    results = run_parallel(client if client is not None else _client(), hs, ctx, system)
    rows, details = [], []
    for h, (raw, why) in zip(hs, results):
        r = judge(h, raw, why, ctx)
        rows.append(r)
        details.append({"row": r, "llm": clamp_assumptions(raw, h, ctx["ticks_left"]) if raw else None,
                        "why": why, "llm_reason": _lbl((raw or {}).get("reason"), 300) if raw else None})
    rows.append(hold_row())
    ranked, best = rank(rows)
    out = {"tick": ctx["tick"], "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "gap_to_rank6_usd": round(ctx["gap"], 2), "candidates": ranked, "best_id": best,
           "shock_node": (ctx.get("shock") or {}).get("node"),
           "price_now_usd": ctx["price"]["price"], "price_pre_shock_usd": ctx["price"].get("pre")}
    return out, details


def write(conn, out: dict, details: list[dict]) -> None:
    from psycopg.types.json import Jsonb
    conn.execute("""INSERT INTO meta (key, value, updated_at) VALUES ('candidates_latest', %s, now())
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (Jsonb(out),))
    by_id = {d["row"]["id"]: d for d in details}
    for c in out["candidates"]:
        d = by_id.get(c["id"], {})
        reason = (f"{c['id']} exp_dnev={c['exp_dnev']} p6={c['p_reach_rank6']} cost={c['cost']} "
                  f"surv={c['survival_prob_used']} rej={c['rejected_reason'] or '-'}")
        conn.execute("""INSERT INTO decisions (event_id, role, candidate_id, reason, tick, payload)
                        VALUES (%s, 'candidate', %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING""",
                     (f"candidate:{out['tick']}:{out['ts']}:{c['id']}", c["id"], reason[:400], out["tick"],
                      Jsonb({"candidate": c, "llm": d.get("llm"), "why": d.get("why"),
                             "llm_reason": d.get("llm_reason"), "gap_to_rank6_usd": out["gap_to_rank6_usd"]})))
    top = out["candidates"][0] if out["candidates"] else {}
    line = (f"{datetime.now().strftime('%H:%M:%S')} t{out['tick']} Candidates judged {len(out['candidates'])}: "
            f"best {out['best_id']} exp_dnev={top.get('exp_dnev')} p_rank6={top.get('p_reach_rank6')} "
            f"gap=${out['gap_to_rank6_usd']:.0f}")
    with open(NARRATION, "a") as f:
        f.write(line + "\n")


def _bsl(conn) -> dict | None:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'black_swan_last'").fetchone()
    except Exception:  # noqa: BLE001
        return None
    v = row[0] if row else None
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def shock_info(conn) -> dict | None:
    """Shocked node from meta black_swan_last (our sentinel's key/numbers); node name matched against NODES."""
    v = _bsl(conn)
    if not v or not v.get("key"):
        return None
    key = _lbl(v.get("key"), 80)
    nums = v.get("numbers") if isinstance(v.get("numbers"), dict) else {}
    node = v.get("node") if v.get("node") in NODES else next(
        (n for n in NODES if n in key or any(n in str(k) for k in nums)), SHOCK_DEFAULT_NODE)
    return {"key": key, "node": node, "tick": v.get("tick") if isinstance(v.get("tick"), int) else None}


def detect_shock(series: dict, ratio: float = 1.5) -> dict | None:
    """No sentinel event yet: the node whose debris rose >= 1.5x its window minimum (largest ratio) is 'shocked'."""
    best = None
    for n in NODES:
        d = [x for _, _, x in series.get(n) or [] if x]
        if len(d) >= 2 and min(d) > 0 and d[-1] / min(d) >= ratio and (best is None or d[-1] / min(d) > best[1]):
            best = (n, d[-1] / min(d))
    return {"key": f"debris_rise:{best[0]}", "node": best[0], "tick": None} if best else None


def trigger_key(conn) -> str | None:
    """Key of black_swan_last when it is an opportunity (kind) or carries opportunity_check true."""
    v = _bsl(conn)
    nums = (v or {}).get("numbers") if isinstance((v or {}).get("numbers"), dict) else {}
    if v and v.get("key") and (v.get("kind") == "opportunity" or v.get("opportunity_check") is True
                                or bool(nums.get("opportunity_check"))):
        return _lbl(v.get("key"), 80)
    return None


def table(out: dict) -> str:
    lines = [f"tick {out['tick']} gap_to_rank6 ${out['gap_to_rank6_usd']:,.0f} best={out['best_id']}",
             f"{'id':30} {'exp_dnev':>12} {'p_rank6':>8} {'cost':>10} {'surv':>6}  rejected"]
    for c in out["candidates"]:
        e = f"{c['exp_dnev']:,.0f}" if c["exp_dnev"] is not None else "-"
        p6 = f"{c['p_reach_rank6']:.3f}" if c["p_reach_rank6"] is not None else "-"
        co = f"{c['cost']:,.0f}" if c["cost"] is not None else "-"
        sv = f"{c['survival_prob_used']:.3f}" if c["survival_prob_used"] is not None else "-"
        lines.append(f"{c['id']:30} {e:>12} {p6:>8} {co:>10} {sv:>6}  {c['rejected_reason'] or ''}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry", action="store_true", help="print the judged table; write nothing")
    ap.add_argument("--every-ticks", type=int, default=120)
    a = ap.parse_args(argv)
    last_tick, last_swan = None, None
    while True:
        try:
            with env.connect() as conn:
                conn.autocommit = True
                from swarm.decider import current_tick
                t = current_tick(conn)
                swan = trigger_key(conn)
                new_swan = swan is not None and swan != last_swan and last_tick is not None
                due = isinstance(t, int) and (last_tick is None or t - last_tick >= a.every_ticks)
                if a.once or due or new_swan:
                    out, details = build(conn, t)
                    print(table(out), flush=True)
                    if not a.dry:
                        write(conn, out, details)
                    last_tick, last_swan = t, swan
        except Exception as e:  # noqa: BLE001  never crash the loop, never print secrets
            print(f"[candidates] error {type(e).__name__}: {str(e)[:160]}", file=sys.stderr, flush=True)
        if a.once:
            return 0
        time.sleep(15)


if __name__ == "__main__":
    sys.exit(main())
