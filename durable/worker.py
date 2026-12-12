#!/usr/bin/env python
"""Durable Intelligence sync worker (team MagicalS). Read-only on PG: never writes fsm/decisions, never calls
the game server. Mirrors every fsm row (M1 launch tasks + playbook tasks) and every `decisions` row (Fable
decisions from swarm/decider.py) to a Durable workflow transition, idempotently, and wakes the decider on key
events.

  .venv/bin/python durable/worker.py --once   # one pass against the real ledger (PG via daemon.env.connect)
  .venv/bin/python durable/worker.py --demo   # offline demo in a throwaway schema (daemon/testkit.TestDB)
  .venv/bin/python durable/worker.py          # loop (poll 2 s); the brain starts it, nothing here daemonises

Credentials ONLY via daemon.env.get: DURABLE_API_URL and DURABLE_API_TOKEN (alias DURABLE_API_KEY).
Missing => backlog mode: rows are logged to outbox.jsonl as 'backlog' and back-filled in order once they exist.
State is files only: outbox.jsonl (sync log), events.jsonl (wake log).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from daemon import env  # noqa: E402

OUTBOX = HERE / "outbox.jsonl"
EVENTS = HERE / "events.jsonl"
DECIDER = REPO / "swarm" / "decider.py"
PYTHON = REPO / ".venv" / "bin" / "python"
DECIDER_TIMEOUT_S = 120

# fsm step -> cookbook state (PLANNED, FUELED, AWAITING_WEATHER, LAUNCHED, IN_TRANSIT, ARRIVED, DEPLOYED).
# The raw step always stays in the payload. Unmapped steps pass through unchanged.
M1_STATE = {"PLANNED": "PLANNED", "BUILDING": "PLANNED", "BUILT": "PLANNED", "QUALIFIED": "PLANNED",
            "PROPELLANT_READY": "PLANNED", "FUELED": "FUELED", "SOFTWARE_BOUND": "FUELED",
            "WEATHER_HOLD": "AWAITING_WEATHER", "WEATHER_GO": "AWAITING_WEATHER", "LAUNCH_SENT": "LAUNCHED",
            "ORBITED": "ARRIVED", "BIND_AUTONOMY": "ARRIVED", "AUTONOMY_VERIFY": "ARRIVED",
            "ACTIVE": "DEPLOYED", "PAYLOAD_PENDING": "ARRIVED", "ACTIVE_ASSET": "DEPLOYED", "DONE": "DEPLOYED",
            "LOST": "FAILED", "CANCELLED": "CANCELLED"}
# playbook rows (daemon/playbook.py): LOADED, STEP_DONE/STEP_SKIPPED (evidence_id = step id), LEDGER
# (after each costed send), DONE, FAILED, CANCELLED.  STEP_DONE state depends on what the step does.
PB_TERMINAL_STATE = {"LOADED": "PLANNED", "DONE": "DEPLOYED", "FAILED": "FAILED", "CANCELLED": "CANCELLED"}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_log(path: Path, keyf) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                out[keyf(r)] = r
    return out


def append(path: Path, rec: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(rec, default=str) + "\n")


# ------------------------------------------------------------------ mapping

def pb_steps(loaded_payload: dict | None) -> dict:
    """step id -> set of action kinds, from the LOADED row's embedded playbook."""
    out = {}
    for s in ((loaded_payload or {}).get("playbook") or {}).get("steps") or []:
        kinds = {a.get("kind") for a in s.get("actions") or []}
        if s.get("stand"):
            kinds.add("stand")
        out[s.get("id")] = kinds
    return out


def is_playbook(row: dict, ctx: dict) -> bool:
    return (row.get("payload") or {}).get("task_type") == "playbook" or row["task_id"] in ctx["playbooks"] \
        or (row["step"] == "LOADED" and "playbook" in (row.get("payload") or {}))


def map_state(row: dict, ctx: dict) -> str:
    step = row["step"]
    if not is_playbook(row, ctx):
        return M1_STATE.get(step, step)
    if step in PB_TERMINAL_STATE:
        return PB_TERMINAL_STATE[step]
    kinds = ctx["playbooks"].get(row["task_id"], {}).get(row.get("evidence_id"), set())
    if step in ("STEP_DONE", "STEP_SKIPPED"):
        if "launch_transit" in kinds:
            return "IN_TRANSIT"          # launch_transit receipt arrived
        if "deploy_kit" in kinds:
            return "DEPLOYED"
        if "refuel_assembly" in kinds or "earth_surface_transfer" in kinds:
            return "FUELED"
    return ctx["last_state"].get(row["task_id"], "PLANNED")   # LEDGER etc.: carry the state forward


