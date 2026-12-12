"""Playbook executor: a generic, restart-safe multi-step action runner (zero-g route and friends).

State lives only in `fsm` (append-only; kind='task', payload.task_type='playbook') plus the playbook's own
action_batches rows (task_id = playbook id, step = step id). No in-memory state => a new executor picks up
mid-run without double sends (same idem keys; send_batch returns the existing row).

Playbook JSON (native):
  {"id": "zfab1", "steps": [
     {"id": "reg", "actions": [{"kind": "register_blueprint", ...}], "capture": {"bp": "created_id"}},
     {"id": "build", "actions": [{"kind": "build_assembly", "blueprint_id": "{{reg.created_id}}", ...}],
      "quote_usd": 110000, "gates": {"approve": true, "max_quote_usd": 120000}, "on_fail": "retry:1"},
     {"id": "launch", "actions": [...], "gates": {"weather_clear": true,
      "max_risk_pct_at": {"node": "sso_polar", "pct": 40}, "not_before_tick": 3000}, "timeout_ticks": 40}]}
  step keys: id, actions (sent one per batch, in order), expect {ok: true, summary_regex?}, capture
  {var: "created_id" | "summary" | <receipt field> | "re:<regex on summary, group 1>"}, gates, timeout_ticks
  (open batch older than this => problem row, never a resend), on_fail "stop" | "retry:N",
  quote_usd (number | list per action; spot_trade buys default to config.quote_spot; unknown paid kinds
  need it, else budget refuses), parallel (true: send matchable actions without waiting for each receipt).
  Placeholders: {{step.created_id}} (last created_id of that step), {{step.N.created_id}}, {{step.<var>}}.
  Executor fields never go into the action objects (the server denies unknown fields).
Also loads the planners' shapes: {"stages": [{"stage", "actions", ...}]} and {"batches": [{"id", "post":
{"actions"}}]}; imported steps get gates.approve on costed steps (budget.quote_action > 0 or unknown) and on
launches; launch_transit steps also weather_clear + max_risk_pct_at {fab node, 10 %}; and
"<X from <kind> receipt>" becomes {{<step with that kind>.N.created_id}}.

Hands-off fields (owner 2026-12-12 13:48; checks live in daemon/autogate.py, all fail closed):
  playbook level: "auto": true (approve gates pass by themselves, EXCEPT steps with scrap_assembly and any
    costed action whose quote would push the playbook's spend above "max_total_usd" (default 400000 when auto):
    those get an approval human_requests row and wait for a person), "max_total_usd", "max_launches" (Earth
    launch_transit sends of this playbook, every state but REJECTED, failed attempts included).
  gates: "not_after_tick" (past it => FAILED), "max_risk_pct_sustained": {node, pct, samples=20}
    (logs/risk_history.jsonl), "min_macro_price": {sector, usd} (ops/live/macro.json < 150 s old).
  fable knobs (owner 14:26, valid non-hold policy): budget_usd replaces exclusive playbooks' max_total_usd and sets
    an overlay floor max(cash_at_policy - budget_usd, OUTER_FLOOR_USD 3M) on top of meta floor_usd (any valid
    policy: floor >= 3M); max_launches is global across playbooks, 2 only with autogate.second_launch_evidence;
    "optional": true playbooks are parked (all steps) unless listed in enable_playbooks.
  fable overlay (meta 'fable_policy', swarm/decider.py; autogate.fable_policy): while tick <= valid_until_tick,
    "pause" holds every costed step and Earth launch (wait), "arm" lets only its exclusive playbook pass them,
    "arm"/"set_gates" replace the pct/samples/usd of the two soft gates above (clamped 5..25 %, 10..30, $200..450).
    Stale/invalid/missing => the playbook's own gates. Hard rails never read the policy.
  emergency pause (HARD, meta 'emergency_pause', swarm/sentinel.py; autogate.emergency_pause): while active is
    literally true and tick <= until_tick, every costed step and Earth launch waits with the pause reason; scope
    "global" (or missing/malformed) = every playbook, scope "nodes" = playbooks whose target node (spec
    "target_node", else launch_transit destination_node; unknown => paused) is listed. Checked before the Fable
    overlay, so no fable_policy lifts it. Free steps still run.
  always: launch_transit refused from budget endgame_start_tick; a costed action/stand refused when newest
    telemetry_pulse cash - quote < meta budget floor_usd. Spend (non-released reservations m2:<pb>:* and
    stand:pb:<pb>:*) is stamped as spend_usd into fsm payloads (LEDGER row after each costed send).
  stand step: {"id", "stand": {"kind": "flight"|"autonomy", "body": {...}}, "expect": {"passed": true}} runs
    once through daemon/stand.py (req_id pb:<pb>:<step>; approve gate implied); not PASSED => FAILED.

API:  create(conn, pb) / plan_next(conn, pb_id, tick) (pure read; shadow) / advance(conn, pb_id, tick,
      client=, writer=) (lock holder; sends via m2.submit -> send_batch, which checks writer/lock/allowed
      kinds; budget reserves paid actions).
CLI:  .venv/bin/python daemon/playbook.py load <file.json> [--id X] [--skip A,B] | status |
      approve <human_request_id> | cancel <pb_id>
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from daemon import autogate, budget, config, handover, m1, m2, stand  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
LIVE_CATALOG = REPO / "ops" / "live" / "catalog.json"
CATALOG_MAX_AGE_S = 120
TASK_TYPE = "playbook"
TERMINAL = {"DONE", "FAILED", "CANCELLED"}
OPEN = ("KEYED", "SENT", "QUEUED", "DEFERRED", "UNKNOWN", "RECONCILING", "INCIDENT")
FAILED_STATES = ("REJECTED", "RECEIPT_FAIL")
DEFAULT_TIMEOUT = 40
# kinds send_batch.match_receipt can claim by text (others are claimed by tick window: one at a time)
MATCHABLE = {"spot_trade", "refuel_assembly", "bind_flight_software", "bind_site_autonomy", "deploy_kit",
             "upload_flight_software", "upload_site_autonomy", "build_assembly", "register_blueprint"}
FREE_KINDS = {"register_blueprint", "upload_flight_software", "upload_site_autonomy", "bind_flight_software",
              "bind_site_autonomy", "deploy_kit", "launch_transit", "refuel_assembly", "transfer_cargo",
              "set_policy", "set_peering_policy"}
FAB_NODE = "sso_polar"             # import default for the launch risk gate (coordinator 2026-12-12)
IMPORT_RISK_PCT = 10.0
ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
PH_RE = re.compile(r"\{\{\s*([A-Za-z0-9_\-]+)((?:\.[A-Za-z0-9_\-]+)+)\s*\}\}")
ANGLE_RE = re.compile(r"<[A-Z][A-Z0-9_]*(?:\s[^<>\n]*)?>")
FROM_RE = re.compile(r"<([A-Z][A-Z0-9_]*) from (\w+) receipt>")
CODE_KEYS = {"source", "code", "script", "program_source", "booster_script", "booster_source"}
_now = time.time


@dataclass
class Proposal:
    kind: str                      # action | transition | wait | approval | blocked | problem | done
    why: str
    step: str | None = None        # playbook step id
    next_step: str | None = None   # fsm row step for a transition
    action: dict | None = None
    sub: str | None = None         # action index
    attempt: int = 1
    quote_usd: float | None = 0.0
    evidence: dict = field(default_factory=dict)

    def brief(self) -> dict:
        a = dict(self.action or {})
        for k in CODE_KEYS & a.keys():
            a[k] = f"<{len(str(a[k]))} bytes>"
        return {k: v for k, v in {"kind": self.kind, "step": self.step, "next": self.next_step, "why": self.why,
                                  "action": a or None, "quote_usd": self.quote_usd if self.action else None,
                                  "attempt": self.attempt if self.action else None}.items() if v is not None}


# ---------------------------------------------------------------- spec

def _costed(a: dict) -> bool:
    """True when the action may spend money (or its price is unknown)."""
    if hasattr(budget, "quote_action"):
        try:
            q = budget.quote_action(a, None)
        except Exception:  # noqa: BLE001
            q = None
        return q is None or q > 0
    return a.get("kind") not in FREE_KINDS and not (a.get("kind") == "spot_trade"
                                                     and float(a.get("delta_tonnes") or 0) < 0)


def _norm_step(s: dict, i: int) -> dict:
    sid = str(s.get("id") or f"s{i + 1}")
    if not ID_RE.match(sid):
        raise ValueError(f"step id {sid!r}: letters, digits, _ and - only")
    acts = s.get("actions")
    st = s.get("stand")
    if st is not None:
        if acts:
            raise ValueError(f"step {sid}: a step has either 'actions' or 'stand', not both")
        if not isinstance(st, dict) or st.get("kind") not in stand.FEES or not isinstance(st.get("body"), dict):
            raise ValueError(f"step {sid}: stand must be {{kind: flight|autonomy, body: {{...}}}}")
        acts = []
    elif not isinstance(acts, list) or not acts or not all(isinstance(a, dict) and a.get("kind") for a in acts):
        raise ValueError(f"step {sid}: actions must be a non-empty list of {{kind: ...}}")
    of = str(s.get("on_fail") or "stop")
    if of != "stop" and not re.fullmatch(r"retry:\d+", of):
        raise ValueError(f"step {sid}: on_fail must be 'stop' or 'retry:N'")
    q = s.get("quote_usd")
    if isinstance(q, list) and len(q) != len(acts):
        raise ValueError(f"step {sid}: quote_usd list must have one entry per action")
    out = {"id": sid, "actions": acts,
           "expect": dict(s.get("expect") or ({"passed": True} if st is not None else {"ok": True})),
           "capture": dict(s.get("capture") or {}), "gates": dict(s.get("gates") or {}),
           "timeout_ticks": int(s.get("timeout_ticks") or DEFAULT_TIMEOUT), "on_fail": of}
    if st is not None:
        out["stand"] = {"kind": st["kind"], "body": st["body"]}
        out["gates"]["approve"] = True       # stand.send needs an approval row for its req_id
    for k in ("quote_usd", "parallel", "note"):
        if s.get(k) is not None:
            out[k] = s[k]
    return out


def _from_receipt_refs(steps: list) -> None:
    """'<X from deploy_kit receipt>' -> {{<earlier step whose action is deploy_kit>.N.created_id}}."""
    for si, s in enumerate(steps):
        def sub(m):
            for pj in range(si - 1, -1, -1):
                for ai, a in reversed(list(enumerate(steps[pj]["actions"]))):
                    if a.get("kind") == m.group(2):
                        return f"{{{{{steps[pj]['id']}.{ai}.created_id}}}}"
            return m.group(0)
        s["actions"] = _walk(s["actions"], lambda v: FROM_RE.sub(sub, v))


def normalize(pb: dict, pb_id: str | None = None, skip: set | None = None) -> dict:
    """Native {id, steps} or planners' {stages} / {batches} -> native, validated."""
    skip = skip or set()
    if "steps" in pb:
        raw, imported = pb["steps"], False
    elif "stages" in pb:
        raw = [{"id": str(s.get("stage") or s.get("id")), "actions": s.get("actions"),
                "note": {k: s[k] for k in ("when", "check") if k in s}} for s in pb["stages"]]
        imported = True
    elif "batches" in pb:
        raw = [{"id": str(b.get("id")), "actions": (b.get("post") or {}).get("actions"),
                "note": {k: b[k] for k in ("when", "note") if k in b}} for b in pb["batches"] if b.get("post")]
        imported = True
    else:
        raise ValueError("playbook needs 'steps' (or planners' 'stages' / 'batches')")
    raw = [s for s in raw if str(s.get("id")) not in skip]
    if imported:
        for s in raw:
            s["id"] = re.sub(r"[^A-Za-z0-9_\-]", "_", s["id"])
            acts = s.get("actions") or []
            s["gates"] = {}
            if any(_costed(a) for a in acts):
                s["gates"]["approve"] = True
            launches = [a for a in acts if a.get("kind") == "launch_transit"]
            if launches:                  # weather + risk at the fab node; launches also need the owner's yes
                d = str(launches[0].get("destination_node") or "")
                s["gates"].update(approve=True, weather_clear=True,
                                  max_risk_pct_at={"node": d if d and not d.startswith("earth") else FAB_NODE,
                                                   "pct": IMPORT_RISK_PCT})
    pid = str(pb_id or pb.get("id") or "")
    if not ID_RE.match(pid):
        raise ValueError(f"playbook id {pid!r}: letters, digits, _ and - only (use --id)")
    steps = [_norm_step(s, i) for i, s in enumerate(raw)]
    if not steps:
        raise ValueError("no steps")
    ids = [s["id"] for s in steps]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate step ids {ids}")
    if imported:
        _from_receipt_refs(steps)
    out = {"id": pid, "steps": steps}
    if "auto" in pb:
        if not isinstance(pb["auto"], bool):
            raise ValueError("auto must be true or false")
        out["auto"] = pb["auto"]
    if pb.get("max_total_usd") is not None:
        out["max_total_usd"] = float(pb["max_total_usd"])
    if pb.get("max_launches") is not None:
        out["max_launches"] = int(pb["max_launches"])
    if pb.get("exclusive") is not None:
        if not isinstance(pb["exclusive"], bool):
            raise ValueError("exclusive must be a bool")
        out["exclusive"] = pb["exclusive"]
    if pb.get("optional") is not None:            # owner 14:26: runs only while Fable's policy enables it
        if not isinstance(pb["optional"], bool):
            raise ValueError("optional must be a bool")
        out["optional"] = pb["optional"]
    if pb.get("target_node") is not None:         # owner 14:44: node-scoped emergency pause target (overrides launches)
        tn = pb["target_node"]
        if not (isinstance(tn, str) and ID_RE.match(tn)) and not (
                isinstance(tn, list) and tn and all(isinstance(x, str) and ID_RE.match(x) for x in tn)):
            raise ValueError("target_node must be a node id or a list of node ids")
        out["target_node"] = tn
    if pb.get("fable_summary") is not None:       # written by us; shown to Fable (sanitized in swarm/decider.py)
        out["fable_summary"] = str(pb["fable_summary"])[:200]
    return out


