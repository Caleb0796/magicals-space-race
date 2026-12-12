"""M11 stand ledger + the single stand sender (plan §7 「台架请求」, M11, A7, D47).

stand.send(conn, req_id, body) is THE sender for both stands, used by main (manual, before J4) and
the daemon (after J4). For one req_id the HTTP POST happens at most once, ever:
  1. local checks: body shape, writer mode + advisory lock (meta), captain approval (human_requests)
  2. ONE short transaction under the budget-row lock: stand quota (2 in flight, 16 runs / 10 ticks),
     budget.reserve (floor, hourly cap, 30k stand fund), insert stand_requests row state SENT,
     append fsm (kind='stand', step='SENT'); commit
  3. one POST, no retry (fresh httpx client, retries off, long read timeout)
  4. one transaction: record result, charge or release the reservation, append fsm final step
A stand_requests row that exists for the req_id => never POST again (a row stuck in SENT = UNKNOWN).

Approval contract (main writes it; helper record_approval below):
  human_requests row with kind='approval', body->>'req_id' = <req_id>, status='answered',
  answer = {"decision": "approve"} (also accepted: answer "approve"/"approved"/"批准").
  Any row for that req_id whose decision is reject/deny/拒绝 => refused. Optional body.body_sha256
  in the approval must match the body being sent.
"""
from __future__ import annotations

import hashlib
import json
import time

import httpx
from psycopg.types.json import Jsonb

try:
    from . import budget, env
except ImportError:  # imported as a top-level module from daemon/
    import budget  # type: ignore
    import env  # type: ignore

FEES = {"flight": 2000.0, "autonomy": 750.0}
BUDGET_KIND = {"flight": "flight_stand", "autonomy": "site_stand"}
PATHS = {"flight": "/v1/company/test-stand/flight", "autonomy": "/v1/company/test-stand/autonomy"}
FLIGHT_KEYS = {
    "blueprint_id", "phase", "body_node_id", "body_id", "node_id", "target_node", "spaceport_id",
    "wind_shear_ms", "launch_azimuth_deg", "payload_mass_t", "script", "program_source", "program_id",
    "booster_script", "booster_source", "booster_program_id", "entry_speed_ms", "entry_fpa_deg",
    "fuel_fraction", "dispersion_seed", "seed",
}
AUTONOMY_KEYS = {"code", "script", "source", "program_source", "program_id", "scenario", "ticks", "seed"}
PHASES = {"ascent", "booster_landing", "powered_descent", "atmospheric_reentry", "orbital_docking"}
# Live server (11:50): ascent stand returns outcome "success"; docs said "orbit_achieved". Autonomy stand
# returns no outcome: pass = survived is true and ok is true (see ops/stands_site_compute_v1_kessler.json).
SUCCESS = {("flight", "ascent"): {"success", "orbit_achieved"}, ("autonomy", None): {"survived", "success"}}
APPROVE = {"approve", "approved", "批准", "同意"}
REJECT = {"reject", "rejected", "deny", "denied", "拒绝", "不批准"}
NO_QUOTA_STATES = ("REJECTED", "NO_CASH", "WAIT", "REFUNDED")
MAX_CONCURRENT, QUOTA_RUNS, QUOTA_TICKS = 2, 16, 10
READ_TIMEOUT_S = 300.0