def slim_payload(row: dict) -> dict:
    p = dict(row.get("payload") or {})
    pb = p.get("playbook")
    if isinstance(pb, dict):           # do not ship whole playbooks (code sources) into the trace
        p["playbook"] = {"id": pb.get("id"), "auto": pb.get("auto"), "steps": [s.get("id") for s in pb.get("steps") or []]}
    return p


def build_body(row: dict, cid: str, state: str, ctx: dict) -> dict:
    return {"company_id": cid, "task_id": row["task_id"], "version": row["version"], "step": row["step"],
            "state": state, "kind": row.get("kind"),
            "task_type": "playbook" if is_playbook(row, ctx) else "launch",
            "evidence_id": row.get("evidence_id"), "tick": row.get("tick"),
            "event_id": f"{row['task_id']}:{row['version']}", "payload": slim_payload(row)}


def decision_body(d: dict, cid: str) -> dict:
    return {"company_id": cid, "decision_id": d["id"], "event_id": d.get("event_id"), "version": 1,
            "state": "DECIDED", "step": "DECISION", "kind": "decision", "role": d.get("role"),
            "candidate_id": d.get("candidate_id"), "reason": d.get("reason"), "tick": d.get("tick"),
            "payload": d.get("payload")}


def build_request(url: str, token: str, wf_id: str, version, body: dict, key: str) -> dict:
    """UNVERIFIED adapter (SZX's guess): no public Durable workflow API docs. Replace only this function
    once the organisers' real API is known. Token only goes into a header; never log the request."""
    return {"method": "PUT", "url": f"{url.rstrip('/')}/workflows/{wf_id}/transitions/{version}",
            "headers": {"Authorization": f"Bearer {token}", "Idempotency-Key": key,
                        "Content-Type": "application/json"}, "json": body}


class Durable:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def transition(self, wf_id, version, body, key) -> dict:
        import httpx
        q = build_request(self.url, self.token, wf_id, version, body, key)
        r = httpx.request(q["method"], q["url"], json=q["json"], timeout=15, headers=q["headers"])
        r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            return {}


def make_durable():
    url = env.get("DURABLE_API_URL")
    tok = env.get("DURABLE_API_TOKEN") or env.get("DURABLE_API_KEY")
    return Durable(url, tok) if url and tok else None


# ------------------------------------------------------------------ db helpers

def company_id(conn) -> str:
    try:
        r = conn.execute("select value->>'company_id' from meta where key='env'").fetchone()
        if r and r[0]:
            return r[0]
        r = conn.execute("select company_id from stream_cursor limit 1").fetchone()
        if r:
            return r[0]
    except Exception:  # noqa: BLE001
        pass
    return env.get("SPACERACE_COMPANY_ID") or "co-unknown"


def fetch(conn, sql: str, args=()) -> list[dict]:
    try:
        cur = conn.execute(sql, args)
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception:  # noqa: BLE001  (table absent / not yet built: tolerate)
        return []


def max_decision_id(conn) -> int:
    r = fetch(conn, "select coalesce(max(id),0) as m from decisions")
    return r[0]["m"] if r else 0


def run_decider() -> dict:
    """swarm/decider.py --once as a subprocess (120 s timeout). {'ran': bool, 'status': str}."""
    if not DECIDER.exists():
        return {"ran": False, "status": "no_decider"}
    try:
        p = subprocess.run([str(PYTHON), str(DECIDER), "--once"], cwd=str(REPO), capture_output=True,
                           text=True, timeout=DECIDER_TIMEOUT_S)
        return {"ran": True, "status": "woken" if p.returncode == 0 else f"decider_rc{p.returncode}"}
    except subprocess.TimeoutExpired:
        return {"ran": True, "status": "decider_timeout"}


# ------------------------------------------------------------------ events

def wake_label(row: dict, ctx: dict, first_ledger: bool) -> str | None:
    step, pb = row["step"], is_playbook(row, ctx)
    if pb:
        kinds = ctx["playbooks"].get(row["task_id"], {}).get(row.get("evidence_id"), set())
        if step == "LEDGER" and first_ledger:
            return "first_gate_passed"          # first costed step sent
        if step == "STEP_DONE" and "launch_transit" in kinds:
            return "launch_transit_receipt"
        if step == "STEP_DONE" and "deploy_kit" in kinds:
            return "asset_deployed"
        if step == "FAILED":
            return "step_failed"
        if step == "DONE":
            return "asset_deployed"
        return None
    return {"ORBITED": "launch_transit_receipt", "LOST": "step_failed", "ACTIVE_ASSET": "asset_deployed",
            "ACTIVE": "asset_deployed"}.get(step)