# ---------------------------------------------------------------- fsm rows

def history(conn, pb_id: str) -> list[dict]:
    return m1.history(conn, pb_id)


def current(conn, pb_id: str) -> dict | None:
    h = history(conn, pb_id)
    return h[-1] if h else None


def spec(conn, pb_id: str) -> dict | None:
    h = history(conn, pb_id)
    if not h or h[0]["payload"].get("task_type") != TASK_TYPE:
        return None
    return h[0]["payload"]["playbook"]


def append(conn, pb_id: str, step: str, payload: dict, *, tick: int | None, expect_version: int,
           evidence_id: str | None = None) -> int:
    """One fsm row, version CAS via UNIQUE(task_id, version)."""
    cur = current(conn, pb_id)
    have = cur["version"] if cur else 0
    if have != expect_version:
        raise RuntimeError(f"fsm version moved: expected {expect_version}, have {have}")
    conn.execute("""INSERT INTO fsm (task_id, version, kind, step, evidence_id, tick, payload)
                    VALUES (%s, %s, 'task', %s, %s, %s, %s)""",
                 (pb_id, have + 1, step, evidence_id, tick, Jsonb(payload)))
    if not conn.autocommit:
        conn.commit()
    return have + 1


def create(conn, playbook: dict, *, tick: int | None = None, pb_id: str | None = None,
           skip: set | None = None, source: str | None = None) -> str:
    pb = normalize(playbook, pb_id, skip)
    if conn.execute("SELECT 1 FROM fsm WHERE task_id = %s", (pb["id"],)).fetchone():
        raise ValueError(f"task id {pb['id']} already exists in fsm")
    append(conn, pb["id"], "LOADED", {"task_type": TASK_TYPE, "playbook": pb, "source": source},
           tick=tick, expect_version=0, evidence_id="playbook")
    return pb["id"]