def _sha(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ---------------------------------------------------------------- local checks

def classify(body: dict, stand: str | None = None) -> tuple[str | None, str | None]:
    """Return (stand, None) or (None, refusal)."""
    if not isinstance(body, dict) or not body:
        return None, "body_not_dict"
    if stand is None:
        is_f = "phase" in body or "blueprint_id" in body
        is_a = "code" in body or "scenario" in body
        if is_f == is_a:
            return None, "ambiguous_stand_type"
        stand = "flight" if is_f else "autonomy"
    if stand not in FEES:
        return None, f"bad_stand:{stand}"
    allowed = FLIGHT_KEYS if stand == "flight" else AUTONOMY_KEYS
    extra = sorted(set(body) - allowed)
    if extra:
        return None, f"unknown_fields:{extra}"
    if stand == "flight":
        if not body.get("blueprint_id") or body.get("phase") not in PHASES:
            return None, "flight_needs_blueprint_id_and_phase"
        if not any(body.get(k) for k in ("script", "program_source", "program_id",
                                           "booster_script", "booster_source", "booster_program_id")):
            return None, "flight_needs_program"
        if body["phase"] == "ascent" and body.get("launch_azimuth_deg") is None:
            return None, "ascent_needs_explicit_launch_azimuth_deg"   # omitted => 90 deg clamp
    else:
        if not any(body.get(k) for k in ("code", "script", "source", "program_source", "program_id")):
            return None, "autonomy_needs_code_or_program_id"
    return stand, None


def _meta(cur, key):
    cur.execute("SELECT value FROM meta WHERE key = %s", (key,))
    r = cur.fetchone()
    return None if r is None else r[0]


def _lock_id(v):
    if isinstance(v, dict):
        v = v.get("lock_id", v.get("id", v.get("key")))
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def check_writer(conn, writer: str) -> str | None:
    """None if OK, else refusal. meta['writer'] must equal `writer` ({"writer": "manual"} as used by
    ground/send_batch.py; a bare string or {"mode": ...} also accepted); meta['writer_lock'] must be
    held by THIS connection as a session advisory lock (bigint form)."""
    with conn.cursor() as cur:
        w = _meta(cur, "writer")
        if w is None:
            return "writer_meta_missing"
        mode = w.get("writer", w.get("mode")) if isinstance(w, dict) else w
        if mode != writer:
            return f"writer_mode_mismatch: meta={mode!r} caller={writer!r}"
        lk = _meta(cur, "writer_lock")
        if lk is None:
            return "writer_lock_meta_missing"
        if lk is not None:
            n = _lock_id(lk)
            if n is None:
                return "writer_lock_unparseable"
            cur.execute(
                """SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()
                     AND granted AND objsubid = 1 AND classid::bigint = %s AND objid::bigint = %s""",
                ((n >> 32) & 0xFFFFFFFF, n & 0xFFFFFFFF),
            )
            if cur.fetchone() is None:
                return f"writer_lock_not_held:{n}"
    return None


def _decision(answer) -> str | None:
    if isinstance(answer, dict):
        answer = answer.get("decision", answer.get("answer", answer.get("choice")))
    if isinstance(answer, str):
        a = answer.strip().lower()
        if a in APPROVE:
            return "approve"
        if a in REJECT:
            return "reject"
    return None


def check_approval(conn, req_id: str, body_sha: str | None = None) -> str | None:
    """None if the captain approved this req_id, else refusal reason."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT id, status, answer, body FROM human_requests
                WHERE kind = 'approval' AND body->>'req_id' = %s ORDER BY id""",
            (req_id,),
        )
        rows = cur.fetchall()
    if not rows:
        return "no_approval_row"
    decisions = [(_decision(a), b or {}, s) for _, s, a, b in rows]
    if any(d == "reject" for d, _, _ in decisions):
        return "approval_rejected"
    ok = [b for d, b, s in decisions if d == "approve" and s in ("answered", "closed")]
    if not ok:
        return "approval_not_answered"
    if body_sha and all(b.get("body_sha256") not in (None, body_sha) for b in ok):
        return "approval_body_sha_mismatch"
    return None


def record_approval(conn, req_id: str, *, tick: int | None = None, by: str = "captain",
                    title: str | None = None, body_sha256: str | None = None) -> int:
    """Helper for main: write the captain's approval row for one stand req_id. Returns row id."""
    b = {"req_id": req_id, "by": by}
    if body_sha256:
        b["body_sha256"] = body_sha256
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO human_requests (kind, title, body, status, answer, tick, answered_at)
               VALUES ('approval', %s, %s, 'answered', %s, %s, now()) RETURNING id""",
            (title or f"stand {req_id}", Jsonb(b), Jsonb({"decision": "approve", "by": by}), tick),
        )
        rid = cur.fetchone()[0]
    if not conn.autocommit:
        conn.commit()
    return rid


# ---------------------------------------------------------------- fsm + ledger

def _fsm_append(cur, req_id: str, step: str, tick, payload: dict, evidence_id: str | None = None):
    cur.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM fsm WHERE task_id = %s", (req_id,))
    v = cur.fetchone()[0]
    cur.execute(
        """INSERT INTO fsm (task_id, version, kind, step, evidence_id, tick, payload)
           VALUES (%s, %s, 'stand', %s, %s, %s, %s)""",
        (req_id, v, step, evidence_id, tick, Jsonb(payload)),
    )


def get(conn, req_id: str) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT req_id, stand, state, http_status, outcome, fee_charged_usd, reservation_id,
                      retry_after_ticks, error, sent_tick, response
                 FROM stand_requests WHERE req_id = %s""",
            (req_id,),
        )
        r = cur.fetchone()
        cols = [d.name for d in cur.description] if cur.description else []
    return None if r is None else dict(zip(cols, r))