def process(conn, durable, *, outbox: Path | None = None, events: Path | None = None, decider=None,
            log=print) -> dict:
    outbox, events, decider = outbox or OUTBOX, events or EVENTS, decider or run_decider
    cid = company_id(conn)
    synced = load_log(outbox, lambda r: r["key"])
    woke = load_log(events, lambda r: r["event_key"])
    rows = fetch(conn, "select * from fsm order by tick nulls first, task_id, version")
    rows.sort(key=lambda r: (r["tick"] if r["tick"] is not None else 0, str(r["task_id"]), r["version"]))
    ctx = {"playbooks": {}, "last_state": {}}
    for r in rows:      # LOADED rows first so step->kinds is known for every STEP_DONE
        if r["step"] == "LOADED" and "playbook" in (r.get("payload") or {}):
            ctx["playbooks"][r["task_id"]] = pb_steps(r["payload"])
    stats = {"written": 0, "synced": 0, "backlog": 0, "wakes": 0}
    stop = False
    seen_ledger: set = set()
    hdr_before = max_decision_id(conn)

    def sync(key, wf_id, version, step, body, tick):
        nonlocal stop
        rec = synced.get(key)
        if stop or (rec and rec["status"] == "synced"):
            return
        if durable:
            try:
                resp = durable.transition(wf_id, version, body, key)
            except Exception as e:  # noqa: BLE001  keep order: stop at first failure
                log(f"durable error on {key}: {type(e).__name__}")
                stop = True
                return
            rec = {"key": key, "status": "synced", "mode": "backfill" if rec else "live", "workflow_id": wf_id,
                   "step": step, "state": body["state"], "resp": resp, "unverified_adapter": True, "at": now()}
            stats["synced"] += 1
        elif not rec:
            rec = {"key": key, "status": "backlog", "workflow_id": wf_id, "step": step, "state": body["state"],
                   "tick": tick, "body": body, "at": now()}
            stats["backlog"] += 1
        else:
            return
        append(outbox, rec)
        synced[key] = rec
        stats["written"] += 1
        log(f"{rec['status']:7s} {wf_id} v{version} {step} -> {body['state']}")

    for row in rows:
        state = map_state(row, ctx)
        ctx["last_state"][row["task_id"]] = state
        pb = is_playbook(row, ctx)
        wf_id = f"{'playbook' if pb else row.get('kind') or 'launch'}:{cid}:{row['task_id']}"
        if not pb and (row.get("kind") or "task") == "task":
            wf_id = f"launch:{cid}:{row['task_id']}"
        key = f"{cid}:{row['task_id']}:{row['version']}"
        body = build_body(row, cid, state, ctx)
        sync(key, wf_id, row["version"], row["step"], body, row.get("tick"))
        first = row["step"] == "LEDGER" and row["task_id"] not in seen_ledger
        if row["step"] == "LEDGER":
            seen_ledger.add(row["task_id"])
        label = wake_label(row, ctx, first)
        if not label:
            continue
        ekey = f"{label}:{row['task_id']}:{row['version']}" if label != "first_gate_passed" \
            else f"{label}:{row['task_id']}"
        prev = woke.get(ekey)
        if prev and prev.get("status") in ("woken", "decider_timeout") or (prev and str(prev.get("status", "")).startswith("decider_rc")):
            continue
        before = max_decision_id(conn)
        res = decider()
        if not res["ran"]:
            if prev:      # already recorded as pending; do not spam
                continue
        did = None
        if res["ran"]:
            new = fetch(conn, "select id, event_id from decisions where id > %s order by id", (before,))
            match = [d for d in new if d["event_id"] and row["task_id"] in d["event_id"]] or new
            did = match[-1]["id"] if match else None
        ev = {"event_key": ekey, "event_id": f"{row['task_id']}:{row['version']}", "label": label,
              "workflow_id": wf_id, "decision_id": did, "status": res["status"], "step": row["step"],
              "event_tick": row.get("tick"), "at": now()}
        append(events, ev)
        woke[ekey] = ev
        stats["wakes"] += 1
        log(f"wake    {ekey} -> {res['status']} decision {did}")

    # Fable decisions written by swarm/decider.py
    for d in fetch(conn, "select * from decisions order by id"):
        wf_id = f"decision:{cid}:{d['event_id']}"
        sync(f"{cid}:decision:{d['id']}:1", wf_id, 1, "DECISION", decision_body(d, cid), d.get("tick"))
    return stats


