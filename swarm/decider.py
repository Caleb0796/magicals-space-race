#!/usr/bin/env python3
"""Fable soft-decision layer (owner 2026-12-12 14:09 "a, and complete autonomous").

Owner 14:26 "让fable合理估计风险自行判断": Fable also sets budget_usd, max_launches, enable_playbooks and a
risk_estimate; code bounds them (daemon/autogate OUTER_FLOOR_USD, launch evidence, optional parking).
Every 20 ticks: numbers-only snapshot -> claude-fable-5-2 (effort high, JSON-schema output) -> strict validate/clamp
-> meta 'fable_policy' (read by daemon/autogate.fable_policy on every gate evaluation) + decisions row + narration.
Never sends actions. Never includes free text written by other teams (no dm bodies, listings, comms, contract terms):
team names are reduced to [A-Za-z0-9 ._-], 24 chars. Hard rails stay in code (see daemon/playbook.py docstring).
Black-swan EVENT MODE (owner 2026-12-12 14:40): `--once --event <key>` (run by swarm/sentinel.py) adds an "event"
section built from meta 'black_swan_last' (numbers only), the last 10 risk samples per target node, price history
(logs/macro_history.jsonl if present) and rank thresholds; the resulting policy carries event_key and is valid for
EVENT_VALID_TICKS (30) instead of 60. The sentinel's meta 'emergency_pause' is a hard rail in daemon/autogate.py
that no policy can lift; the snapshot only reports whether it is on.
Usage: .venv/bin/python swarm/decider.py [--once] [--dry] [--every-ticks 20] [--event KEY]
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
EVENT_VALID_TICKS = 30
MACRO_HISTORY = LOGS / "macro_history.jsonl"
EVENT_SAMPLES = 10
EVENT_KINDS = ("threat", "opportunity", "info")
SEVERITY_WORDS = ("low", "medium", "high", "critical")
_KEY_RE = re.compile(r"[^A-Za-z0-9._:\-]")
_NAME_RE = re.compile(r"[^A-Za-z0-9 ._\-]")


def _name(s) -> str:
    return _NAME_RE.sub("", str(s or ""))[:24].strip()


def _num(v, nd=2):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if x == x else None


def _pbid(pid) -> str:
    """Playbook ids are code identifiers (autogate._PB_ID_RE, <= 64 chars): kept whole so arm can name any loaded
    exclusive playbook (e.g. tenerife_leo_return_beam_v1); anything else is reduced like a label."""
    return pid if isinstance(pid, str) and autogate._PB_ID_RE.match(pid) else _name(pid)


def _gate_why(why) -> str:
    """Code-generated gate reason, cut before any receipt summary (server/rival text) it may quote."""
    s = str(why or "")
    if s.startswith("EMERGENCY PAUSE"):
        return "EMERGENCY PAUSE"                     # sentinel's reason text is never shown to Fable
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
        out.append({"id": _pbid(pid), "exclusive": bool(pb.get("exclusive")), "fsm": _name(cur["step"]),
                    "steps_done": f"{len(pbk.variables(conn, pid))}/{len(pb.get('steps') or [])}",
                    "next": nxt, "spend_usd": _num(autogate.spend_usd(conn, pid)),
                    "quoted_total_usd": _quoted_total(pb), "gates": gates,
                    "cap_usd": cfg["cap"], "max_launches": cfg["max_launches"],
                    "target_nodes": sorted(_name(n) for n in autogate.pause_targets(pb)[0])})
    return out


def exclusive_ids(conn) -> list[str]:
    ids = []
    for pid in pbk.playbook_ids(conn, open_only=True):
        if (pbk.spec(conn, pid) or {}).get("exclusive") and _pbid(pid) == pid:
            ids.append(pid)
    return ids


_SUMMARY_RE = re.compile(r"[^A-Za-z0-9 .,:;()/%$_+\-]")


def optional_playbooks(conn) -> list[dict]:
    """Loaded "optional": true playbooks: id, our own fable_summary (sanitized), quoted spend."""
    out = []
    for pid in pbk.playbook_ids(conn, open_only=True):
        pb = pbk.spec(conn, pid) or {}
        if pb.get("optional") is True and _pbid(pid) == pid:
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
            "emergency_pause": pause_state(conn, tick),
            "candidates": candidates(conn, tick),
            "optional_playbooks": optional_playbooks(conn),
            "launches": {"earth_launches_all_playbooks": autogate.all_earth_launches(conn),
                         "second_launch_evidence": autogate.second_launch_evidence(conn, tick) is None},
            "outer_bounds": {"outer_floor_usd": autogate.OUTER_FLOOR_USD,
                             "budget_usd_max": autogate.FABLE_BUDGET_BOUNDS[1],
                             "max_launches_max": autogate.FABLE_LAUNCH_BOUNDS[1]}}


def _key(s) -> str:
    """Identifier only: first whitespace-separated token, [A-Za-z0-9._:-], 40 chars."""
    t = str(s or "").split()
    return _KEY_RE.sub("", t[0] if t else "")[:40]


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def pause_state(conn, tick) -> dict:
    """Sentinel's emergency pause as code sees it (bool + ticks only; the reason text is not shown to Fable)."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'emergency_pause'").fetchone()
    except Exception:  # noqa: BLE001
        row = None
    v = row[0] if row and isinstance(row[0], dict) else {}
    st = autogate.emergency_state(conn, tick)
    return {"active": st is not None, "scope": st["scope"] if st else None,
            "nodes": sorted(_name(n) for n in st["nodes"]) if st else [],
            "since_tick": _int(v.get("since_tick")), "until_tick": _int(v.get("until_tick"))}


