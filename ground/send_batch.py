"""Sender (M2) + metered snapshot reader. Single place that writes to the game server.

send_batch(conn, key, actions, j1_replay=False, ...) -> dict   persist row (committed) BEFORE the first HTTP send
tick(conn, tick, client=None)                                   per-tick: claim receipts, resend same key, reconcile
read_snapshot(conn, compact, client=None, emergency=False)      only entrance for metered snapshot GETs

`conn` is the caller's connection that already holds the advisory writer lock. We do not open
connections or take locks; we verify the lock is held and meta.writer matches `writer`.
Never auto-retried: register, test stands, snapshot GETs. Action POSTs are retried only by tick().
"""
from __future__ import annotations

import json
import re

try:
    from . import common
    from .spacerace_client import SrHttpError, SrNetworkError
except ImportError:
    import common
    from spacerace_client import SrHttpError, SrNetworkError

OPEN = ("KEYED", "SENT", "QUEUED", "DEFERRED", "UNKNOWN", "RECONCILING", "INCIDENT")
DEFAULT_ALLOWED = {  # day-of allow-list; override with meta key 'allowed_kinds' {"kinds":[...]}
    "set_peering_policy", "spot_trade", "refuel_assembly", "upload_flight_software",
    "bind_flight_software", "launch_transit",
}
SPOT_OK = {"lox", "lch4", "lh2", "structural_parts"}
MAX_RESEND_TICKS = 6
COLS = ("id idem_key task_id step state attempts j1_replay_count stream_epoch first_send_tick last_send_tick "
        "expect_exec_tick queue_execute_tick command_id last_http receipt_seq receipt_tick note lock_key actions "
        "claimed_seqs receipts").split()


# ------------------------------------------------------------------ helpers

def _client(client):
    return client or common.make_client(source="daemon")


