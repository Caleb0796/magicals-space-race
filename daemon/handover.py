#!/usr/bin/env python3
"""Writer hand-over between main (manual) and the live daemon. Local ledger only; nothing here talks to
the game server.

  .venv/bin/python daemon/handover.py status
  .venv/bin/python daemon/handover.py give            # main -> daemon: meta writer = daemon
  .venv/bin/python daemon/handover.py back            # daemon -> main: meta writer = manual, wait for lock
  .venv/bin/python daemon/handover.py release-observer --owner-said "<owner's words>"
                                                      # OWNER ONLY: observer -> manual (then give -> daemon)

give: refuses while the writer lock (meta writer_lock, 7210213) is held by anyone -- a main_tx.py send in
flight or a daemon already running -- so the switch never happens mid-send. back: sets writer=manual at
once (send_batch and the daemon refuse to send from then on), then waits until the daemon has released
the lock; main_tx.py can send again when it prints lock_free=true.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from daemon import env  # noqa: E402

DEFAULT_LOCK = 7210213  # MagicalS (SZX uses 7210212)
OPEN = ("KEYED", "SENT", "QUEUED", "DEFERRED", "UNKNOWN", "RECONCILING", "INCIDENT")


def lock_id(conn) -> int:
    r = conn.execute("SELECT value FROM meta WHERE key = 'writer_lock'").fetchone()
    v = (r[0] if r else None) or {}
    return int(v.get("lock_id", DEFAULT_LOCK)) if isinstance(v, dict) else int(v)


def writer(conn) -> str | None:
    r = conn.execute("SELECT value FROM meta WHERE key = 'writer'").fetchone()
    v = r[0] if r else None
    return v.get("writer", v.get("mode")) if isinstance(v, dict) else v


def set_writer(conn, mode: str, by: str, **extra) -> dict:
    val = {"writer": mode, "by": by, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}
    conn.execute("""INSERT INTO meta (key, value) VALUES ('writer', %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (Jsonb(val),))
    if not conn.autocommit:
        conn.commit()
    return val


def lock_free(conn, lid: int | None = None) -> bool:
    """True if nobody holds the writer lock (probe: try + immediate unlock)."""
    lid = lock_id(conn) if lid is None else lid
    got = conn.execute("SELECT pg_try_advisory_lock(%s)", (lid,)).fetchone()[0]
    if got:
        conn.execute("SELECT pg_advisory_unlock(%s)", (lid,))
    if not conn.autocommit:
        conn.commit()
    return bool(got)


def lock_holder(conn, lid: int | None = None) -> dict | None:
    lid = lock_id(conn) if lid is None else lid
    r = conn.execute(
        """SELECT l.pid, a.application_name, a.backend_start::text FROM pg_locks l
             LEFT JOIN pg_stat_activity a ON a.pid = l.pid
            WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1
              AND l.classid::bigint = %s AND l.objid::bigint = %s""",
        ((lid >> 32) & 0xFFFFFFFF, lid & 0xFFFFFFFF)).fetchone()
    return {"pid": r[0], "app": r[1], "since": r[2]} if r else None


def open_batches(conn) -> list:
    return [{"id": i, "key": k, "state": s} for i, k, s in conn.execute(
        "SELECT id, idem_key, state FROM action_batches WHERE state = ANY(%s) ORDER BY id", (list(OPEN),)).fetchall()]


def status(conn) -> dict:
    hb = conn.execute("SELECT value, updated_at::text FROM meta WHERE key = 'daemon_status'").fetchone()
    out = {"writer": writer(conn), "lock_id": lock_id(conn), "lock_holder": lock_holder(conn),
           "open_batches": open_batches(conn), "daemon_status": hb[0] if hb else None,
           "daemon_status_at": hb[1] if hb else None}
    if not conn.autocommit:
        conn.commit()
    return out


def give(conn, by: str = "main") -> dict:
    """main -> daemon. Refuses if the lock is held (send in flight / daemon already up)."""
    w = writer(conn)
    if w == "observer":
        return {"ok": False, "reason": "writer is 'observer': the owner is the only MagicalS writer; "
                "only the owner may release it (handover.py release-observer)"}
    if w == "daemon":
        return {"ok": True, "note": "writer already daemon", "status": status(conn)}
    lid = lock_id(conn)
    got = conn.execute("SELECT pg_try_advisory_lock(%s)", (lid,)).fetchone()[0]
    if not conn.autocommit:
        conn.commit()
    if not got:
        return {"ok": False, "reason": "writer lock held (main_tx send in flight or a daemon running)",
                "lock_holder": lock_holder(conn)}
    try:                                   # switch while holding the lock: no send can be mid-flight
        t = conn.execute("SELECT max(tick) FROM stream_packets").fetchone()[0]
        val = set_writer(conn, "daemon", by, from_writer=w, ledger_tick=t)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (lid,))
        if not conn.autocommit:
            conn.commit()
    return {"ok": True, "writer": val, "open_batches": open_batches(conn)}


def back(conn, by: str = "main", wait_s: float = 30.0, sleep=time.sleep) -> dict:
    """daemon -> main. writer=manual at once; then wait (<= wait_s) until the daemon released the lock."""
    if writer(conn) == "observer":
        return {"ok": False, "reason": "writer is 'observer'; back would silently unlock it -- refused"}
    val = set_writer(conn, "manual", by, from_writer=writer(conn))
    deadline = time.monotonic() + wait_s
    free = lock_free(conn)
    while not free and time.monotonic() < deadline:
        sleep(1.0)
        free = lock_free(conn)
    return {"ok": free, "writer": val, "lock_free": free, "lock_holder": None if free else lock_holder(conn)}


def release_observer(conn, owner_said: str) -> dict:
    """observer -> manual. Only on the owner's explicit word, which is recorded in meta with the switch."""
    if writer(conn) != "observer":
        return {"ok": False, "reason": f"writer is {writer(conn)!r}, not 'observer'"}
    if not owner_said or len(owner_said.strip()) < 2:
        return {"ok": False, "reason": "--owner-said '<the owner's words>' is required"}
    val = set_writer(conn, "manual", "owner", from_writer="observer", owner_said=owner_said.strip()[:200])
    return {"ok": True, "writer": val}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "release-observer":
        said = argv[argv.index("--owner-said") + 1] if "--owner-said" in argv and argv.index("--owner-said") + 1 < len(argv) else ""
        conn = env.connect(autocommit=True)
        try:
            out = release_observer(conn, said)
        finally:
            conn.close()
        print(json.dumps(out, default=str, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if not argv or argv[0] not in ("status", "give", "back"):
        print(__doc__)
        return 2
    conn = env.connect(autocommit=True)
    try:
        if argv[0] == "status":
            out = status(conn)
        elif argv[0] == "give":
            out = give(conn)
        else:
            out = back(conn)
    finally:
        conn.close()
    print(json.dumps(out, default=str, ensure_ascii=False))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