def playbook_ids(conn, open_only: bool = True) -> list[str]:
    out = []
    for (tid,) in conn.execute("""SELECT DISTINCT task_id FROM fsm WHERE kind = 'task' AND version = 1
                                    AND payload->>'task_type' = %s ORDER BY 1""", (TASK_TYPE,)).fetchall():
        if not open_only or current(conn, tid)["step"] not in TERMINAL:
            out.append(tid)
    return out


# ---------------------------------------------------------------- readers

def step_batches(conn, pb_id: str, sid: str) -> list[dict]:
    rows = conn.execute("""SELECT idem_key, state, actions, receipts, first_send_tick, receipt_tick
                             FROM action_batches WHERE task_id = %s AND step = %s ORDER BY id""",
                        (pb_id, sid)).fetchall()
    out = []
    for k, st, a, r, fst, rt in rows:
        parts = k.split(":")
        out.append({"idem_key": k, "idx": int(parts[2]) if len(parts) > 3 and parts[2].isdigit() else -1,
                    "state": st, "action": (a or [{}])[0], "receipts": r, "first_send_tick": fst,
                    "receipt_tick": rt})
    return out


def _receipt(b: dict) -> dict:
    for e in reversed(b.get("receipts") or []):
        if e.get("kind") == "action_receipt":
            return e.get("data") or {}
    return {}