# ------------------------------------------------------------------ demo

def demo() -> int:
    import tempfile
    from psycopg.types.json import Jsonb
    from daemon.testkit import TestDB
    t = TestDB("durable_demo")
    tmp = Path(tempfile.mkdtemp(prefix="durable_demo_"))
    outbox, events = tmp / "outbox.jsonl", tmp / "events.jsonl"
    try:
        c = t.c
        pb = {"id": "pbd", "auto": True, "steps": [
            {"id": "build", "actions": [{"kind": "build_assembly"}]}, {"id": "fuel", "actions": [{"kind": "refuel_assembly"}]},
            {"id": "launch", "actions": [{"kind": "launch_transit"}]}, {"id": "deploy", "actions": [{"kind": "deploy_kit"}]}]}
        rows = [("pbd", 1, "LOADED", None, 100, {"task_type": "playbook", "playbook": pb}),
                ("pbd", 2, "STEP_DONE", "build", 110, {}), ("pbd", 3, "LEDGER", "k1", 111, {"spend_usd": 5}),
                ("pbd", 4, "STEP_DONE", "fuel", 120, {}), ("pbd", 5, "STEP_DONE", "launch", 130, {}),
                ("pbd", 6, "STEP_DONE", "deploy", 140, {}),
                ("m1x", 1, "PLANNED", None, 100, {"task_type": "launch"}), ("m1x", 2, "LOST", "ep/9", 150, {})]
        for r in rows:
            c.execute("insert into fsm (task_id,version,step,evidence_id,tick,payload) values (%s,%s,%s,%s,%s,%s)",
                      (*r[:5], Jsonb(r[5])))
        c.execute("insert into decisions (event_id, role, reason, tick) values ('pbd:5','commander','demo',130)")

        def stub():
            c.execute("insert into decisions (event_id, role, reason, tick) values (%s,'commander','stub wake',0) "
                      "on conflict do nothing", (f"stub:{time.time_ns()}",))
            return {"ran": True, "status": "woken"}
        kw = dict(outbox=outbox, events=events, decider=stub)
        print("-- pass 1 (no creds -> backlog)");   a = process(c, None, **kw)
        print("-- pass 2 (replay: no-op)");          b = process(c, None, **kw)

        class Fake(Durable):
            def __init__(s): pass
            def transition(s, wf, v, body, key): return {"ok": True}
        print("-- pass 3 (creds arrive: back-fill)"); d3 = process(c, Fake(), **kw)
        print("-- pass 4 (idempotent)");               d4 = process(c, Fake(), **kw)
        ob = [json.loads(x) for x in outbox.read_text().splitlines()]
        ev = [json.loads(x) for x in events.read_text().splitlines()]
        assert a["backlog"] == 13 and b["written"] == 0, (a, b)
        assert d3["synced"] == 13 and d4["written"] == 0, (d3, d4)
        assert [e["label"] for e in ev] == ["first_gate_passed", "launch_transit_receipt", "asset_deployed", "step_failed"], ev
        states = {(o["workflow_id"].split(":")[-1], o["step"]): o["state"] for o in ob}
        assert states[("pbd", "STEP_DONE")] in ("PLANNED", "FUELED", "IN_TRANSIT", "DEPLOYED")
        print(f"demo OK: outbox lines={len(ob)} (backlog {sum(o['status']=='backlog' for o in ob)}, synced "
              f"{sum(o['status']=='synced' for o in ob)}), events lines={len(ev)}")
        return 0
    finally:
        t.close()
        for p in (outbox, events):
            p.unlink(missing_ok=True)
        tmp.rmdir()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--poll", type=float, default=2.0)
    a = ap.parse_args()
    if a.demo:
        return demo()
    durable = make_durable()
    print("durable:", "credentials present (adapter UNVERIFIED)" if durable else "NO CREDENTIALS -> backlog mode")
    conn = env.connect()
    while True:
        try:
            print("stats:", process(conn, durable))
        except Exception as e:  # noqa: BLE001
            print("pass error:", type(e).__name__, str(e)[:120])
            try:
                conn = env.connect()
            except Exception:  # noqa: BLE001
                pass
        if a.once:
            return 0
        time.sleep(a.poll)


if __name__ == "__main__":
    sys.exit(main())
