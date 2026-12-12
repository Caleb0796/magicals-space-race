"""Offline test of the live loop (daemon/live.py) + hand-over (daemon/handover.py) + epoch follow
(daemon/sync.py). Throwaway schema, fake client, fake sync, fake clock; live HTTP blocked.
    .venv/bin/python daemon/test_live.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from daemon import handover, live, safeguards, sync as dsync, testkit  # noqa: E402
from daemon.testkit import FakeClient, TestDB, asm  # noqa: E402

check = testkit.Checks()
ROCKET, STATION = "asm-37326", "asm-37466"
BASE = [(776, "built 'szx-lifter-3' (asm-37326) at earth_ladakh for $211034"),
        (984, "deployed kit kit-37327 as 'compsat-129133-0' (asm-37466) at leo_return"),
        (986, "bound Edge Site Autonomy 'compsat_v1' (edge-37431) to asm-37466 (0-lag local control active)"),
        (1000, "bound Edge Site Autonomy 'compsat_v1' (edge-37431) to asm-37326 (0-lag local control active)")]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def fleet():
    return [asm(ROCKET, "szx-lifter-3", "leo_return"), asm(STATION, "compsat-129133-0", "leo_return", batt=940.0)]


def run():
    db = TestDB("lv", writer="manual")
    others = []
    try:
        c = db.c
        db.budget(cash=3_000_000.0, tick=1000)
        for t, s in BASE:
            db.receipt(t, s)
        db.pulse(1013, fleet())
        clock, logs, cl = Clock(), [], FakeClient()
        feed = []

        def sync(conn):
            n = feed.pop(0)() if feed else 0
            return {"new_rows": n, "epoch_moved": dsync.follow_epoch(conn, "co-test")}

        def mk():
            return live.Live(db.connect, client=cl, sync=sync, clock=clock, sleep=clock.sleep, log=logs.append)

        # ---- start refusals + hand-over
        rc = mk().run(max_passes=1)
        check("live refuses to start while meta writer=manual (exit 2) and leaves the lock free",
              rc == 2 and handover.lock_free(c) and not cl.sent, (rc, logs[-1:]))
        o = db.connect()
        others.append(o)
        o.execute("SELECT pg_advisory_lock(%s)", (db.lock,))
        g = handover.give(c)
        check("give refuses while the writer lock is held (send in flight)",
              not g["ok"] and handover.writer(c) == "manual", g)
        o.execute("SELECT pg_advisory_unlock(%s)", (db.lock,))
        g = handover.give(c)
        check("give: writer=daemon when the lock is free; lock released again",
              g["ok"] and handover.writer(c) == "daemon" and handover.lock_free(c), g)
        o.execute("SELECT pg_advisory_lock(%s)", (db.lock,))
        rc = mk().run(max_passes=1)
        check("live refuses when another process holds the writer lock (exit 3)", rc == 3, rc)
        o.execute("SELECT pg_advisory_unlock(%s)", (db.lock,))

        # ---- running
        lv = mk()
        check("start: lock taken", lv.start() is None and not handover.lock_free(c))
        out = lv.pass_once()
        sent = sorted((a[0]["assembly_id"], a[0]["program_id"]) for _, a in cl.sent)
        check("pass 1 (sync, fresh pulse): guard re-binds approved programs over compsat_v1",
              out["fresh"] and sent == [(ROCKET, "edge-37273"), (STATION, "edge-37272")], (out, sent))
        check("status line printed on the sync pass + heartbeat meta",
              any("T=1013" in x and "fresh" in x for x in logs)
              and c.execute("SELECT value->>'T' FROM meta WHERE key='daemon_status'").fetchone()[0] == "1013", logs[-1:])
        for _ in range(9):
            lv.sleep(lv.tick_s)
            o2 = lv.pass_once()
            check_ok = not o2["synced"] and not o2["fresh"]
            if not check_ok:
                break
        check("passes 2-10: no sync (every 10 ticks), no actions", check_ok and len(cl.sent) == 2, o2)

        def fix():
            db.receipt(1015, "bound Edge Site Autonomy 'launcher_safe_v2' (edge-37273) to asm-37326 (0-lag local control active)")
            db.receipt(1016, "bound Edge Site Autonomy 'compute_v2' (edge-37272) to asm-37466 (0-lag local control active)")
            db.pulse(1023, fleet())
            return 3
        feed.append(fix)
        lv.sleep(lv.tick_s)
        out = lv.pass_once()
        st = [r[0] for r in c.execute("SELECT state FROM action_batches ORDER BY id").fetchall()]
        check("sync 2: receipts claim both re-binds, guard quiet, nothing new sent",
              out["synced"] and out["fresh"] and st == ["RECEIPT_OK", "RECEIPT_OK"] and len(cl.sent) == 2, (out, st))

        # ---- stale feed: fail closed
        db.receipt(1024, "bound Edge Site Autonomy 'stage_idle_off' (edge-37962) to asm-37326 (0-lag local control active)")
        for _ in range(3):
            for _ in range(10):
                lv.sleep(lv.tick_s)
                out = lv.pass_once()
        hr = c.execute("SELECT count(*) FROM human_requests WHERE body->>'daemon_key' LIKE 'stale:%'").fetchone()[0]
        check("3 syncs without a new pulse: no actions (even with a new overwrite) + one 'feed stale' row",
              len(cl.sent) == 2 and hr == 1 and lv.stale == 3, (len(cl.sent), hr, lv.stale))
        feed.append(lambda: db.pulse(1040, fleet()) and 1)
        for _ in range(10):
            lv.sleep(lv.tick_s)
            out = lv.pass_once()
            if out["synced"]:
                break
        check("feed moves again -> fresh -> the overwrite is re-bound",
              out["fresh"] and [a[0]["program_id"] for _, a in cl.sent[2:]] == ["edge-37273"], cl.sent[2:])

        # ---- epoch change: cursor follows
        feed.append(lambda: db.pkt("telemetry_pulse", 1050, {"tick": 1050, "cash": 2_900_000.0,
                                                             "assemblies": fleet()}, epoch=8) and 1)
        for _ in range(10):
            lv.sleep(lv.tick_s)
            out = lv.pass_once()
            if out["synced"]:
                break
        ep = c.execute("SELECT max(stream_epoch) FROM stream_cursor").fetchone()[0]
        hr = c.execute("SELECT count(*) FROM human_requests WHERE body->>'daemon_key' = 'epoch:8'").fetchone()[0]
        check("new stream epoch -> cursor row added (send_batch follows it) + one incident row",
              ep == 8 and hr == 1 and out["T"] == 1050 and out["fresh"], (ep, hr, out.get("T")))
        cash = safeguards.latest_pulse_cash(c)
        check("A on the live pass: budget cash follows the newest pulse",
              cash == (1050, 2_900_000.0) and lv.last_status.get("cash") == 2_900_000.0, (cash, lv.last_status))

        # ---- DB connection dropped mid-run: reconnect, re-take the lock, carry on
        pid = lv.conn.info.backend_pid
        c.execute("SELECT pg_terminate_backend(%s)", (pid,))
        rc = lv.loop(max_passes=2)
        check("dropped DB session: reconnect + lock re-taken, loop continues",
              rc == 0 and lv.conn.info.backend_pid != pid and not handover.lock_free(c)
              and any("reconnected" in x for x in logs), logs[-3:])

        # ---- hand back
        b = handover.back(c, wait_s=0)
        check("back: writer=manual at once; lock still held until the daemon's next pass",
              handover.writer(c) == "manual" and not b["lock_free"], b)
        rc = lv.loop(max_passes=5)
        lv.stop()
        check("daemon sees writer=manual -> exits 0 and releases the lock (main_tx can send)",
              rc == 0 and handover.lock_free(c) and any("handed back" in x for x in logs), (rc, logs[-1:]))
        check("hand-back sent nothing extra", len(cl.sent) == 3, len(cl.sent))
    finally:
        for o in others:
            o.close()
        db.close()


def main():
    testkit.block_live_http()
    run()
    print(f"ALL OK ({check.n} checks)")


if __name__ == "__main__":
    main()