def _capture(step: dict, oks: dict) -> dict:
    """captures of a step from {action idx: receipt data}."""
    out: dict = {}
    for i in sorted(oks):
        rc = dict(oks[i])
        if not rc.get("created_id"):          # e.g. "deployed kit kit-1 as 'x' (asm-37466) at leo_return"
            m = re.search(r"\(([a-z]+-\d+)\)", rc.get("summary") or "")
            rc["created_id"] = m.group(1) if m else None
        out[str(i)] = {"created_id": rc.get("created_id"), "summary": rc.get("summary")}
        if rc.get("created_id"):
            out["created_id"] = rc["created_id"]
        out["summary"] = rc.get("summary")
    for var, src in (step.get("capture") or {}).items():
        for i in sorted(oks, reverse=True):
            rc = oks[i]
            if str(src).startswith("re:"):
                m = re.search(str(src)[3:], rc.get("summary") or "")
                v = (m.group(1) if m and m.groups() else m.group(0) if m else None)
            else:
                v = rc.get(src)
            if v is not None:
                out[var] = v
                break
    return out


def variables(conn, pb_id: str) -> dict:
    v = {}
    for r in history(conn, pb_id):
        if r["step"] in ("STEP_DONE", "STEP_SKIPPED"):
            v[r["payload"]["step_id"]] = r["payload"].get("captures") or {}
    return v


def _walk(o, fn, skip_code: bool = False):
    if isinstance(o, dict):
        return {k: (v if skip_code and k in CODE_KEYS else _walk(v, fn, skip_code)) for k, v in o.items()}
    if isinstance(o, list):
        return [_walk(x, fn, skip_code) for x in o]
    return fn(o) if isinstance(o, str) else o


def fill(action: dict, vars_: dict) -> tuple[dict, list]:
    """Replace {{step.path}}; a string that is exactly one placeholder takes the raw value.
    Returns (action, unresolved placeholder texts)."""
    missing: list = []

    def look(m):
        node = vars_.get(m.group(1))
        for p in m.group(2).strip(".").split("."):
            node = node.get(p) if isinstance(node, dict) else None
        return node

    def fn(s):
        whole = PH_RE.fullmatch(s.strip())
        if whole:
            v = look(whole)
            if v is None:
                missing.append(whole.group(0))
                return s
            return v
        def rep(m):
            v = look(m)
            if v is None:
                missing.append(m.group(0))
                return m.group(0)
            return str(v)
        return PH_RE.sub(rep, s)
    out = _walk(copy.deepcopy(action), fn, skip_code=True)

    def angle(o, key=None):
        if isinstance(o, dict):
            for k, v in o.items():
                angle(v, k)
        elif isinstance(o, list):
            for x in o:
                angle(x, key)
        elif isinstance(o, str) and key not in CODE_KEYS:
            missing.extend(ANGLE_RE.findall(o))
            if "{{" in o and not PH_RE.search(o):
                missing.append(o[:60])         # malformed placeholder, e.g. {{reg}}
    angle(out)
    return out, missing


def catalog_risk(node: str, path: Path | None = None) -> tuple[float | None, str | None]:
    """(collision_risk_pct, None) from the live catalog file, or (None, reason) - fail closed."""
    p = Path(path or LIVE_CATALOG)
    try:
        age = _now() - p.stat().st_mtime
        if age > CATALOG_MAX_AGE_S:
            return None, f"catalog file {int(age)} s old (> {CATALOG_MAX_AGE_S} s)"
        cat = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        return None, f"catalog unreadable: {e!r}"[:120]
    for n in cat.get("nodes") or []:
        if n.get("id") == node or n.get("node_id") == node:
            v = n.get("collision_risk_pct")
            return (float(v), None) if v is not None else (None, f"no collision_risk_pct for {node}")
    return None, f"node {node} not in catalog"


def approval_state(conn, req_id: str) -> tuple[str, int | None]:
    """('none'|'open'|'approve'|'reject', newest row id) for kind='approval' body.req_id."""
    rows = conn.execute("""SELECT id, status, answer FROM human_requests WHERE kind = 'approval'
                             AND body->>'req_id' = %s ORDER BY id""", (req_id,)).fetchall()
    if not rows:
        return "none", None
    ds = [(stand._decision(a), s, i) for i, s, a in rows]
    if any(d == "reject" for d, _, _ in ds):
        return "reject", rows[-1][0]
    if any(d == "approve" and s in ("answered", "closed") for d, s, _ in ds):
        return "approve", rows[-1][0]
    return "open", rows[-1][0]


def _quote(step: dict, i: int, a: dict, catalog: dict | None, conn=None) -> float | None:
    """Step quote_usd if given, never below budget.quote_action (send_batch refuses est_spend < quote)."""
    q = step.get("quote_usd")
    if isinstance(q, list):
        q = q[i]
    elif q is not None and a.get("kind") in FREE_KINDS:
        q = None                          # a scalar step quote covers its paid actions only
    qa = None
    if hasattr(budget, "quote_action"):
        try:
            qa = budget.quote_action(a, None, conn=conn)    # same call send_batch.check_quote makes
        except Exception:  # noqa: BLE001
            qa = None
    if q is not None:
        return max(float(q), float(qa)) if qa is not None else float(q)
    if qa is not None:
        return float(qa)
    k = a.get("kind")
    if k == "spot_trade":
        t = float(a.get("delta_tonnes") or 0)
        if t <= 0:
            return 0.0                    # a sell spends nothing
        return config.quote_spot(catalog, a.get("commodity"), t, a.get("node_id") or config.HOME)
    return 0.0 if k in FREE_KINDS else None


