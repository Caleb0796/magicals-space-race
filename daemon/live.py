"""Live daemon loop (after main hands over: daemon/handover.py give). The ONLY game-server writer while
meta writer = 'daemon'; holds the advisory writer lock for its whole life.

Per tick (tick_ms from meta budget, 2.5 s today):
  - meta writer must still be 'daemon' (hand-back => release lock, exit 0) and the lock must be held
  - every N ticks: check the local feed (MagicalS: ground/ingest.py fills stream_packets; daemon/sync.LocalFeed)
  - m2.tick on the LEDGER tick (max synced tick; never an estimate ahead of the server)
  - only on a FRESH pass (a sync just ran and the newest pulse tick advanced): Safeguard A cash refresh,
    guard scan + act (B overwrite, health, events), M1 advance of every open launch task (C stock, D gate),
    then one advance per open playbook (daemon/playbook.py; sends for at most one step each).
    A stale feed (no new pulse for 3 syncs) => no actions at all + one human_requests row (fail closed).
  - one status line per sync (~10 ticks) + meta 'daemon_status' heartbeat.
Exit codes: 0 handed back / done, 2 refused (writer != daemon), 3 writer lock held elsewhere / lost.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from daemon import budget, config, guard, handover, m1, m2, playbook, safeguards  # noqa: E402

EXIT_OK, EXIT_REFUSED, EXIT_LOCK = 0, 2, 3
LAUNCH_TERMINAL = m1.TERMINAL


def _sb():
    return m2._sb()


class Live:
    def __init__(self, connect, *, client=None, sync=None, clock=time.monotonic, sleep=time.sleep, log=None,
                 sync_every_ticks: int = 10, stale_syncs_alert: int = 3, max_task_steps: int = 6):
        self.connect, self.client, self.sync = connect, client, sync
        self.clock, self.sleep = clock, sleep
        self.log = log or (lambda s: print(s, flush=True))
        self.sync_every, self.stale_alert, self.max_task_steps = sync_every_ticks, stale_syncs_alert, max_task_steps
        self.conn = None
        self.lid = None
        self.tick_s = 2.5
        self.next_sync = float("-inf")
        self.last_pulse_tick = None
        self.stale = 0
        self.sync_fail = 0
        self.errors = 0
        self.event_since = None
        self.caps = None
        self.catalog = config.load_catalog()
        self.last_status = {}

    # ------------------------------------------------------------ lifecycle

    def _take_lock(self) -> bool:
        got = self.conn.execute("SELECT pg_try_advisory_lock(%s)", (self.lid,)).fetchone()[0]
        return bool(got)

    def start(self) -> int | None:
        self.conn = self.connect()
        w = handover.writer(self.conn)
        if w != "daemon":                         # checked BEFORE the lock: a refused start never blocks main
            self.log(f"[live] refused: meta writer={w!r}, not 'daemon' (main runs: daemon/handover.py give)")
            self.conn.close()
            return EXIT_REFUSED
        self.lid = handover.lock_id(self.conn)
        if not self._take_lock():
            self.log(f"[live] refused: writer lock {self.lid} held by {handover.lock_holder(self.conn)}")
            self.conn.close()
            return EXIT_LOCK
        if handover.writer(self.conn) != "daemon":
            self.stop()
            return EXIT_REFUSED
        row = budget.get_row(self.conn) or {}
        self.tick_s = float(row.get("tick_ms") or config.TICK_MS_DEFAULT) / 1000.0
        self.caps = guard.battery_caps(self.conn)
        self.log(f"[live] started: writer=daemon, lock {self.lid} held, tick {self.tick_s}s, "
                 f"sync every {self.sync_every} ticks")
        return None

    def stop(self) -> None:
        if self.conn is None:
            return
        try:
            if not self.conn.closed:
                self.conn.execute("SELECT pg_advisory_unlock(%s)", (self.lid,))
        except Exception:  # noqa: BLE001
            pass
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass

    def _reconnect(self) -> int | None:
        """DB trouble: new session, writer check, re-take the lock (the server dropped it with the old
        session). Nothing is sent before the lock is ours again."""
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass
        for i in range(3):
            try:
                self.conn = self.connect()
                if handover.writer(self.conn) != "daemon":
                    return EXIT_OK
                if self._take_lock():
                    self.log("[live] reconnected, lock re-taken")
                    return None
                self.log(f"[live] reconnect: lock held by {handover.lock_holder(self.conn)}")
                self.conn.close()
            except Exception as e:  # noqa: BLE001
                self.log(f"[live] reconnect {i + 1} failed: {e!r}"[:200])
            self.sleep(2.0)
        return EXIT_LOCK

    # ------------------------------------------------------------ helpers

    def human(self, kind: str, title: str, key: str, body: dict | None = None, tick: int | None = None) -> bool:
        """One human_requests row per key (daemon_key). Returns True if a new row was written."""
        c = self.conn
        if c.execute("SELECT 1 FROM human_requests WHERE body->>'daemon_key' = %s", (key,)).fetchone():
            return False
        c.execute("INSERT INTO human_requests (kind, title, body, tick) VALUES (%s, %s, %s, %s)",
                  (kind, title[:200], Jsonb({"daemon_key": key, **(body or {})}), tick))
        if not c.autocommit:
            c.commit()
        return True

    def launch_tasks(self) -> list[str]:
        out = []
        for (tid,) in self.conn.execute("SELECT DISTINCT task_id FROM fsm WHERE kind = 'task' ORDER BY 1").fetchall():
            cur = m1.current(self.conn, tid)
            if cur and cur["step"] not in LAUNCH_TERMINAL and m1.facts(self.conn, tid).get("task_type") == "launch":
                out.append(tid)
        return out

    def advance_tasks(self, T: int) -> dict:
        res = {}
        for tid in self.launch_tasks():
            last = None
            for _ in range(self.max_task_steps):
                r = m1.advance(self.conn, tid, tick=T, writer="daemon", client=self.client, catalog=self.catalog)
                p = last = r["proposal"]
                if p["kind"] == "transition":
                    continue
                if p["kind"] in ("problem", "approval"):
                    why = re.sub(r"\d+", "#", p.get("why") or "")[:80]
                    self.human("problem" if p["kind"] == "problem" else "question",
                               f"M1 {tid} {p.get('step')}: {p.get('why')}", f"m1:{tid}:{p.get('step')}:{p['kind']}:{why}",
                               {"task_id": tid, "proposal": p}, T)
                if p["kind"] == "action":
                    last = {**p, "m2_state": (r.get("m2") or {}).get("state"),
                            "m2_reason": (r.get("m2") or {}).get("reason")}
                break
            res[tid] = last
        return res

    def advance_playbooks(self, T: int) -> dict:
        """Open playbooks (daemon/playbook.py): one advance per playbook per fresh pass (sends for at
        most one step). One bad playbook never stops the others."""
        res = {}
        for pid in playbook.playbook_ids(self.conn):
            try:
                r = playbook.advance(self.conn, pid, T, client=self.client, writer="daemon", catalog=self.catalog)
                p = r.get("proposal") or {}
                res[pid] = {"step": p.get("step"), "kind": p.get("kind"), "why": p.get("why"),
                            "sent": r.get("sent"), "skipped": r.get("skipped")}
            except Exception as e:  # noqa: BLE001
                if not self.conn.autocommit:
                    self.conn.rollback()
                res[pid] = {"kind": "error", "why": repr(e)[:200]}
                self.human("incident", f"playbook {pid}: advance error {e!r}"[:180],
                           f"pberr:{pid}:{type(e).__name__}", {"playbook": pid}, T)
        return res

    def heartbeat(self, line: dict) -> None:
        self.conn.execute("""INSERT INTO meta (key, value) VALUES ('daemon_status', %s)
                             ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                          (Jsonb(json.loads(json.dumps(line, default=str))),))
        if not self.conn.autocommit:
            self.conn.commit()

    # ------------------------------------------------------------ one pass

    def pass_once(self) -> dict:
        c = self.conn
        w = handover.writer(c)
        if w != "daemon":
            return {"exit": EXIT_OK, "why": f"meta writer={w!r}: handed back"}
        if not _sb()._holds_lock(c):
            if not self._take_lock():
                return {"exit": EXIT_LOCK, "why": "writer lock not held and cannot be re-taken"}
        out = {"synced": False, "fresh": False}
        now = self.clock()
        if now >= self.next_sync:
            self.next_sync = now + self.sync_every * self.tick_s
            out["synced"] = True
            try:
                res = self.sync(c) if self.sync else {}
                out["sync"] = res
                self.sync_fail = 0
                mv = (res or {}).get("epoch_moved")
                if mv:
                    self.human("incident", f"stream epoch {mv.get('from')} -> {mv.get('to')}: cursor moved; "
                               "batches sent in the old epoch reconcile by hand", f"epoch:{mv.get('to')}", mv)
            except Exception as e:  # noqa: BLE001
                out["sync_error"] = repr(e)[:200]
                self.sync_fail += 1
                if self.sync_fail == 3:
                    self.human("incident", "daemon: feed check failing 3x in a row (no new data, no actions)",
                               f"syncfail:{int(time.time() // 600)}", {"error": out["sync_error"]})
            pt, _ = m1.latest_packet(c, "telemetry_pulse")
            if "sync_error" not in out and pt is not None and (self.last_pulse_tick is None or pt > self.last_pulse_tick):
                out["fresh"] = True
                self.stale = 0
                self.last_pulse_tick = pt
            else:
                self.stale += 1
                if self.stale == self.stale_alert:
                    self.human("incident", f"daemon: feed stale, no new telemetry_pulse for {self.stale} syncs "
                               f"(last tick {pt}); daemon sends nothing until it moves", f"stale:{pt}", {"tick": pt})
        T = _sb().stream_position(c)[2]
        out["T"] = T
        out["m2"] = m2.tick(c, T, writer="daemon", client=self.client)
        if out["fresh"]:
            out["cash"] = safeguards.refresh_cash(c)
            since = self.event_since if self.event_since is not None else T - 16
            findings = guard.scan(c, caps=self.caps, event_since_tick=since)
            self.event_since = max(0, T - 2)
            plans = guard.act(c, findings, live=True, tick=T, writer="daemon", client=self.client)
            out["guard"] = {"findings": len(findings),
                            "rebinds": [p["rebind"]["assembly_id"] for p in plans
                                        if isinstance(p.get("rebind"), dict)
                                        and (p.get("m2") or {}).get("state") not in (None, "REFUSED", "LOCKED")
                                        and not (p.get("m2") or {}).get("existing")]}
            out["tasks"] = self.advance_tasks(T)
            out["playbooks"] = self.advance_playbooks(T)
        if out["synced"]:
            self.status_line(out)
        return out

    def status_line(self, out: dict) -> None:
        c, T = self.conn, out.get("T")
        st = budget.status(c, T) if budget.get_row(c) else {}
        nopen = c.execute("SELECT count(*) FROM action_batches WHERE state = ANY(%s)",
                          (list(handover.OPEN),)).fetchone()[0]
        try:
            ext = safeguards.hour_external(c, T or 0)
        except Exception:  # noqa: BLE001
            ext = None
        g = out.get("guard") or {}
        tasks = {k: f"{(v or {}).get('step')}/{(v or {}).get('kind')}"
                 for k, v in {**(out.get("tasks") or {}), **(out.get("playbooks") or {})}.items()}
        line = {"at": time.strftime("%H:%M:%S"), "T": T, "fresh": out["fresh"],
                "sync_new": (out.get("sync") or {}).get("new_rows"), "sync_error": out.get("sync_error"),
                "cash": (st.get("row") or {}).get("cash_usd"), "cash_tick": (st.get("row") or {}).get("cash_tick"),
                "open_usd": st.get("open_usd"), "hour_usd": st.get("hour_usd"), "ext_hour_usd": ext,
                "batches_open": nopen, "findings": g.get("findings"), "rebinds": g.get("rebinds"), "tasks": tasks,
                "stale_syncs": self.stale}
        self.last_status = line
        self.heartbeat(line)
        cash = f"{line['cash']:,.0f}" if line["cash"] is not None else "?"
        self.log(f"[live {line['at']}] T={T} {'fresh' if out['fresh'] else 'STALE' if self.stale else 'nosync'} "
                 f"sync+{line['sync_new']}{' ERR' if line['sync_error'] else ''} cash={cash}@{line['cash_tick']} "
                 f"open${line['open_usd'] or 0:,.0f} hour${line['hour_usd'] or 0:,.0f} ext${ext or 0:,.0f} "
                 f"batches_open={nopen} guard={g.get('findings', '-')}f/{len(g.get('rebinds') or [])}rb "
                 f"tasks={tasks or '-'}")

    # ------------------------------------------------------------ loop

    def run(self, max_passes: int | None = None) -> int:
        rc = self.start()
        if rc is not None:
            return rc
        try:
            return self.loop(max_passes)
        finally:
            self.stop()

    def loop(self, max_passes: int | None = None) -> int:
        """Passes until hand-back / lock loss / max_passes. Caller owns start() and stop()."""
        n = 0
        while max_passes is None or n < max_passes:
            t0 = self.clock()
            try:
                out = self.pass_once()
                self.errors = 0
            except (psycopg.OperationalError, psycopg.InterfaceError) as e:
                self.log(f"[live] DB error: {e!r}"[:200])
                rc = self._reconnect()
                if rc is not None:
                    return rc
                n += 1
                continue
            except Exception as e:  # noqa: BLE001  keep running; the pass is idempotent
                self.errors += 1
                self.log(f"[live] pass error #{self.errors}: {e!r}"[:300])
                try:
                    if not self.conn.autocommit:
                        self.conn.rollback()
                    if self.errors == 20:
                        self.human("incident", f"daemon: 20 failing passes in a row: {e!r}"[:180],
                                   f"errors:{int(time.time() // 600)}")
                except Exception:  # noqa: BLE001
                    pass
                out = {}
            if "exit" in out:
                self.log(f"[live] stopping: {out['why']}")
                return out["exit"]
            n += 1
            self.sleep(max(0.0, self.tick_s - (self.clock() - t0)))
        return EXIT_OK


def main_live(argv_ns) -> int:
    """Real wiring (MagicalS): local ledger connection, LocalFeed (local ingest; no Azure), real client (only send_batch uses it)."""
    from daemon import env, sync as dsync
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from ground import common as gcommon
    client = gcommon.make_client(source="daemon")
    lv = Live(lambda: env.connect(autocommit=True), client=client, sync=dsync.LocalFeed(),
              sync_every_ticks=argv_ns.sync_every)
    return lv.run(max_passes=argv_ns.max_passes)