def _interpret(stand: str, body: dict, status: int | None, data, exc: Exception | None) -> dict:
    """Map one HTTP outcome to M11 state + money action ('charge' | 'release' | 'keep')."""
    if exc is not None:
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol,
                            httpx.LocalProtocolError)):
            return {"state": "REFUNDED", "money": "release", "error": f"not_sent:{type(exc).__name__}"}
        return {"state": "UNKNOWN", "money": "keep", "error": f"transport:{type(exc).__name__}"}
    err = data.get("error") if isinstance(data, dict) else None
    if status == 200:
        outcome = data.get("outcome") if isinstance(data, dict) else None
        if stand == "autonomy" and isinstance(data, dict) and isinstance(data.get("survived"), bool):
            passed = data["survived"] is True and data.get("ok") is True
            return {"state": "PASSED" if passed else "FAILED", "money": "charge",
                    "outcome": "survived" if data["survived"] else "not_survived"}
        key = (stand, body.get("phase") if stand == "flight" else None)
        good = SUCCESS.get(key)
        if not outcome:
            state = "UNKNOWN"
        elif good is None:
            state = "UNKNOWN"          # e.g. booster_landing: success word unverified, human reads it
        else:
            state = "PASSED" if outcome in good else "FAILED"
        return {"state": state, "money": "charge", "outcome": outcome}
    if status == 400:
        return {"state": "REJECTED", "money": "release", "error": str(err or "bad_request")}
    if status == 402:
        return {"state": "NO_CASH", "money": "release", "error": str(err or "payment_required")}
    if status == 429:
        rat = None
        if isinstance(data, dict):
            rat = data.get("retry_after_ticks")
        return {"state": "WAIT", "money": "release", "error": str(err or "rate_limited"),
                "retry_after_ticks": rat}
    if status == 503 and isinstance(data, dict) and err:
        return {"state": "REFUNDED", "money": "release", "error": f"503:{err}"}
    if status is not None and 401 <= status < 500:
        return {"state": "REJECTED", "money": "release", "error": f"{status}:{err}"}
    return {"state": "UNKNOWN", "money": "keep", "error": f"http_{status}:{err}"}