def gate_block(conn, pb_id: str, step: dict, tick: int | None, quote: float | None,
               catalog_path: Path | None = None, *, pb: dict | None = None, action: dict | None = None,
               resv_key: str | None = None, risk_history_path: Path | None = None,
               macro_path: Path | None = None) -> Proposal | None:
    """None = every gate passed for this action (or stand: action None). Fail closed."""
    g, sid = step.get("gates") or {}, step["id"]
    cfg = autogate.settings(pb)
    pol = autogate.fable_policy(conn, tick)       # Fable overlay: soft knobs + owner-14:26 budget/launches/optional
    why = autogate.optional_block(pol, pb_id, pb)
    if why:
        return Proposal("wait", why, sid)
    cfg["cap"] = autogate.fable_cap(pol, pb, cfg["cap"])
    nb = g.get("not_before_tick")
    if nb is not None and (tick is None or tick < int(nb)):
        return Proposal("wait", f"gate not_before_tick {nb} (now {tick})", sid)
    na = g.get("not_after_tick")
    if na is not None:
        if tick is None:
            return Proposal("wait", f"gate not_after_tick {na}: tick unknown", sid)
        if tick > int(na):
            return Proposal("transition", f"gate not_after_tick {na} passed (now {tick}): step can never run",
                            sid, "FAILED", evidence={"step_id": sid, "why": f"not_after_tick {na} passed"})
    if quote is None or quote > 0 or autogate.is_earth_launch(action):
        why = autogate.emergency_pause(conn, tick, pb, action)  # HARD rail (sentinel); no Fable policy lifts it
        if why:
            return Proposal("wait", why, sid)
    if action and action.get("kind") == "launch_transit":
        es = autogate.endgame_start(conn, tick)
        if es is None or tick is None:
            return Proposal("blocked", f"launch refused: endgame_start_tick {es} / tick {tick} unknown", sid)
        if tick >= es:
            return Proposal("blocked", f"launch refused: tick {tick} >= endgame_start_tick {es}", sid)
    mq = g.get("max_quote_usd")
    if mq is not None and (quote is None or quote > float(mq)):
        return Proposal("problem", f"gate max_quote_usd {mq}: quote {quote}", sid)
    if quote is None or quote > 0:
        why = (autogate.floor_block(conn, quote or 0.0, autogate.fable_floor(pol)) if quote is not None
               else "cash floor: no quote")
        if why:
            return Proposal("blocked", why, sid)
        if (pb or {}).get("exclusive"):
            peers = [o for o in autogate.playbook_ids(conn)
                     if o != pb_id and (spec(conn, o) or {}).get("exclusive")
                     and not (current(conn, o)["step"] in TERMINAL and not autogate.committed(conn, o))]
            why = autogate.route_block(conn, pb_id, peers)
            if why:
                return Proposal("blocked", why, sid)
    if pol and (quote is None or quote > 0 or autogate.is_earth_launch(action)):
        why = autogate.fable_block(pol, pb_id, pb)
        if why:
            return Proposal("wait", why, sid)
    if autogate.is_earth_launch(action):
        ex = (resv_key or "")[3:] if resv_key else None
        lim, lwhy = autogate.fable_launch_limit(conn, pol, tick)
        if lim is not None:                        # policy valid: global count across ALL playbooks, 1 or 2
            n = autogate.all_earth_launches(conn, exclude=ex)
            if n >= lim:
                return Proposal("blocked", f"max_launches {lim} (all playbooks; {lwhy}): {n} Earth launch(es) "
                                "already sent", sid)
        elif cfg["max_launches"] is not None:
            n = autogate.earth_launches(conn, pb_id, exclude=ex)
            if n >= cfg["max_launches"]:
                return Proposal("blocked", f"max_launches {cfg['max_launches']}: {n} Earth launch(es) already sent",
                                sid)
    req = f"pb:{pb_id}:{sid}"
    acts = step.get("actions") or []
    human_why = None
    if cfg["auto"] and any(a.get("kind") in autogate.SCRAP_KINDS for a in acts):
        human_why = "scrap_assembly always needs the owner"
    elif cfg["cap"] is not None and quote is not None and quote > 0:
        spent = autogate.spend_usd(conn, pb_id, exclude=resv_key)
        if spent + quote > cfg["cap"]:
            human_why = f"max_total_usd {cfg['cap']:.0f}: spent {spent:.0f} + quote {quote:.0f} would exceed it"
    if human_why is None and g.get("approve") and not cfg["auto"]:
        human_why = "needs owner approval"
    if human_why or g.get("approve"):
        st, hid = approval_state(conn, req)
        if st == "reject":
            return Proposal("transition", f"owner rejected step {sid} (human_requests {hid})", sid, "FAILED",
                            evidence={"step_id": sid, "why": "approval rejected", "human_request_id": hid})
        ok = st == "approve" if not cfg["auto"] else autogate.human_approved(conn, req)
        if human_why and not ok:
            return Proposal("approval", f"{human_why} ({'request ' + str(hid) if hid else 'no request yet'})",
                            sid, evidence={"req_id": req, "human_request_id": hid, "reason": human_why})
    if g.get("weather_clear"):
        wt, pulse = m1.latest_packet(conn, "telemetry_pulse")
        w = (pulse or {}).get("home_weather") or {}
        if w.get("clearance") != "clear":
            return Proposal("wait", f"gate weather_clear: {w.get('clearance')} at tick {wt} "
                            f"(eta {w.get('next_clear_eta_ticks')})", sid)
    mr = g.get("max_risk_pct_at")
    if mr:
        risk, why = catalog_risk(mr.get("node"), catalog_path)
        if risk is None:
            return Proposal("wait", f"gate max_risk_pct_at: {why}", sid)
        if risk > float(mr.get("pct")):
            return Proposal("wait", f"gate max_risk_pct_at {mr.get('node')}: {risk:.1f}% > {mr.get('pct')}%", sid)
    ms, mp = autogate.fable_gates(pol, g.get("max_risk_pct_sustained"), g.get("min_macro_price"))
    if ms is not None:
        why = autogate.sustained_risk((ms or {}).get("node"), (ms or {}).get("pct"), (ms or {}).get("samples"),
                                      risk_history_path)
        if why:
            return Proposal("wait", f"gate max_risk_pct_sustained: {why}", sid)
    if mp is not None:
        why = autogate.macro_price((mp or {}).get("sector"), (mp or {}).get("usd"), macro_path)
        if why:
            return Proposal("wait", f"gate min_macro_price: {why}", sid)
    return None