def _meta(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=%s", (key,)).fetchone()
    return r[0] if r else default


def _set_meta(conn, key, value):
    conn.execute("""INSERT INTO meta(key,value) VALUES (%s,%s::jsonb)
                    ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
                 (key, json.dumps(value)))


def stream_position(conn):
    """(epoch, local_recovery, current_tick) from the newest stored packet; (0,0,0) if none."""
    r = conn.execute("""SELECT stream_epoch, local_recovery, max(tick) FROM stream_packets
                        WHERE (stream_epoch, local_recovery) = (SELECT stream_epoch, local_recovery FROM stream_cursor
                          ORDER BY stream_epoch DESC, local_recovery DESC LIMIT 1)
                        GROUP BY 1,2""").fetchone()
    return (r[0], r[1], r[2] or 0) if r else (0, 0, 0)


def _holds_lock(conn) -> bool:
    lid = (_meta(conn, "writer_lock") or {}).get("lock_id")
    if lid is None:
        return False
    # bigint advisory lock: classid = high 32 bits, objid = low 32 bits
    r = conn.execute("""SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid() AND granted
                        AND classid=%s::oid AND objid=%s::oid AND objsubid=1""",
                     (lid >> 32, lid & 0xFFFFFFFF)).fetchone()
    return r is not None


def lock_key_of(a: dict) -> str:
    k = a.get("kind")
    if a.get("assembly_id"):
        return f"asm:{a['assembly_id']}"
    if k == "spot_trade":
        return f"com:{a.get('node_id')}:{a.get('commodity')}"
    if k == "set_peering_policy":
        return "policy:peering"
    return f"{k}:{a.get('name') or a.get('kit_id') or a.get('blueprint_id') or a.get('node_id') or ''}"


def _check_allowed(conn, a, j1_replay):
    k = a.get("kind")
    if j1_replay:
        if k != "set_peering_policy":
            return "j1_replay_only_set_peering_policy"
    allowed = set((_meta(conn, "allowed_kinds") or {}).get("kinds") or DEFAULT_ALLOWED)
    if k not in allowed:
        return f"kind_not_allowed:{k}"
    if k == "set_peering_policy" and (a.get("max_auto_relay_fee") != 0 or a.get("max_auto_pad_fee") != 0):
        return "set_peering_policy_fees_must_be_0"
    if k == "spot_trade":
        if a.get("commodity") not in SPOT_OK:
            return "spot_trade_commodity_not_allowed"
        if float(a.get("delta_tonnes") or 0) <= 0:
            return "spot_trade_buy_only"
        if abs(float(a["delta_tonnes"])) > 500:
            return "spot_trade_over_500t"
    return None


def _row(conn, key):
    r = conn.execute(f"SELECT {','.join(COLS)} FROM action_batches WHERE idem_key=%s", (key,)).fetchone()
    return dict(zip(COLS, r)) if r else None


def _log_http(conn, bid, entry):
    conn.execute("""UPDATE action_batches SET last_http=%s::jsonb,
                      http_log = http_log || %s::jsonb, updated_at=now() WHERE id=%s""",
                 (json.dumps(entry), json.dumps([entry]), bid))


def _post(client, key, actions):
    """One HTTP attempt. Returns dict(kind, ...). Never raises, never sleeps."""
    try:
        r = client.submit_actions(actions, idempotency_key=key)
        return {"kind": "http", "status": 200, "body": r}
    except SrHttpError as e:
        return {"kind": "http", "status": e.status, "body": (e.detail or "")[:500], "retry_after": e.retry_after}
    except SrNetworkError as e:
        return {"kind": "net", "error": str(e)[:300]}
    except Exception as e:  # unknown outcome: treat as transport-unknown
        return {"kind": "net", "error": f"{type(e).__name__}:{str(e)[:200]}"}


def _classify(res, resend: bool):
    """-> (new_state, note)."""
    if res["kind"] == "net":
        return "UNKNOWN", "transport_unknown"
    st = res["status"]
    if st == 200:
        b = res["body"] if isinstance(res["body"], dict) else {}
        if b.get("deduplicated"):
            return ("QUEUED", "deduplicated_on_resend") if resend else ("INCIDENT", "deduplicated_on_first_send")
        if int(b.get("queued") or 0) >= 1:
            return "QUEUED", None
        return "INCIDENT", "200_but_not_queued"
    if st in (429, 502, 503, 504):
        return "UNKNOWN", f"http_{st}"
    if st == 500:
        return "UNKNOWN", "http_500_incident"
    if 400 <= st < 500:
        return "REJECTED", f"http_{st}"
    return "UNKNOWN", f"http_{st}"


def _apply(conn, bid, tick, res, resend):
    state, note = _classify(res, resend)
    entry = dict(res, tick=tick, resend=resend)
    _log_http(conn, bid, entry)
    conn.execute("""UPDATE action_batches SET state=%s, attempts=attempts+1, last_send_tick=%s,
                    note=COALESCE(%s, note), updated_at=now() WHERE id=%s""", (state, tick, note, bid))
    if state == "INCIDENT" or note == "http_500_incident":
        conn.execute("""INSERT INTO human_requests(kind,title,body,tick) VALUES ('incident',%s,%s::jsonb,%s)""",
                     (f"batch {bid}: {note}", json.dumps({"batch_id": bid, "http": entry}), tick))
    return state


# ------------------------------------------------------------------ send_batch

def send_batch(conn, key, actions, j1_replay=False, *, writer="manual", client=None, tick=None,
               task_id=None, step=None, rule_id=None, planned_tick=None, est_spend_usd=0):
    """Create the batch row (committed before HTTP) and send once. Same key again = no new send
    (tick() owns same-key resends); except j1_replay=True which sends the stored set_peering_policy
    row one more time (>= 6 ticks after the first send) and records meta.j1_dedup_ticks."""
    if not key or not actions:
        raise ValueError("key and actions required")
    if len(actions) != 1:
        raise ValueError("one action per batch (plan M2)")
    a = actions[0]
    refuse = lambda why: {"state": "REFUSED", "idem_key": key, "reason": why}

    w = (_meta(conn, "writer") or {}).get("writer")
    if w != writer:
        return refuse(f"writer_mismatch meta={w} caller={writer}")
    if not _holds_lock(conn):
        return refuse("advisory_lock_not_held")
    why = _check_allowed(conn, a, j1_replay)
    if why:
        return refuse(why)

    epoch, lr, cur_tick = stream_position(conn)
    now = cur_tick if tick is None else tick
    existing = _row(conn, key)
    if existing:
        if existing["actions"] != actions:
            return refuse("key_reused_with_different_actions")
        if not j1_replay:
            return {"state": existing["state"], "idem_key": key, "batch_id": existing["id"], "existing": True}
        if existing["actions"][0].get("kind") != "set_peering_policy":
            return refuse("j1_replay_only_set_peering_policy")
        if existing["j1_replay_count"] >= 1:
            return refuse("j1_already_replayed")
        if existing["first_send_tick"] is None or existing["state"] not in ("QUEUED", "DEFERRED", "SENT", "UNKNOWN"):
            return refuse(f"j1_first_send_not_done state={existing['state']}")
        if now - existing["first_send_tick"] < 6:
            return {"state": existing["state"], "idem_key": key, "batch_id": existing["id"], "j1": "wait_6_ticks",
                    "ticks_since_first": now - existing["first_send_tick"]}
        conn.execute("UPDATE action_batches SET j1_replay_count=1, updated_at=now() WHERE id=%s", (existing["id"],))
        conn.commit()
        res = _post(_client(client), key, actions)
        _log_http(conn, existing["id"], dict(res, tick=now, j1_replay=True))
        dedup = res["kind"] == "http" and res["status"] == 200 and bool((res["body"] or {}).get("deduplicated"))
        if res["kind"] == "http" and res["status"] == 200:
            _set_meta(conn, "j1_dedup_ticks", {"ticks": (now - existing["first_send_tick"]) if dedup else 0,
                                               "deduplicated": dedup})
        else:
            conn.execute("UPDATE action_batches SET note='j1_replay_response_lost', updated_at=now() WHERE id=%s",
                         (existing["id"],))
        conn.commit()
        return {"state": existing["state"], "idem_key": key, "batch_id": existing["id"], "j1_replay": True,
                "deduplicated": dedup, "http": res}
    if j1_replay:
        return refuse("j1_replay_needs_existing_row")

    import psycopg
    try:
        r = conn.execute(
            """INSERT INTO action_batches(idem_key,task_id,step,rule_id,planned_tick,actions,lock_key,state,
                 stream_epoch,first_send_tick,last_send_tick,expect_exec_tick,est_spend_usd)
               VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,'KEYED',%s,%s,%s,%s,%s) RETURNING id""",
            (key, task_id, step, rule_id, planned_tick, json.dumps(actions), lock_key_of(a), epoch, now, now,
             now + 1, est_spend_usd)).fetchone()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        return {"state": "LOCKED", "idem_key": key, "lock_key": lock_key_of(a),
                "reason": "an unfinished batch holds this asset/commodity"}
    bid = r[0]
    conn.commit()                         # intent is on disk before any HTTP
    res = _post(_client(client), key, actions)
    conn.execute("UPDATE action_batches SET state='SENT' WHERE id=%s", (bid,))
    state = _apply(conn, bid, now, res, resend=False)
    conn.commit()
    return {"state": state, "idem_key": key, "batch_id": bid, "http": res}


# ------------------------------------------------------------------ tick

def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def match_receipt(action: dict, data: dict):
    """True = receipt is clearly about this action, False = clearly not, None = cannot tell.
    Keyed on action kind + key fields against the real summary texts."""
    summ = (data.get("summary") or "")
    low = summ.lower()
    k = action.get("kind")
    asm = action.get("assembly_id")
    if not data.get("ok", True):
        m = re.search(r"unknown assembly '([^']+)'", summ)
        if m and asm:
            return m.group(1) == asm
    if k == "spot_trade":
        m = re.search(r"(?:bought|sold)\s+([\d.]+)t\s+(\w+)\s+at", low)
        if not m:
            return False if low else None
        t = _num(action.get("delta_tonnes"))
        return m.group(2) == str(action.get("commodity")).lower() and t is not None and abs(abs(t) - float(m.group(1))) <= 0.006 + 1e-9
    if k == "refuel_assembly":
        return bool(asm) and low.startswith("refuel") and asm.lower() in low
    if k == "bind_flight_software":
        return bool(asm) and low.startswith("bound") and asm.lower() in low and "edge site" not in low
    if k == "bind_site_autonomy":
        pid = str(action.get("program_id") or "").lower()
        return low.startswith("bound") and bool(asm) and asm.lower() in low and (not pid or pid in low)
    if k == "scrap_assembly":
        return bool(asm) and asm.lower() in low
    if k == "launch_transit":
        if asm and asm.lower() in low:
            return True
        return bool(re.search(r"orbit achieved|launch|flt-|scrub|abort|failed", low))
    if k == "deploy_kit":
        kit = str(action.get("kit_id") or "").lower()
        return bool(kit) and kit in low and low.startswith("deployed")
    if k in ("upload_flight_software", "upload_site_autonomy"):
        nm = str(action.get("name") or "").lower()
        return bool(nm) and low.startswith("compiled") and f"'{nm}'" in low
    if k == "build_assembly":
        lab = str(action.get("label") or "").lower()
        return bool(lab) and (low.startswith("built") or low.startswith("packed")) and f"'{lab}'" in low
    if k == "register_blueprint":
        nm = str(action.get("name") or "").lower()
        return bool(nm) and low.startswith("registered") and f"'{nm}'" in low
    return None


def _claim_receipts(conn, tick):
    epoch, lr, _ = stream_position(conn)
    claimed = 0
    already = {s for (arr,) in conn.execute("SELECT claimed_seqs FROM action_batches WHERE stream_epoch=%s", (epoch,)) for s in arr}
    pkts = conn.execute(
        """SELECT seq, tick, kind, packet->'data' FROM stream_packets
           WHERE stream_epoch=%s AND local_recovery=%s AND kind IN ('action_receipt','command_queued')
             AND tick >= COALESCE((SELECT min(first_send_tick) FROM action_batches WHERE state = ANY(%s)),1<<30)
           ORDER BY seq""", (epoch, lr, list(OPEN))).fetchall()
    for seq, ptick, kind, data in pkts:
        if seq in already:
            continue
        opens = conn.execute(
            """SELECT id, actions, last_send_tick, expect_exec_tick, state, queue_execute_tick, command_id, first_send_tick
               FROM action_batches WHERE stream_epoch=%s AND state = ANY(%s) AND first_send_tick IS NOT NULL
               ORDER BY id""", (epoch, list(OPEN))).fetchall()
        queued = (kind == "command_queued" or data.get("execute_tick") is not None
                  or data.get("queued_for_pass_tick") is not None
                  or str(data.get("summary") or "").startswith("QUEUED FOR PASS"))
        strong, weak = [], []
        for bid, acts, last_send, exp, st, qexec, cmd, first in opens:
            if ptick < first:
                continue
            if data.get("command_id") and cmd and data["command_id"] == cmd:
                strong.append((bid, st)); continue
            m = None if queued else match_receipt(acts[0], data)
            if m is True:
                strong.append((bid, st))
            elif m is None or queued:
                lo, hi = exp - 1, max(last_send or exp, exp) + 1
                if lo <= ptick <= hi and st in ("SENT", "QUEUED", "UNKNOWN", "RECONCILING", "INCIDENT"):
                    weak.append((bid, st))
        cands = strong or weak
        if not cands:
            continue
        note = None
        if len(cands) > 1:
            if strong:
                note = "ordered_among_equal_matches"
            elif queued:
                note = "queued_receipt_assigned_in_submit_order"
            else:
                continue          # ambiguous, leave for reconcile
        bid, st = cands[0]       # lowest batch id first
        entry = {"seq": seq, "tick": ptick, "kind": kind, "data": data}
        if queued:
            conn.execute("""UPDATE action_batches SET state='DEFERRED', command_id=COALESCE(%s,command_id),
                 queue_execute_tick=COALESCE(%s,queue_execute_tick), receipts=receipts||%s::jsonb,
                 claimed_seqs=claimed_seqs||%s::bigint[], note=COALESCE(%s,note), updated_at=now() WHERE id=%s""",
                         (data.get("command_id") or data.get("created_id"), data.get("execute_tick"),
                          json.dumps([entry]), [seq], note, bid))
        elif kind == "action_receipt" and isinstance(data.get("ok"), bool):
            if data["ok"]:
                new_state = "RECEIPT_OK"
            elif re.search(r"unknown assembly", str(data.get("summary") or ""), re.I):
                new_state = "REJECTED"
            else:
                new_state = "RECEIPT_FAIL"
            conn.execute("""UPDATE action_batches SET state=%s, receipts=receipts||%s::jsonb,
                 claimed_seqs=claimed_seqs||%s::bigint[], receipt_epoch=%s, receipt_local_recovery=%s,
                 receipt_seq=%s, receipt_tick=%s, note=COALESCE(%s,note), updated_at=now() WHERE id=%s""",
                         (new_state, json.dumps([entry]), [seq], epoch, lr, seq, data.get("tick", ptick), note, bid))
        else:
            continue
        already.add(seq)
        claimed += 1
    return claimed


def _stream_contiguous_until(conn, epoch, lr, from_tick, to_tick) -> bool:
    last_tick = conn.execute("SELECT max(tick) FROM stream_packets WHERE stream_epoch=%s AND local_recovery=%s",
                             (epoch, lr)).fetchone()[0] or 0
    if last_tick < to_tick:
        return False
    g = conn.execute("SELECT gaps FROM stream_cursor WHERE stream_epoch=%s AND local_recovery=%s ORDER BY updated_at DESC LIMIT 1",
                     (epoch, lr)).fetchone()
    if g and g[0]:
        for gap in g[0]:
            t = gap.get("tick")
            if t is None or from_tick <= t <= to_tick + 1:
                return False
    return True


def tick(conn, tick, client=None, writer="manual"):
    """Call once per tick by the lock holder. Returns a summary dict. Sends nothing without the lock."""
    out = {"claimed": 0, "resent": [], "reconciling": [], "failed_final": []}
    out["claimed"] = _claim_receipts(conn, tick)
    epoch, lr, _ = stream_position(conn)
    j1 = (_meta(conn, "j1_dedup_ticks") or {}).get("ticks")  # None: J1 not run; 0: no dedup -> no resend
    can_send = (_meta(conn, "writer") or {}).get("writer") == writer and _holds_lock(conn)
    rows = conn.execute(
        """SELECT id, idem_key, state, actions, stream_epoch, first_send_tick, expect_exec_tick,
                  queue_execute_tick, last_http FROM action_batches WHERE state = ANY(%s) ORDER BY id""",
        (list(OPEN),)).fetchall()
    for bid, key, state, actions, bep, first, exp, qexec, last_http in rows:
        if first is None:
            continue
        queued_evidence = state in ("QUEUED", "DEFERRED") or (last_http and (last_http.get("body") or {}).get("queued"))
        # epoch changed: freeze, reconcile, never resend
        if bep != epoch and state in ("SENT", "UNKNOWN"):
            conn.execute("UPDATE action_batches SET state='RECONCILING', note='epoch_changed', updated_at=now() WHERE id=%s", (bid,))
            out["reconciling"].append(bid); continue
        if state == "UNKNOWN":
            age = tick - first
            window = MAX_RESEND_TICKS if not j1 else min(MAX_RESEND_TICKS, j1)
            if j1 and age <= window and can_send and not queued_evidence:
                fresh = conn.execute("SELECT state, stream_epoch FROM action_batches WHERE id=%s FOR UPDATE", (bid,)).fetchone()
                if fresh[0] == "UNKNOWN" and fresh[1] == epoch:
                    res = _post(_client(client), key, actions)
                    _apply(conn, bid, tick, res, resend=True)
                    out["resent"].append(bid)
                    continue
            conn.execute("UPDATE action_batches SET state='RECONCILING', note=COALESCE(note,'')||'|no_resend', updated_at=now() WHERE id=%s", (bid,))
            out["reconciling"].append(bid); continue
        deadline_base = qexec if (state == "DEFERRED" and qexec) else exp
        if state in ("QUEUED", "DEFERRED") and tick >= deadline_base + 12:
            conn.execute("UPDATE action_batches SET state='RECONCILING', note='no_receipt_+12', updated_at=now() WHERE id=%s", (bid,))
            out["reconciling"].append(bid); continue
        # never queued, stream continuous to exec+16, no receipt -> server never got it
        if state in ("RECONCILING", "UNKNOWN", "SENT") and not queued_evidence and tick >= exp + 16 \
                and _stream_contiguous_until(conn, epoch, lr, first, exp + 16):
            conn.execute("UPDATE action_batches SET state='RECEIPT_FAIL', note='never_received', updated_at=now() WHERE id=%s", (bid,))
            out["failed_final"].append(bid); continue
        if state == "RECONCILING" and tick >= exp + 32:
            conn.execute("UPDATE action_batches SET state='INCIDENT', note='reconcile_timeout_32', updated_at=now() WHERE id=%s", (bid,))
            conn.execute("INSERT INTO human_requests(kind,title,body,tick) VALUES ('incident',%s,%s::jsonb,%s)",
                         (f"batch {bid} unresolved after 32 ticks", json.dumps({"batch_id": bid, "idem_key": key}), tick))
    conn.commit()
    return out


# ------------------------------------------------------------------ snapshots

def read_snapshot(conn, compact=True, client=None, emergency=False):
    """Reserve a quota row (committed), then one GET, no retries. Compact: 2 per 16 ticks (normal use
    leaves one spare); full: 1 per 32 ticks. Unknown network outcome keeps the slot."""
    _, _, now = stream_position(conn)
    window, limit = (16, 2) if compact else (32, 1)
    used = conn.execute("SELECT count(*) FROM snapshots WHERE compact=%s AND tick > %s",
                        (compact, now - window)).fetchone()[0]
    allowed = limit if emergency else limit - 1 if compact else limit
    if used >= max(allowed, 0) or used >= limit:
        return {"ok": False, "reason": f"quota used={used} window={window} emergency={emergency}"}
    cash = conn.execute("""SELECT (packet->'data'->>'cash')::numeric FROM stream_packets WHERE kind='telemetry_pulse'
                           ORDER BY stream_epoch DESC, local_recovery DESC, seq DESC LIMIT 1""").fetchone()
    sid = conn.execute("INSERT INTO snapshots(tick,compact,cash_before) VALUES (%s,%s,%s) RETURNING id",
                       (now, compact, cash[0] if cash else None)).fetchone()[0]
    conn.commit()
    try:
        data = _client(client).get_telemetry(compact=compact)
    except Exception as e:
        conn.execute("UPDATE snapshots SET status='UNKNOWN', note=%s, finished_at=now() WHERE id=%s",
                     (str(e)[:300], sid))
        conn.commit()
        return {"ok": False, "reason": "request_failed_slot_kept", "snapshot_id": sid}
    conn.execute("UPDATE snapshots SET status='OK', data=%s::jsonb, finished_at=now() WHERE id=%s",
                 (json.dumps(data), sid))
    conn.commit()
    return {"ok": True, "snapshot_id": sid, "tick": now, "data": data}