def _numbers(d, depth: int = 0) -> dict:
    """Numbers-only copy of the sentinel's event numbers: sanitized keys, numeric / bool scalars, short numeric lists,
    one nested level; any string value is dropped."""
    out = {}
    for k, v in (list(d.items())[:32] if isinstance(d, dict) else []):
        k = _key(k)
        if not k:
            continue
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, (int, float)):
            out[k] = _num(v, 4)
        elif isinstance(v, list):
            out[k] = [_num(x, 4) for x in v[:20] if isinstance(x, (int, float)) and not isinstance(x, bool)]
        elif isinstance(v, dict) and depth == 0:
            out[k] = _numbers(v, 1)
    return out


CAND_MAX_AGE_TICKS = 150
_LABEL_RE = re.compile(r"[^A-Za-z0-9 ._:\-]")


def _label(v, n: int = 40):
    return v if isinstance(v, bool) else (_num(v, 4) if isinstance(v, (int, float)) else
                                          (_LABEL_RE.sub("", str(v))[:n].strip() if v is not None else None))


def candidates(conn, tick) -> dict | None:
    """meta 'candidates_latest' (code-judged candidate table, owner plan E1) if younger than 150 ticks, else None.
    Numbers and sanitized labels only."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'candidates_latest'").fetchone()
    except Exception:  # noqa: BLE001
        return None
    v = row[0] if row else None
    if not isinstance(v, dict) or _int(v.get("tick")) is None or not isinstance(tick, int):
        return None
    if not (0 <= tick - v["tick"] < CAND_MAX_AGE_TICKS):
        return None
    rows = []
    for cnd in (v.get("candidates") if isinstance(v.get("candidates"), list) else [])[:16]:
        if not isinstance(cnd, dict):
            continue
        rows.append({"id": _pbid(cnd.get("id")), "node": _name(cnd.get("node")), "timing": _label(cnd.get("timing"), 24),
                     "exp_dnev": _num(cnd.get("exp_dnev")), "p_reach_rank6": _num(cnd.get("p_reach_rank6"), 4),
                     "cost": _num(cnd.get("cost")), "survival_prob_used": _num(cnd.get("survival_prob_used"), 4),
                     "rejected_reason": _label(cnd.get("rejected_reason"), 60)})
    return {"tick": v["tick"], "age_ticks": tick - v["tick"], "gap_to_rank6_usd": _num(v.get("gap_to_rank6_usd")),
            "best_id": _pbid(v.get("best_id")) if v.get("best_id") is not None else None, "candidates": rows}


def black_swan(conn) -> dict | None:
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
    if not isinstance(v, dict):
        return None
    sev = v.get("severity")
    sev = sev.lower() if isinstance(sev, str) and sev.lower() in SEVERITY_WORDS else _num(sev)
    return {"key": _key(v.get("key")), "kind": v.get("kind") if v.get("kind") in EVENT_KINDS else "unknown",
            "opportunity_check": v.get("opportunity_check") is True,
            "severity": sev, "tick": _int(v.get("tick")), "numbers": _numbers(v.get("numbers"))}


def _risk_last(path: Path, nodes, n: int = EVENT_SAMPLES) -> dict:
    try:
        lines = autogate._tail_lines(Path(path), n)
    except OSError:
        return {}
    rows = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    out = {"ticks": [_int(r.get("tick")) for r in rows]}
    for nd in nodes:
        out[nd] = [_num((r.get("risk") or {}).get(nd)) if isinstance(r.get("risk"), dict) else None for r in rows]
    return out


def _price_history(path: Path, n: int = EVENT_SAMPLES) -> dict | None:
    """Per-sector clearing_price_usd over the last n lines of logs/macro_history.jsonl (None if absent)."""
    try:
        lines = autogate._tail_lines(Path(path), n)
    except OSError:
        return None
    if not lines:
        return None
    ticks, secs = [], {}
    rows = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    for i, r in enumerate(rows):
        ticks.append(_int(r.get("tick")))
        ss = (r.get("macro_economy") or {}).get("sectors") if isinstance(r.get("macro_economy"), dict) else None
        ss = ss if isinstance(ss, dict) else (r.get("sectors") if isinstance(r.get("sectors"), dict) else {})
        for k, sv in list(ss.items())[:16]:
            price = sv.get("clearing_price_usd") if isinstance(sv, dict) else sv
            secs.setdefault(_name(k), [None] * len(rows))[i] = _num(price)
    return {"ticks": ticks, "clearing_price_usd": secs}


def _rank_thresholds(top: list[dict], us: dict) -> dict:
    nev = {r["rank"]: r["nev"] for r in top}
    my_rank, my_nev = us.get("rank"), us.get("nev")
    nxt = nev.get(my_rank - 1) if isinstance(my_rank, int) and my_rank > 1 else None
    return {"nev_rank1": nev.get(1), "nev_rank3": nev.get(3), "nev_rank5": nev.get(5), "nev_rank10": nev.get(10),
            "our_rank": my_rank, "our_nev": my_nev,
            "nev_gap_to_next_rank": _num(nxt - my_nev) if nxt is not None and my_nev is not None else None}


def target_nodes(snap: dict) -> list[str]:
    nodes = set(WATCH_NODES)
    for p in snap.get("playbooks") or []:
        for k, v in (p.get("gates") or {}).items():
            if k.endswith("max_risk_pct_sustained") and isinstance(v, dict) and isinstance(v.get("node"), str):
                nodes.add(_name(v["node"]))
    return sorted(n for n in nodes if n)


def event_section(conn, key: str, snap: dict, *, history_path: Path = RISK_HISTORY,
                  macro_history_path: Path = MACRO_HISTORY) -> dict:
    """Numbers-only EVENT block. Never copies the sentinel's reason text or any server/rival free text."""
    ev = black_swan(conn)
    lb = snap.get("us") or {}
    return {"arg_key": _key(key), "black_swan": ev, "matches_last": bool(ev and ev["key"] == _key(key)),
            "emergency_pause": snap.get("emergency_pause") or pause_state(conn, snap.get("tick")),
            "risk_last10": _risk_last(history_path, target_nodes(snap)),
            "price_history": _price_history(macro_history_path),
            "rank_thresholds": _rank_thresholds(snap.get("top10") or [], lb),
            "policy_valid_ticks": EVENT_VALID_TICKS}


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