# ---------------------------------------------------------------- planner (pure read)

def plan_next(conn, pb_id: str, tick: int | None = None, *, catalog: dict | None = None,
              catalog_path: Path | None = None, risk_history_path: Path | None = None,
              macro_path: Path | None = None) -> Proposal:
    cur, pb = current(conn, pb_id), spec(conn, pb_id)
    if cur is None or pb is None:
        return Proposal("problem", "no such playbook")
    if cur["step"] in TERMINAL:
        return Proposal("done", f"terminal {cur['step']}")
    vars_ = variables(conn, pb_id)
    todo = [s for s in pb["steps"] if s["id"] not in vars_]
    if not todo:
        return Proposal("transition", f"all {len(pb['steps'])} steps done", None, "DONE")
    step, sid = todo[0], todo[0]["id"]
    gkw = {"pb": pb, "risk_history_path": risk_history_path, "macro_path": macro_path}
    if step.get("stand"):
        return _plan_stand(conn, pb_id, step, tick, vars_, catalog_path, gkw)
    exp = step.get("expect") or {}
    want_ok = exp.get("ok", True) is not False
    rx = exp.get("summary_regex")
    nret = int(step["on_fail"].split(":")[1]) if step["on_fail"].startswith("retry:") else 0
    bs = step_batches(conn, pb_id, sid)
    oks: dict = {}
    open_locks, waiting = [], None
    par = bool(step.get("parallel"))
    for i, a in enumerate(step["actions"]):
        mine = [b for b in bs if b["idx"] == i]
        last = mine[-1] if mine else None
        if last and last["state"] in OPEN:
            first = last["first_send_tick"]
            if tick is not None and first is not None and tick - first > step["timeout_ticks"]:
                return Proposal("problem", f"timeout: batch {last['idem_key']} {last['state']} "
                                f"{tick - first} ticks after its send (no resend)", sid)
            waiting = waiting or Proposal("wait", f"batch {last['idem_key']} is {last['state']}", sid)
            if par and a.get("kind") in MATCHABLE:
                open_locks.append(m2._sb().lock_key_of(last["action"]))
                continue
            return waiting
        if last and (last["state"] == "RECEIPT_OK") == want_ok and last["state"] in ("RECEIPT_OK", "RECEIPT_FAIL"):
            rc = _receipt(last)
            if rx and not re.search(rx, rc.get("summary") or ""):
                return Proposal("transition", f"receipt does not match expect.summary_regex {rx!r}: "
                                f"{(rc.get('summary') or '')[:120]}", sid, "FAILED",
                                evidence={"step_id": sid, "why": "summary_regex mismatch", "receipt": rc})
            oks[i] = rc
            continue
        nfail = len(mine)                          # every earlier non-open batch here did not satisfy expect
        if last:                                   # explicit failure (or ok when expect.ok is false)
            rc = _receipt(last)
            if nfail > nret:
                return Proposal("transition", f"action {i} {a.get('kind')} {last['state']}: "
                                f"{(rc.get('summary') or last['state'])[:120]}", sid, "FAILED",
                                evidence={"step_id": sid, "why": f"{last['state']} after {nfail} attempt(s)",
                                          "receipt": rc, "idem_key": last["idem_key"]})
        if waiting and not (par and a.get("kind") in MATCHABLE):
            return waiting
        partial = dict(vars_, **{sid: _capture(step, oks)})
        filled, missing = fill(a, partial)
        if missing:
            own = [x for x in missing if x.startswith("{{") and PH_RE.match(x).group(1) == sid]
            if waiting or own:
                return waiting or Proposal("wait", f"waiting own-step receipt for {own}", sid)
            return Proposal("problem", f"action {i} has unresolved placeholders {missing}", sid)
        if waiting and m2._sb().lock_key_of(filled) in open_locks:
            return waiting
        q = _quote(step, i, filled, catalog if catalog is not None else config.load_catalog(), conn)
        if q is None:
            return Proposal("blocked", f"no quote for action {i} {a.get('kind')} (budget.quote_action None): "
                            "not sent", sid)
        att = len(mine) + 1 if last else 1
        blk = gate_block(conn, pb_id, step, tick, q, catalog_path, action=filled,
                         resv_key="m2:" + m2.idem_key(pb_id, sid, str(i), att), **gkw)
        if blk:
            return blk
        return Proposal("action", f"step {sid} action {i} {a.get('kind')}", sid, action=filled, sub=str(i),
                        attempt=att, quote_usd=q)
    if waiting:
        return waiting
    return Proposal("transition", f"step {sid}: {len(oks)} receipt(s) ok", sid, "STEP_DONE",
                    evidence={"step_id": sid, "captures": _capture(step, oks)})