def send(conn, req_id: str, body: dict, *, writer: str = "manual", stand: str | None = None,
         tick: int | None = None, base_url: str | None = None, token: str | None = None,
         http_transport: httpx.BaseTransport | None = None, read_timeout: float = READ_TIMEOUT_S) -> dict:
    """Send one approved stand request exactly once. Returns a dict with state / refused / fee.
    `conn` must be idle (autocommit recommended) and, when meta['writer_lock'] exists, hold that lock."""
    out = {"req_id": req_id, "state": None, "refused": None, "http_status": None,
           "outcome": None, "fee_charged_usd": None, "reservation_id": None}
    budget._ensure_idle(conn)
    prior = get(conn, req_id)
    if not conn.autocommit:
        conn.commit()
    if prior is not None:
        out.update(state=prior["state"], refused="already_sent_never_resend",
                   reservation_id=prior["reservation_id"], http_status=prior["http_status"],
                   outcome=prior["outcome"])
        return out
    stand, why = classify(body, stand)
    if why:
        out["refused"] = why
        return out
    sha = _sha(body)
    for check in (lambda: check_writer(conn, writer), lambda: check_approval(conn, req_id, sha)):
        why = check()
        if why:
            break
    if not conn.autocommit:
        conn.commit()  # end the read-only implicit transaction (connection was idle on entry)
    if why:
        out["refused"] = why
        return out
    base_url = base_url or env.get("SPACERACE_API_URL")
    token = token or env.get("SPACERACE_API_TOKEN")
    if not base_url or not token:
        out["refused"] = "no_credentials"
        return out

    fee = FEES[stand]
    budget._ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            row = budget._lock_row(cur)
            t = tick if tick is not None else (row or {}).get("tick")
            cur.execute("SELECT 1 FROM stand_requests WHERE req_id = %s", (req_id,))
            if cur.fetchone():
                out["refused"] = "already_sent_never_resend"
                return out
            cur.execute(
                """SELECT COUNT(*) FILTER (WHERE state = 'SENT' AND created_at > now() - interval '15 minutes'),
                          COUNT(*) FILTER (WHERE sent_tick > %s AND state <> ALL(%s))
                     FROM stand_requests""",
                ((t or 0) - QUOTA_TICKS, list(NO_QUOTA_STATES)),
            )
            inflight, recent = cur.fetchone()
            if inflight >= MAX_CONCURRENT:
                out["refused"] = f"quota_busy: {inflight} in flight"
                return out
            if t is not None and recent >= QUOTA_RUNS:
                out["refused"] = f"quota_runs: {recent} in last {QUOTA_TICKS} ticks"
                return out
            rid, why = budget._reserve_locked(cur, row, f"stand:{req_id}", fee, BUDGET_KIND[stand], t,
                                              ref=req_id, note=f"{stand} stand")
            if why:
                out["refused"] = why
                return out
            cur.execute(
                """INSERT INTO stand_requests (req_id, stand, body, body_sha256, reservation_id, state,
                                               writer, sent_tick)
                   VALUES (%s, %s, %s, %s, %s, 'SENT', %s, %s)""",
                (req_id, stand, Jsonb(body), sha, rid, writer, t),
            )
            _fsm_append(cur, req_id, "SENT", t, {"stand": stand, "reservation_id": rid,
                                                  "quote_usd": fee, "body_sha256": sha})
    out["reservation_id"] = rid
    # reservation + SENT row are committed; the budget row lock is released before the network call.

    status, data, text, exc = None, None, None, None
    try:
        with httpx.Client(base_url=base_url.rstrip("/"), transport=http_transport,
                          timeout=httpx.Timeout(read_timeout, connect=10.0),
                          headers={"Authorization": f"Bearer {token}",
                                   "Accept-Encoding": "gzip"}) as client:
            resp = client.post(PATHS[stand], json=body)
        status = resp.status_code
        try:
            data = resp.json()
        except ValueError:
            text = resp.text[:20000]
    except Exception as e:  # noqa: BLE001 - every transport failure is classified below
        exc = e

    res = _interpret(stand, body, status, data, exc)
    fee_charged = None
    if res["money"] == "charge":
        fee_charged = budget._num(data.get("fee_charged_usd")) if isinstance(data, dict) else None
    resp_tick = data.get("tick") if isinstance(data, dict) and isinstance(data.get("tick"), int) else None
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                row = budget._lock_row(cur) or {}
                now_tick = max([x for x in (t, row.get("tick"), resp_tick) if x is not None], default=None)
                if res["money"] == "charge":
                    budget.record_charge(conn, rid, now_tick if now_tick is not None else 0,
                                         fee_charged, _cur=cur)
                elif res["money"] == "release":
                    budget.release(conn, rid, f"stand {res['state']}: {res.get('error')}", _cur=cur)
                cur.execute(
                    """UPDATE stand_requests SET state = %s, http_status = %s, outcome = %s,
                              fee_charged_usd = %s, response = %s, response_text = %s, error = %s,
                              retry_after_ticks = %s, finished_at = now()
                        WHERE req_id = %s""",
                    (res["state"], status, res.get("outcome"),
                     fee_charged if res["money"] == "charge" else (0 if res["money"] == "release" else None),
                     Jsonb(data) if data is not None else None, text, res.get("error"),
                     res.get("retry_after_ticks"), req_id),
                )
                _fsm_append(cur, req_id, res["state"], now_tick,
                            {"stand": stand, "http_status": status, "outcome": res.get("outcome"),
                             "fee_charged_usd": fee_charged, "reservation_id": rid,
                             "money": res["money"], "error": res.get("error")},
                            evidence_id=f"stand:{req_id}:http{status}")
    except Exception as e:  # DB failed after HTTP: row stays SENT (= UNKNOWN); keep the raw result
        _dump_fallback(req_id, status, data, text, res, repr(e))
        out["db_error"] = repr(e)
    out.update(state=res["state"], http_status=status, outcome=res.get("outcome"),
               fee_charged_usd=fee_charged, error=res.get("error"),
               retry_after_ticks=res.get("retry_after_ticks"), response=data)
    return out


def reclassify(conn, req_id: str, reason: str) -> dict | None:
    """Re-run the current classifier on the stored response. If the state differs, append an fsm row
    (history is never rewritten) and set the ledger's current state. Money is unchanged (same HTTP)."""
    budget._ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("""SELECT stand, body, http_status, response, state, sent_tick FROM stand_requests
                            WHERE req_id = %s FOR UPDATE""", (req_id,))
            r = cur.fetchone()
            if r is None or r[2] is None:
                return None
            stand_, body, status, data, old, t = r
            res = _interpret(stand_, body, status, data, None)
            if res["state"] == old:
                return {"req_id": req_id, "state": old, "changed": False}
            cur.execute("""UPDATE stand_requests SET state = %s, outcome = %s,
                                  error = COALESCE(error || ' | ', '') || %s WHERE req_id = %s""",
                        (res["state"], res.get("outcome"), f"reclassified {old}->{res['state']}: {reason}", req_id))
            _fsm_append(cur, req_id, res["state"], t,
                        {"reclassified_from": old, "reason": reason, "outcome": res.get("outcome"),
                         "http_status": status}, evidence_id=f"stand:{req_id}:reclassify")
    return {"req_id": req_id, "state": res["state"], "changed": True, "was": old}


def _dump_fallback(req_id, status, data, text, res, err) -> None:
    from pathlib import Path

    p = Path(__file__).resolve().parent / "data"
    p.mkdir(exist_ok=True)
    with open(p / "stand_fallback.jsonl", "a") as f:
        f.write(json.dumps({"req_id": req_id, "at": time.time(), "http_status": status, "data": data,
                            "text": text, "result": res, "db_error": err}, default=str) + "\n")
