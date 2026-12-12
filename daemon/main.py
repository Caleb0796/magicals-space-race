"""Daemon entry point.

Shadow (default): read-only DB session, no advisory lock, no server calls; prints what it would do.
    .venv/bin/python daemon/main.py            # loop, prints on change
    .venv/bin/python daemon/main.py --once     # one pass
Live (daemon/live.py): only after main ran `daemon/handover.py give` (meta writer = daemon). Holds the
writer lock, syncs the Azure mirror every ~10 ticks, runs m2.tick / guard / M1 on fresh data.
    daemon/run_live.sh                         # restart wrapper (use this), or:
    .venv/bin/python -u daemon/main.py --live [--sync-every 10] [--max-passes N]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daemon import budget, config, env, guard, m1, playbook  # noqa: E402


def snapshot(conn, state: dict) -> dict:
    t, pulse = m1.latest_packet(conn, "telemetry_pulse")
    out: dict = {"tick": t, "writer": None, "tasks": {}, "playbooks": {}, "guard": [], "stands_open": [],
                 "budget": None}
    r = conn.execute("SELECT value FROM meta WHERE key = 'writer'").fetchone()
    out["writer"] = r[0] if r else None
    cat = state.setdefault("catalog", config.load_catalog())
    for (task_id,) in conn.execute("SELECT DISTINCT task_id FROM fsm WHERE kind = 'task' ORDER BY 1").fetchall():
        try:                                   # one odd task (e.g. hand-written rows) must not blank the rest
            if playbook.spec(conn, task_id) is not None:     # playbook executor (daemon/playbook.py)
                out["playbooks"][task_id] = playbook.plan_next(conn, task_id, t, catalog=cat).brief()
                continue
            cur = m1.current(conn, task_id)
            if cur["step"] in m1.TERMINAL:
                out["tasks"][task_id] = {"step": cur["step"], "kind": "done"}
                continue
            out["tasks"][task_id] = m1.plan_next(conn, task_id, t, cat).brief()
        except Exception as e:  # noqa: BLE001
            out["tasks"][task_id] = {"error": repr(e)[:200]}
    try:
        if "caps" not in state:
            state["caps"] = guard.battery_caps(conn)
        if "event_seq" in state:
            findings = guard.scan(conn, caps=state["caps"], event_after_seq=state["event_seq"])
        else:                                  # first pass: last 16 ticks, then a seq cursor
            findings = guard.scan(conn, caps=state["caps"], event_since_tick=(t or 0) - 16)
        state["event_seq"] = max(state.get("event_seq", 0), guard.max_event_seq(conn))
        out["guard"] = guard.act(conn, findings, live=False, tick=t or 0)
    except Exception as e:  # noqa: BLE001
        out["guard"] = [{"error": repr(e)[:200]}]
    out["stands_open"] = [r[0] for r in conn.execute(
        "SELECT req_id FROM stand_requests WHERE state IN ('SENT','UNKNOWN')").fetchall()]
    st = budget.status(conn) if conn.execute("SELECT 1 FROM meta WHERE key='budget'").fetchone() else None
    if st:
        out["budget"] = {k: st.get(k) for k in ("open_usd", "hour_usd", "stand_usd", "spendable_above_floor",
                                                "endgame_start_tick")}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=float, default=None, help="seconds; default tick_ms from meta budget or 2.5")
    ap.add_argument("--live", action="store_true", help="live writer loop (needs meta writer = daemon)")
    ap.add_argument("--sync-every", type=int, default=10, help="live: ticks between Azure syncs")
    ap.add_argument("--max-passes", type=int, default=None, help="live: stop after N passes")
    a = ap.parse_args(argv)
    if a.live:
        from daemon import live
        return live.main_live(a)
    conn = env.connect(autocommit=True, read_only=True)
    row = budget.get_row(conn) or {}
    interval = a.interval or float(row.get("tick_ms") or config.TICK_MS_DEFAULT) / 1000.0
    state, last = {}, None
    print(f"[shadow] read-only session, no lock, interval {interval}s", flush=True)
    while True:
        try:
            out = snapshot(conn, state)
        except Exception as e:  # keep shadowing; reconnect on connection trouble
            out = {"error": repr(e), "at": time.time()}
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                conn = env.connect(autocommit=True, read_only=True)
            except Exception as e2:  # noqa: BLE001
                out["reconnect_error"] = repr(e2)
        stable = {k: v for k, v in out.items() if k != "tick"}
        h = hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()
        if h != last or a.once:
            print(json.dumps(out, default=str, ensure_ascii=False), flush=True)
            last = h
        if a.once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