def _plan_stand(conn, pb_id: str, step: dict, tick: int | None, vars_: dict, catalog_path, gkw: dict) -> Proposal:
    """Stand step: state comes only from stand_requests (req_id pb:<pb>:<step>); a row => never resent."""
    sid, kind = step["id"], step["stand"]["kind"]
    req = f"pb:{pb_id}:{sid}"
    want = (step.get("expect") or {}).get("passed", True) is not False
    row = stand.get(conn, req)
    if row is not None:
        st = row["state"]
        if st == "SENT":
            t0 = row.get("sent_tick")
            if tick is not None and t0 is not None and tick - t0 > step["timeout_ticks"]:
                return Proposal("problem", f"timeout: stand {req} still SENT {tick - t0} ticks after its send "
                                "(UNKNOWN, never resent)", sid)
            return Proposal("wait", f"stand {req} is SENT", sid)
        fee = row.get("fee_charged_usd")
        info = {"req_id": req, "state": st, "outcome": row.get("outcome"), "error": row.get("error"),
                "fee_charged_usd": None if fee is None else float(fee)}
        if st in ("PASSED", "FAILED") and (st == "PASSED") == want:
            return Proposal("transition", f"stand {req} {st} ({row.get('outcome')})", sid, "STEP_DONE",
                            evidence={"step_id": sid, "captures": {**info, "passed": st == "PASSED"}})
        return Proposal("transition", f"stand {req} {st}: {row.get('outcome') or row.get('error')}", sid, "FAILED",
                        evidence={"step_id": sid, "why": f"stand {st}", "stand": info})
    body, missing = fill(step["stand"]["body"], vars_)
    if missing:
        return Proposal("problem", f"stand body has unresolved placeholders {missing}", sid)
    q = float(stand.FEES[kind])
    blk = gate_block(conn, pb_id, step, tick, q, catalog_path, action=None, resv_key=f"stand:{req}", **gkw)
    if blk:
        return blk
    return Proposal("stand", f"step {sid} {kind} stand {req}", sid, quote_usd=q,
                    evidence={"req_id": req, "stand": kind, "body": body})


# ---------------------------------------------------------------- advancer (lock holder only)

