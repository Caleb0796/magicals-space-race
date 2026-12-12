#!/usr/bin/env python3
"""Fable soft-decision layer (owner 2026-12-12 14:09 "a, and complete autonomous").

Owner 14:26 "让fable合理估计风险自行判断": Fable also sets budget_usd, max_launches, enable_playbooks and a
risk_estimate; code bounds them (daemon/autogate OUTER_FLOOR_USD, launch evidence, optional parking).
Every 20 ticks: numbers-only snapshot -> claude-fable-5-2 (effort high, JSON-schema output) -> strict validate/clamp
-> meta 'fable_policy' (read by daemon/autogate.fable_policy on every gate evaluation) + decisions row + narration.
Never sends actions. Never includes free text written by other teams (no dm bodies, listings, comms, contract terms):
team names are reduced to [A-Za-z0-9 ._-], 24 chars. Hard rails stay in code (see daemon/playbook.py docstring).
Usage: .venv/bin/python swarm/decider.py [--once] [--dry] [--every-ticks 20]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm.common import LIVE, LOGS, ROOT, env, jload  # noqa: E402
from daemon import autogate, budget, m1  # noqa: E402
from daemon import playbook as pbk  # noqa: E402

MODEL = "claude-fable-5-2"
PROMPT = Path(__file__).resolve().parent / "prompts" / "director_magicals.md"
RISK_HISTORY = LOGS / "risk_history.jsonl"
MACRO = LIVE / "macro.json"
LEADERBOARD = LIVE / "leaderboard.json"
STATUS = LOGS / "status.json"
NARRATION = LOGS / "narration.log"
WATCH_NODES = ("leo_freeflyer", "sso_polar")
VALID_TICKS = 60
_NAME_RE = re.compile(r"[^A-Za-z0-9 ._\-]")


def _name(s) -> str:
    return _NAME_RE.sub("", str(s or ""))[:24].strip()


def _num(v, nd=2):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if x == x else None


def _gate_why(why) -> str:
    """Code-generated gate reason, cut before any receipt summary (server/rival text) it may quote."""
    s = str(why or "")
    s = s.split(": ", 2)[0] if ("RECEIPT" in s or "receipt" in s) else s
    return _NAME_RE.sub("", s.replace("%", " pct").replace("$", "usd ").replace(">", "gt").replace("<", "lt")
                        .replace("=", "eq"))[:140]


def _risk(path: Path):
    try:
        lines = autogate._tail_lines(Path(path), 20)
    except OSError:
        return {}, {}, None
    rows = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    if not rows:
        return {}, {}, None
    now = {k: _num(v) for k, v in (rows[-1].get("risk") or {}).items() if isinstance(k, str)}
    last20 = {n: [_num((r.get("risk") or {}).get(n)) for r in rows] for n in WATCH_NODES}
    ts = autogate._ts(rows[-1].get("ts"))
    return now, last20, (None if ts is None else int(time.time() - ts))


def _macro(path: Path) -> dict:
    d = jload(path, {}) or {}
    secs = ((d.get("macro_economy") or {}).get("sectors") or d.get("sectors") or {}) if isinstance(d, dict) else {}
    out = {}
    for k, s in (secs.items() if isinstance(secs, dict) else []):
        if isinstance(s, dict):
            out[_name(k)] = {"clearing_price_usd": _num(s.get("clearing_price_usd")),
                                               "base_price_usd": _num(s.get("base_price_usd")),
                                               "saturation_ratio": _num(s.get("saturation_ratio"), 3)}
    return out


def _leaderboard(path: Path, company_id: str | None):
    d = jload(path, {}) or {}
    rows = d.get("leaderboard") if isinstance(d, dict) else d
    top, us = [], {}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        sc = r.get("score") or {}
        rank, nev = r.get("rank"), _num(sc.get("net_economic_value", r.get("net_economic_value")))
        if isinstance(rank, int) and rank <= 10:
            top.append({"rank": rank, "name": _name(sc.get("name") or r.get("name")), "nev": nev})
        if company_id and (sc.get("company_id") or r.get("company_id")) == company_id:
            us = {"rank": rank if isinstance(rank, int) else None, "nev": nev}
    return sorted(top, key=lambda x: x["rank"]), us


def _quoted_total(pb: dict) -> float:
    t = 0.0
    for s in pb.get("steps") or []:
        q = s.get("quote_usd")
        for x in (q if isinstance(q, list) else [q]):
            v = _num(x)
            t += v or 0.0
    return round(t, 2)


def _playbooks(conn, tick, history_path, macro_path) -> list[dict]:
    out = []
    for pid in pbk.playbook_ids(conn, open_only=False):
        pb, cur = pbk.spec(conn, pid), pbk.current(conn, pid)
        if not pb or not cur:
            continue
        try:
            nx = pbk.plan_next(conn, pid, tick, risk_history_path=history_path, macro_path=macro_path)
            nxt = {"kind": nx.kind, "step": _name(nx.step), "gate": _gate_why(nx.why),
                   "quote_usd": _num(nx.quote_usd) if nx.action else None}
        except Exception as e:  # noqa: BLE001
            nxt = {"kind": "error", "gate": type(e).__name__}
        gates = {}
        for s in pb.get("steps") or []:
            g = s.get("gates") or {}
            for key in ("max_risk_pct_sustained", "min_macro_price", "not_after_tick"):
                if g.get(key) is not None:
                    v = g[key]
                    gates[f"{_name(s['id'])}.{key}"] = ({k: (_num(x) if not isinstance(x, str) else _name(x))
                                                        for k, x in v.items()} if isinstance(v, dict) else _num(v))
        cfg = autogate.settings(pb)
        out.append({"id": _name(pid), "exclusive": bool(pb.get("exclusive")), "fsm": _name(cur["step"]),
                    "steps_done": f"{len(pbk.variables(conn, pid))}/{len(pb.get('steps') or [])}",
                    "next": nxt, "spend_usd": _num(autogate.spend_usd(conn, pid)),
                    "quoted_total_usd": _quoted_total(pb), "gates": gates,
                    "cap_usd": cfg["cap"], "max_launches": cfg["max_launches"]})
    return out


def exclusive_ids(conn) -> list[str]:
    ids = []
    for pid in pbk.playbook_ids(conn, open_only=True):
        if (pbk.spec(conn, pid) or {}).get("exclusive") and _name(pid) == pid:
            ids.append(pid)
    return ids


_SUMMARY_RE = re.compile(r"[^A-Za-z0-9 .,:;()/%$_+\-]")


def optional_playbooks(conn) -> list[dict]:
    """Loaded "optional": true playbooks: id, our own fable_summary (sanitized), quoted spend."""
    out = []
    for pid in pbk.playbook_ids(conn, open_only=True):
        pb = pbk.spec(conn, pid) or {}
        if pb.get("optional") is True and _name(pid) == pid:
            out.append({"id": pid, "description": _SUMMARY_RE.sub("", str(pb.get("fable_summary") or ""))[:200],
                        "quoted_total_usd": _quoted_total(pb)})
    return out


def current_tick(conn, status_path: Path = STATUS) -> int | None:
    t, _ = m1.latest_packet(conn, "telemetry_pulse")
    st = jload(status_path, {}) or {}
    cands = [x for x in (t, st.get("tick")) if isinstance(x, int)]
    return max(cands) if cands else None


def build_snapshot(conn, tick: int | None = None, *, history_path: Path = RISK_HISTORY, macro_path: Path = MACRO,
                   leaderboard_path: Path = LEADERBOARD, status_path: Path = STATUS) -> dict:
    """Numbers (and sanitized team/playbook labels) only. Never reads dm/listing/comms/contract text."""
    tick = tick if tick is not None else current_tick(conn, status_path)
    envrow = conn.execute("SELECT value FROM meta WHERE key = 'env'").fetchone()
    company = ((envrow or [{}])[0] or {}).get("company_id")
    _, cash = autogate.pulse_cash(conn)
    top, us = _leaderboard(leaderboard_path, company)
    now, last20, age = _risk(history_path)
    row = budget.get_row(conn) or {}
    st = budget.status(conn, tick) if row else {}
    end = st.get("endgame_end_tick")
    caps = sorted({autogate.settings(pbk.spec(conn, p))["cap"] for p in pbk.playbook_ids(conn, open_only=False)}
                  - {None})
    return {"tick": tick, "ticks_left": (end - tick) if isinstance(end, int) and isinstance(tick, int) else None,
            "endgame_start_tick": st.get("endgame_start_tick"),
            "us": {"cash": _num(cash), "nev": us.get("nev"), "rank": us.get("rank")}, "top10": top,
            "risk_now": now, "risk_last20": last20, "risk_age_s": age, "macro": _macro(macro_path),
            "playbooks": _playbooks(conn, tick, history_path, macro_path),
            "budget": {"floor_usd": _num(row.get("floor_usd")), "cap_usd": caps or [autogate.DEFAULT_MAX_TOTAL_USD],
                       "spendable_above_floor": _num(st.get("spendable_above_floor"))},
            "allowed_playbook_ids": exclusive_ids(conn),
            "optional_playbooks": optional_playbooks(conn),
            "launches": {"earth_launches_all_playbooks": autogate.all_earth_launches(conn),
                         "second_launch_evidence": autogate.second_launch_evidence(conn, tick) is None},
            "outer_bounds": {"outer_floor_usd": autogate.OUTER_FLOOR_USD,
                             "budget_usd_max": autogate.FABLE_BUDGET_BOUNDS[1],
                             "max_launches_max": autogate.FABLE_LAUNCH_BOUNDS[1]}}


KEYS = ("decision", "playbook_id", "risk_pct", "price_usd", "samples", "enable_tariffs", "budget_usd",
        "max_launches", "enable_playbooks", "risk_estimate", "reason")


def schema(ids: list[str], opt: list[str] | None = None) -> dict:
    return {"type": "object", "additionalProperties": False,
            "required": list(KEYS),
            "properties": {
                "budget_usd": {"type": "number", "description": "0..1000000"},
                "max_launches": {"type": "integer", "description": "1..2"},
                "enable_playbooks": {"type": "array",
                                     "items": ({"type": "string", "enum": opt} if opt else {"type": "string"})},
                "risk_estimate": {"type": "string", "description": "<= 200 chars"},
                "decision": {"type": "string", "enum": list(autogate.FABLE_DECISIONS)},
                "playbook_id": {"anyOf": ([{"type": "string", "enum": ids}] if ids else []) + [{"type": "null"}]},
                "risk_pct": {"type": "number", "description": "5..25"},
                "price_usd": {"type": "number", "description": "200..450"},
                "samples": {"type": "integer", "description": "10..30"},
                "enable_tariffs": {"type": "boolean"},
                "reason": {"type": "string", "description": "<= 400 chars"}}}


def validate(out, ids: list[str], opt: list[str] | None = None) -> dict | None:
    """Strict: exact keys and types, arm needs an allowed id, enable_playbooks only loaded optional ids; numbers
    clamped. None => hold."""
    if not isinstance(out, dict) or set(out) != set(KEYS):
        return None
    ep = out["enable_playbooks"]
    if not isinstance(ep, list) or not isinstance(out["risk_estimate"], str):
        return None
    ep = [x for x in ep if isinstance(x, str) and x in (opt or [])]      # unknown ids dropped (never enabled)
    ml = out["max_launches"]
    if isinstance(ml, bool) or not isinstance(ml, (int, float)) or (isinstance(ml, float) and ml % 1):
        return None
    bu = autogate._clamp(out["budget_usd"], *autogate.FABLE_BUDGET_BOUNDS)
    if bu is None:
        return None
    if out["decision"] not in autogate.FABLE_DECISIONS or not isinstance(out["enable_tariffs"], bool) \
            or not isinstance(out["reason"], str):
        return None
    pb = out["playbook_id"]
    if pb is not None and pb not in ids:
        return None
    if out["decision"] == "arm" and pb is None:
        return None
    b = autogate.FABLE_BOUNDS
    r = autogate._clamp(out["risk_pct"], *b["risk_pct"])
    p = autogate._clamp(out["price_usd"], *b["price_usd"])
    s = autogate._clamp(out["samples"], *b["samples"], cast=int)
    if r is None or p is None or s is None or (isinstance(out["samples"], float) and out["samples"] % 1):
        return None
    return {"decision": out["decision"], "playbook_id": pb if out["decision"] == "arm" else None, "risk_pct": r,
            "price_usd": p, "samples": s, "enable_tariffs": out["enable_tariffs"], "budget_usd": bu,
            "max_launches": autogate._clamp(ml, *autogate.FABLE_LAUNCH_BOUNDS, cast=int),
            "enable_playbooks": sorted(set(ep)),
            "risk_estimate": out["risk_estimate"].replace("\n", " ")[:autogate.FABLE_RISK_EST_MAX],
            "reason": out["reason"].replace("\n", " ")[:400]}


def hold(reason: str) -> dict:
    return {"decision": "hold", "playbook_id": None, "risk_pct": None, "price_usd": None, "samples": None,
            "enable_tariffs": None, "budget_usd": None, "max_launches": None, "enable_playbooks": [],
            "risk_estimate": None, "reason": reason[:400], "fallback": True}


def call_fable(system: str, user: str, ids: list[str], client=None, opt: list[str] | None = None):
    """(raw dict | None, model, why). client is injectable for tests."""
    if client is None:
        key = env.get("ANTHROPIC_API_KEY")
        if not key:
            return None, MODEL, "no api key"
        import anthropic
        client = anthropic.Anthropic(api_key=key, timeout=300, max_retries=1)
    try:
        r = client.beta.messages.create(
            model=MODEL, max_tokens=16000, system=system,
            output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema(ids, opt)}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content": user}])
    except Exception as e:  # noqa: BLE001  never print secrets
        return None, MODEL, f"llm error {type(e).__name__}: {str(e)[:160]}"
    model = getattr(r, "model", MODEL)
    if r.stop_reason == "refusal":
        return None, model, "refusal"
    if r.stop_reason == "max_tokens":
        return None, model, "max_tokens"
    txt = "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()
    try:
        return json.loads(txt), model, "ok"
    except ValueError:
        return None, model, "unparseable output"


def prompts(snap: dict) -> tuple[str, str]:
    return PROMPT.read_text(), "INPUT\n" + json.dumps(snap, separators=(",", ":"), default=str)


def decide(conn, tick: int | None = None, *, client=None, **paths) -> tuple[dict, dict]:
    snap = build_snapshot(conn, tick, **paths)
    ids = snap["allowed_playbook_ids"]
    opt = [o["id"] for o in snap["optional_playbooks"]]
    system, user = prompts(snap)
    raw, model, why = call_fable(system, user, ids, client, opt)
    pol = validate(raw, ids, opt) if raw is not None else None
    if pol is None:
        pol = hold(f"fallback hold: {why if raw is None else 'invalid output'}")
    t = snap["tick"]
    pol.update(tick=t, ts=datetime.now().astimezone().isoformat(timespec="seconds"), model=model,
               valid_until_tick=(t + VALID_TICKS) if isinstance(t, int) else None,
               cash_at_policy=snap["us"]["cash"])          # code-side cash for the overlay floor (not from Fable)
    return pol, snap


def write(conn, pol: dict) -> None:
    from psycopg.types.json import Jsonb
    conn.execute("""INSERT INTO meta (key, value, updated_at) VALUES ('fable_policy', %s, now())
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (Jsonb(pol),))
    if isinstance(pol.get("enable_tariffs"), bool) and not pol.get("fallback"):
        conn.execute("""INSERT INTO meta (key, value, updated_at) VALUES ('tariffs_enabled', %s, now())
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                     (Jsonb({"enabled": pol["enable_tariffs"], "by": "fable", "tick": pol["tick"]}),))
    conn.execute("""INSERT INTO decisions (event_id, role, candidate_id, reason, tick, payload)
                    VALUES (%s, 'fable', %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING""",
                 (f"fable:policy:{pol['tick']}:{pol['ts']}", pol["decision"], pol["reason"], pol["tick"], Jsonb(pol)))
    gates = (f" risk<={pol['risk_pct']:.0f}%x{pol['samples']} price>=${pol['price_usd']:.0f}"
             if pol.get("risk_pct") is not None else "")
    knobs = (f" budget=${pol['budget_usd']:.0f} launches={pol['max_launches']}"
             f" enable={','.join(pol.get('enable_playbooks') or []) or '-'}" if pol.get("budget_usd") is not None else "")
    line = (f"{datetime.now().strftime('%H:%M:%S')} t{pol['tick']} Fable decides {pol['decision']}"
            f"{' ' + pol['playbook_id'] if pol.get('playbook_id') else ''}{gates}{knobs}: {pol['reason'][:180]}"
            f" | risk: {(pol.get('risk_estimate') or '-')[:200]}")
    with open(NARRATION, "a") as f:
        f.write(line + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry", action="store_true", help="print the validated decision; write nothing")
    ap.add_argument("--every-ticks", type=int, default=20)
    a = ap.parse_args(argv)
    last = None
    while True:
        try:
            with env.connect() as conn:
                conn.autocommit = True
                t = current_tick(conn)
                if a.once or (isinstance(t, int) and (last is None or t - last >= a.every_ticks)):
                    pol, _ = decide(conn, t)
                    print(json.dumps(pol), flush=True)
                    if not a.dry:
                        write(conn, pol)
                    last = t
        except Exception as e:  # noqa: BLE001  never crash the loop, never print secrets
            print(f"[decider] error {type(e).__name__}: {str(e)[:160]}", file=sys.stderr, flush=True)
        if a.once:
            return 0
        time.sleep(15)


if __name__ == "__main__":
    sys.exit(main())