def decide(conn, tick: int | None = None, *, client=None, event: str | None = None,
           macro_history_path: Path = MACRO_HISTORY, **paths) -> tuple[dict, dict]:
    snap = build_snapshot(conn, tick, **paths)
    if event:
        snap["event"] = event_section(conn, event, snap, history_path=paths.get("history_path", RISK_HISTORY),
                                      macro_history_path=macro_history_path)
    ids = snap["allowed_playbook_ids"]
    opt = [o["id"] for o in snap["optional_playbooks"]]
    system, user = prompts(snap)
    raw, model, why = call_fable(system, user, ids, client, opt)
    pol = validate(raw, ids, opt) if raw is not None else None
    if pol is not None and pol["decision"] == "arm":          # never route into a node-scoped emergency pause
        st = autogate.emergency_state(conn, snap["tick"])
        tg, known = autogate.pause_targets(pbk.spec(conn, pol["playbook_id"]))
        if st and st["scope"] == "nodes" and ((tg & st["nodes"]) or not known):
            pol, raw, why = None, None, f"arm {pol['playbook_id']} targets a node under emergency pause"
    if pol is None:
        pol = hold(f"fallback hold: {why if raw is None else 'invalid output'}")
    t = snap["tick"]
    pol.update(tick=t, ts=datetime.now().astimezone().isoformat(timespec="seconds"), model=model,
               valid_until_tick=(t + (EVENT_VALID_TICKS if event else VALID_TICKS)) if isinstance(t, int) else None,
               cash_at_policy=snap["us"]["cash"])          # code-side cash for the overlay floor (not from Fable)
    if event:
        pol["event_key"] = _key(event)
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
    ev = f" [EVENT {_key(pol['event_key'])}]" if pol.get("event_key") else ""
    line = (f"{datetime.now().strftime('%H:%M:%S')} t{pol['tick']}{ev} Fable decides {pol['decision']}"
            f"{' ' + pol['playbook_id'] if pol.get('playbook_id') else ''}{gates}{knobs}: {pol['reason'][:180]}"
            f" | risk: {(pol.get('risk_estimate') or '-')[:200]}")
    with open(NARRATION, "a") as f:
        f.write(line + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry", action="store_true", help="print the validated decision; write nothing")
    ap.add_argument("--every-ticks", type=int, default=20)
    ap.add_argument("--event", default=None, help="black-swan key (sentinel): event snapshot, 30-tick policy")
    a = ap.parse_args(argv)
    last = None
    while True:
        try:
            with env.connect() as conn:
                conn.autocommit = True
                t = current_tick(conn)
                if a.once or (isinstance(t, int) and (last is None or t - last >= a.every_ticks)):
                    pol, _ = decide(conn, t, event=a.event if a.once else None)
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