def _human(conn, kind: str, title: str, key: str, body: dict, tick: int | None) -> int | None:
    r = conn.execute("SELECT id FROM human_requests WHERE body->>'daemon_key' = %s", (key,)).fetchone()
    if r:
        return None
    rid = conn.execute("""INSERT INTO human_requests (kind, title, body, options, tick)
                          VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                       (kind, title[:200], Jsonb({"daemon_key": key, **body}),
                        Jsonb(["approve", "reject"]) if kind == "approval" else None, tick)).fetchone()[0]
    if not conn.autocommit:
        conn.commit()
    return rid


def _ledger(conn, pb_id: str, tick: int | None, key: str, quote: float | None, kind: str) -> None:
    """fsm LEDGER row after a costed send/stand: running quoted+actual spend of this playbook."""
    cur = current(conn, pb_id)
    append(conn, pb_id, "LEDGER", {"key": key, "kind": kind, "quote_usd": quote,
                                   "spend_usd": autogate.spend_usd(conn, pb_id),
                                   "earth_launches": autogate.earth_launches(conn, pb_id)},
           tick=tick, expect_version=cur["version"], evidence_id=key)


def advance(conn, pb_id: str, tick: int, client=None, writer: str = "daemon", *, catalog: dict | None = None,
            catalog_path: Path | None = None, risk_history_path: Path | None = None,
            macro_path: Path | None = None, stand_send=None, max_inner: int = 12) -> dict:
    """Bookkeeping transitions + sends for at most ONE playbook step per call. Nothing at all (not even a
    human_requests row) unless meta writer == `writer`; send_batch / stand.send re-check writer + advisory lock.
    stand_send: test hook, same signature as stand.send (default: the real stand.send)."""
    w = handover.writer(conn)
    if w != writer:
        return {"skipped": f"meta writer={w!r}, not {writer!r}", "sent": []}
    out: dict = {"sent": [], "proposal": None}
    sent_step = None
    for _ in range(max_inner):
        p = plan_next(conn, pb_id, tick, catalog=catalog, catalog_path=catalog_path,
                      risk_history_path=risk_history_path, macro_path=macro_path)
        out["proposal"] = p.brief()
        if p.kind == "transition":
            if sent_step is not None and p.next_step != "STEP_DONE":
                break
            cur = current(conn, pb_id)
            ev = dict(p.evidence, why=p.why, spend_usd=autogate.spend_usd(conn, pb_id))
            out["version"] = append(conn, pb_id, p.next_step, ev, tick=tick, expect_version=cur["version"],
                                    evidence_id=p.step)
            if p.next_step == "FAILED":
                _human(conn, "problem", f"playbook {pb_id} FAILED at {p.step}: {p.why}",
                       f"pb:{pb_id}:{p.step}:failed", {"playbook": pb_id, "step": p.step, "evidence": ev}, tick)
                break
            if p.next_step in TERMINAL or sent_step is not None:
                break
            continue
        if p.kind == "action":
            if sent_step is not None and p.step != sent_step:
                break
            r = m2.submit(conn, task_id=pb_id, step=p.step, action=p.action, quote_usd=p.quote_usd,
                          sub=p.sub, attempt=p.attempt, writer=writer, client=client, tick=tick)
            out["sent"].append({"key": r.get("idem_key"), "state": r.get("state"), "reason": r.get("reason")})
            if r.get("state") == "REFUSED":
                why = re.sub(r"\d+", "#", str(r.get("reason")))
                _human(conn, "problem", f"playbook {pb_id} step {p.step}: send refused ({r.get('reason')})",
                       f"pb:{pb_id}:{p.step}:{p.sub}:refused:{why}", {"playbook": pb_id, "proposal": p.brief(),
                                                                      "m2": r}, tick)
                out["proposal"] = dict(p.brief(), kind="blocked", why=f"refused: {r.get('reason')}")
                break
            if r.get("state") == "LOCKED" or r.get("existing"):
                break
            if r.get("reservation_id") is not None or p.action.get("kind") == "launch_transit":
                _ledger(conn, pb_id, tick, r.get("idem_key"), p.quote_usd, p.action.get("kind"))
            sent_step = p.step
            continue
        if p.kind == "stand":
            if sent_step is not None:
                break
            req, body = p.evidence["req_id"], p.evidence["body"]
            if approval_state(conn, req)[0] != "approve" and autogate.settings(spec(conn, pb_id))["auto"]:
                stand.record_approval(conn, req, tick=tick, by=f"autogate:{pb_id}",
                                      title=f"autogate: playbook {pb_id} {p.evidence['stand']} stand {p.step}",
                                      body_sha256=stand._sha(body))
            m2._idle(conn)
            r = (stand_send or stand.send)(conn, req, body, writer=writer, stand=p.evidence["stand"], tick=tick)
            out["sent"].append({"key": req, "state": r.get("state"), "reason": r.get("refused")})
            m2._idle(conn)
            if stand.get(conn, req) is None:          # refused before any POST: nothing sent
                why = re.sub(r"\d+", "#", str(r.get("refused")))
                _human(conn, "problem", f"playbook {pb_id} step {p.step}: stand refused ({r.get('refused')})",
                       f"pb:{pb_id}:{p.step}:stand:refused:{why}", {"playbook": pb_id, "proposal": p.brief(),
                                                                   "stand": r}, tick)
                out["proposal"] = dict(p.brief(), kind="blocked", why=f"stand refused: {r.get('refused')}")
                break
            _ledger(conn, pb_id, tick, f"stand:{req}", p.quote_usd, f"{p.evidence['stand']}_stand")
            sent_step = p.step
            continue
        if p.kind == "approval":
            pb = spec(conn, pb_id)
            st = next(s for s in pb["steps"] if s["id"] == p.step)
            vars_ = variables(conn, pb_id)
            acts = [fill(a, vars_)[0] for a in st["actions"]]
            what = ", ".join(a.get("kind") for a in acts) or f"{(st.get('stand') or {}).get('kind')} stand"
            hid = _human(conn, "approval", f"playbook {pb_id}: approve step {p.step} ({what})"
                         + (f": {p.evidence['reason']}" if p.evidence.get("reason") else ""), p.evidence["req_id"],
                         {"req_id": p.evidence["req_id"], "playbook": pb_id, "step": p.step,
                          "actions": [Proposal("x", "", action=a).brief().get("action") for a in acts],
                          "stand": st.get("stand"), "reason": p.evidence.get("reason"),
                          "quote_usd": st.get("quote_usd"), "gates": st.get("gates"), "note": st.get("note")}, tick)
            if hid:
                out["approval_request_id"] = hid
        elif p.kind in ("problem", "blocked"):
            why = re.sub(r"\d+", "#", p.why)[:80]
            _human(conn, "problem", f"playbook {pb_id} {p.step}: {p.why}", f"pb:{pb_id}:{p.step}:problem:{why}",
                   {"playbook": pb_id, "proposal": p.brief()}, tick)
        break
    return out


# ---------------------------------------------------------------- CLI

def status(conn, tick: int | None = None) -> list[dict]:
    out = []
    for pid in playbook_ids(conn, open_only=False):
        pb, cur = spec(conn, pid), current(conn, pid)
        done = list(variables(conn, pid))
        out.append({"id": pid, "fsm": cur["step"], "steps_done": f"{len(done)}/{len(pb['steps'])}",
                    "done": done, "auto": autogate.settings(pb), "spend_usd": autogate.spend_usd(conn, pid),
                    "next": plan_next(conn, pid, tick).brief(),
                    "emergency_pause": autogate.emergency_pause(conn, tick, pb)})
    return out


def approve(conn, hid: int, by: str = "owner-cli") -> dict:
    r = conn.execute("""UPDATE human_requests SET status = 'answered', answer = %s, answered_at = now()
                         WHERE id = %s AND kind = 'approval' AND status = 'open' AND body->>'req_id' LIKE 'pb:%%'
                         RETURNING body->>'req_id'""", (Jsonb({"decision": "approve", "by": by}), hid)).fetchone()
    if not conn.autocommit:
        conn.commit()
    return {"ok": bool(r), "req_id": r[0] if r else None}


def cancel(conn, pb_id: str, tick: int | None = None, why: str = "cancelled by CLI") -> dict:
    cur = current(conn, pb_id)
    if cur is None or spec(conn, pb_id) is None:
        return {"ok": False, "why": "no such playbook"}
    if cur["step"] in TERMINAL:
        return {"ok": False, "why": f"already {cur['step']}"}
    v = append(conn, pb_id, "CANCELLED", {"why": why}, tick=tick, expect_version=cur["version"])
    return {"ok": True, "version": v, "note": "open batches (if any) still complete; M2 owns them"}


def main(argv=None) -> int:
    from daemon import env
    ap = argparse.ArgumentParser(prog="playbook")
    sp = ap.add_subparsers(dest="cmd", required=True)
    lo = sp.add_parser("load")
    lo.add_argument("file")
    lo.add_argument("--id")
    lo.add_argument("--skip", default="", help="comma-separated step ids to leave out")
    sp.add_parser("status")
    apv = sp.add_parser("approve")
    apv.add_argument("human_request_id", type=int)
    ca = sp.add_parser("cancel")
    ca.add_argument("pb_id")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        c = env.connect(read_only=True)
        tick, _ = m1.latest_packet(c, "telemetry_pulse")
        print(json.dumps(status(c, tick), default=str, ensure_ascii=False, indent=1))
        return 0
    c = env.connect()
    tick, _ = m1.latest_packet(c, "telemetry_pulse")
    if a.cmd == "load":
        p = Path(a.file)
        data = json.loads(p.read_text())
        pid = create(c, data, tick=tick, pb_id=a.id or data.get("id") or re.sub(r"[^A-Za-z0-9_\-]", "_", p.stem),
                     skip={x for x in a.skip.split(",") if x}, source=str(p))
        print(json.dumps({"loaded": pid, "steps": [s["id"] for s in spec(c, pid)["steps"]]}))
    elif a.cmd == "approve":
        print(json.dumps(approve(c, a.human_request_id)))
    elif a.cmd == "cancel":
        print(json.dumps(cancel(c, a.pb_id, tick)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
