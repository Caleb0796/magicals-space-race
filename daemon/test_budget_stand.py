"""Offline test for daemon/budget.py + daemon/stand.py (A6, A7). No live HTTP: httpx.MockTransport.

Runs in a throwaway schema on the local PG (PG_DSN), never touches match rows, drops it at the end.
    .venv/bin/python daemon/test_budget_stand.py
"""
from __future__ import annotations

import os
import random
import sys
import threading
from pathlib import Path

import httpx
import psycopg

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from daemon import budget, env, stand  # noqa: E402

SCHEMA = f"daemon_t_{os.getpid()}"
LOCK = random.randint(10**9, 2 * 10**9)          # never the real writer lock number
DSN = env.get("PG_DSN")
FAKE = {"base_url": "http://fake.invalid", "token": "test-token"}
ok_count = 0


def conn(autocommit=True):
    return psycopg.connect(DSN, autocommit=autocommit, options=f"-c search_path={SCHEMA}")


def check(name, cond, detail=""):
    global ok_count
    if not cond:
        raise AssertionError(f"FAIL {name} {detail}")
    ok_count += 1
    print(f"ok  {name}")


def reset(c):
    c.execute("TRUNCATE stand_requests, budget_reservations, fsm, human_requests RESTART IDENTITY CASCADE")
    c.execute("DELETE FROM meta WHERE key IN ('budget', 'writer')")


class Fake:
    """MockTransport handler with a physical call counter."""
    def __init__(self, fn):
        self.calls = 0
        self.fn = fn

    def __call__(self, request):
        self.calls += 1
        return self.fn(request)

    def transport(self):
        return httpx.MockTransport(self)


ASCENT = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "script": "def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 90}\n",
          "spaceport_id": "earth_ladakh", "launch_azimuth_deg": 132.5, "payload_mass_t": 0}


def setup():
    with conn() as c:
        c.execute(f"CREATE SCHEMA {SCHEMA}")
    with conn() as c:
        c.execute((HERE.parent / "ground" / "schema.sql").read_text())
        c.execute((HERE / "schema_daemon.sql").read_text())
        c.execute("UPDATE meta SET value = %s WHERE key = 'writer_lock'",
                  (psycopg.types.json.Jsonb({"lock_id": LOCK}),))


def budget_tests():
    c = conn()
    reset(c)
    check("A6 no budget row refuses", budget.reserve(c, "k0", 10, "action", tick=200) == "no_budget_row")
    budget.ensure_row(c)
    check("A6 no cash evidence refuses", budget.reserve(c, "k0", 10, "action", tick=200) == "no_cash_evidence")
    budget.note_cash(c, 550_000, 200)
    check("A6 hourly cap unset refuses", budget.reserve(c, "k0", 10, "action") == "hourly_cap_unset")
    budget.set_params(c, hourly_cap_usd=1_000_000)
    r = budget.reserve(c, "k1", 100_000, "action")
    check("A6 550k cash rejects 100k order", isinstance(r, str) and r.startswith("below_floor"), r)
    check("A6 missing quote refused (not 0)", budget.reserve(c, "k2", None, "action") == "no_quote")
    check("A6 NaN quote refused", budget.reserve(c, "k2", float("nan"), "action") == "no_quote")
    budget.set_params(c, hourly_cap_usd=0)
    r = budget.reserve(c, "k3", 1, "action")
    check("A6 cap 0 means cannot spend", isinstance(r, str) and r.startswith("hourly_cap"), r)
    budget.set_params(c, hourly_cap_usd=1_000_000)
    check("note_cash ignores older tick", budget.note_cash(c, 9_999_999, 150) is False)

    # two connections, each affordable alone, together not: exactly one granted
    budget.note_cash(c, 1_100_000, 201)
    barrier, res = threading.Barrier(2), []

    def worker(k):
        cc = conn()
        barrier.wait()
        res.append(budget.reserve(cc, k, 400_000, "action"))
        cc.close()
    ts = [threading.Thread(target=worker, args=(f"race{i}",)) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    granted = [x for x in res if isinstance(x, int)]
    check("A6 two connections race: exactly 1 granted", len(granted) == 1, res)
    a = granted[0]
    check("A6 same key returns same reservation",
          budget.reserve(c, [k for k in ("race0", "race1")
                             if c.execute("select id from budget_reservations where key=%s", (k,)).fetchone()][0],
                         400_000, "action") == a)
    # A's charge receipt arrives first, balance packet later: B still refused
    budget.record_charge(c, a, 205)
    r = budget.reserve(c, "B", 400_000, "action", tick=205)
    check("A6 receipt before balance: B refused", isinstance(r, str) and r.startswith("below_floor"), r)
    budget.note_cash(c, 700_000, 205)
    check("settle waits when cash tick == charge tick", budget.settle(c, a)["settled"] is False)
    budget.note_cash(c, 700_000, 206)
    check("settle once cash tick > charge tick", budget.settle(c, a)["settled"] is True)
    check("settle only once", budget.settle(c, a)["reason"] == "already_closed")
    r = budget.reserve(c, "B", 400_000, "action", tick=206)
    check("A6 after settle B still refused (money really spent)", isinstance(r, str), r)
    st = budget.status(c, 206)
    check("settled still counts in rolling hour", st["hour_usd"] == 400_000, st)

    # stand fund: 30k ordinary purchase leaves it whole; 29,000 used -> 2,000 refused, 750 allowed
    reset(c)
    budget.ensure_row(c, hourly_cap_usd=10_000_000)
    budget.note_cash(c, 5_000_000, 300)
    check("30k purchase ok", isinstance(budget.reserve(c, "buy30k", 30_000, "action"), int))
    check("A6 30k purchase leaves stand fund whole", budget.status(c)["stand_usd"] == 0)
    sid = budget.reserve(c, "stand-past", 29_000, "flight_stand")
    budget.record_charge(c, sid, 300, 29_000)
    budget.note_cash(c, 4_970_000, 301)
    budget.settle(c, sid)
    r = budget.reserve(c, "s2000", 2000, "flight_stand")
    check("A6 stand fund 29,000 used: 2,000 refused", isinstance(r, str) and r.startswith("stand_fund"), r)
    check("A6 stand fund 29,000 used: 750 allowed", isinstance(budget.reserve(c, "s750", 750, "site_stand"), int))
    rel = budget.reserve(c, "rel", 10, "action")
    budget.release(c, rel, "explicit 400")
    check("released key cannot be reused", budget.reserve(c, "rel", 10, "action").startswith("key_released"))
    ns = budget.reserve(c, "notsent", 10, "action")
    budget.release(c, ns, "not sent: LOCKED")
    check("provably-not-sent key can be held again (same id, open)",
          budget.reserve(c, "notsent", 10, "action") == ns
          and c.execute("select status from budget_reservations where id=%s", (ns,)).fetchone() == ("open",))

    # endgame default sell_repay_only: buys refused inside window (window from tick_ms)
    budget.set_params(c, tick_ms=1607)
    start, _ = budget.endgame_window(budget.get_row(c))
    check("endgame window from tick_ms (1.607 s -> 2241 ticks)", 10080 - start == 2241, start)
    r = budget.reserve(c, "late", 10, "action", tick=start)
    check("A11 sell_repay_only refuses buys in window", r == "endgame_sell_repay_only", r)
    c.close()


def ok200(request):
    return httpx.Response(200, json={"outcome": "orbit_achieved", "achieved_apoapsis_m": 6.6e6,
                                     "achieved_periapsis_m": 6.55e6, "peak_q_pa": 17000, "fee_charged_usd": 2000})


def stand_tests():
    c = conn()
    reset(c)
    budget.ensure_row(c, hourly_cap_usd=1_000_000)
    budget.note_cash(c, 3_990_000, 400)
    c.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
    f = Fake(ok200)
    r = stand.send(c, "s-nom-1", ASCENT, http_transport=f.transport(), **FAKE)
    check("A2 no meta writer row: refused", r["refused"] == "writer_meta_missing" and f.calls == 0, r)
    c.execute("""INSERT INTO meta (key, value) VALUES ('writer', '{"writer": "manual"}')""")
    r = stand.send(c, "s-nom-1", ASCENT, http_transport=f.transport(), **FAKE)
    check("A7 no approval row: refused, 0 HTTP", r["refused"] == "no_approval_row" and f.calls == 0, r)
    bad = dict(ASCENT)
    del bad["launch_azimuth_deg"]
    stand.record_approval(c, "s-bad", tick=400)
    r = stand.send(c, "s-bad", bad, http_transport=f.transport(), **FAKE)
    check("ascent without explicit azimuth refused", r["refused"] == "ascent_needs_explicit_launch_azimuth_deg", r)
    r = stand.send(c, "s-bad", dict(ASCENT, foo=1), http_transport=f.transport(), **FAKE)
    check("unknown body field refused locally", (r["refused"] or "").startswith("unknown_fields"), r)

    stand.record_approval(c, "s-nom-1", tick=400)
    other = conn()
    r = stand.send(other, "s-nom-1", ASCENT, http_transport=f.transport(), **FAKE)
    check("A2 connection without writer lock refused", (r["refused"] or "").startswith("writer_lock_not_held"), r)
    other.close()
    c.execute("""UPDATE meta SET value = '{"writer": "daemon"}' WHERE key = 'writer'""")
    r = stand.send(c, "s-nom-1", ASCENT, http_transport=f.transport(), **FAKE)
    check("writer mode mismatch refused", (r["refused"] or "").startswith("writer_mode_mismatch"), r)
    c.execute("""UPDATE meta SET value = '{"writer": "manual"}' WHERE key = 'writer'""")

    r = stand.send(c, "s-nom-1", ASCENT, http_transport=f.transport(), **FAKE)
    check("A7 approved nominal: PASSED, 1 HTTP", r["state"] == "PASSED" and f.calls == 1, r)
    rid = r["reservation_id"]
    r2 = stand.send(c, "s-nom-1", ASCENT, http_transport=f.transport(), **FAKE)
    check("A7 same req_id never resent", r2["refused"] == "already_sent_never_resend" and f.calls == 1, r2)
    res = c.execute("select status, charge_tick, fee_charged_usd from budget_reservations where id=%s", (rid,)).fetchone()
    check("200 records charge, reservation stays open until newer cash", res[0] == "open" and res[1] == 400 and float(res[2]) == 2000, res)
    budget.note_cash(c, 3_988_000, 401)
    check("settle after newer whoami", budget.settle(c, rid)["settled"])
    steps = c.execute("select step, kind from fsm where task_id='s-nom-1' order by version").fetchall()
    check("fsm rows kind=stand SENT then PASSED", steps == [("SENT", "stand"), ("PASSED", "stand")], steps)

    # lost response: physical send once, UNKNOWN, reservation kept, never resent
    def timeout(request):
        raise httpx.ReadTimeout("lost", request=request)
    f2 = Fake(timeout)
    stand.record_approval(c, "s-seed-7", tick=401)
    seed7 = dict(ASCENT, dispersion_seed=7)
    r = stand.send(c, "s-seed-7", seed7, http_transport=f2.transport(), **FAKE)
    res = c.execute("select status, charge_tick from budget_reservations where id=%s", (r["reservation_id"],)).fetchone()
    check("A7 lost response: UNKNOWN, reservation kept", r["state"] == "UNKNOWN" and res == ("open", None), (r, res))
    r = stand.send(c, "s-seed-7", seed7, http_transport=f2.transport(), **FAKE)
    check("A7 lost response: no resend even if cash unchanged", r["refused"] == "already_sent_never_resend" and f2.calls == 1)

    cases = [
        ("s-400", httpx.Response(400, json={"error": "compile_error", "field": "script", "line": 3}), "REJECTED", "released"),
        ("s-402", httpx.Response(402, json={"error": "payment_required"}), "NO_CASH", "released"),
        ("s-429", httpx.Response(429, json={"error": "rate_limited", "retry_after_ticks": 3}), "WAIT", "released"),
        ("s-503g", httpx.Response(503, json={"error": "worker_unavailable"}), "REFUNDED", "released"),
        ("s-503x", httpx.Response(503, text="<html>bad gateway</html>"), "UNKNOWN", "open"),
        ("s-fail", httpx.Response(200, json={"outcome": "script_error", "fee_charged_usd": 2000}), "FAILED", "open"),
        ("s-nooc", httpx.Response(200, json={"fee_charged_usd": 2000}), "UNKNOWN", "open"),
        ("s-live", httpx.Response(200, json={"outcome": "success", "phase": "ascent", "fee_charged_usd": 2000}), "PASSED", "open"),
    ]
    for i, (rq, resp, want, money) in enumerate(cases):
        stand.record_approval(c, rq, tick=402)
        fx = Fake(lambda request, resp=resp: resp)
        r = stand.send(c, rq, dict(ASCENT, dispersion_seed=100 + i), tick=402 + i * 11,
                       http_transport=fx.transport(), **FAKE)
        st = c.execute("select status from budget_reservations where id=%s", (r["reservation_id"],)).fetchone()
        check(f"M11 {rq}: {want}, reservation {money}", r["state"] == want and st == (money,) and fx.calls == 1, (r, st))

    def conn_refused(request):
        raise httpx.ConnectError("refused", request=request)
    stand.record_approval(c, "s-noconn", tick=480)
    r = stand.send(c, "s-noconn", dict(ASCENT, dispersion_seed=999), tick=480,
                   http_transport=Fake(conn_refused).transport(), **FAKE)
    check("connect error = never sent: REFUNDED, released", r["state"] == "REFUNDED", r)

    # rejection row wins; autonomy body classified as site stand at 750
    c.execute("""INSERT INTO human_requests (kind, title, body, status, answer)
                 VALUES ('approval','x','{"req_id":"s-rej"}','answered','{"decision":"reject"}')""")
    stand.record_approval(c, "s-rej")
    r = stand.send(c, "s-rej", ASCENT, http_transport=Fake(ok200).transport(), **FAKE)
    check("captain rejection refuses", r["refused"] == "approval_rejected", r)
    stand.record_approval(c, "a-1", tick=490)
    fa = Fake(lambda request: httpx.Response(200, json={"ok": True, "survived": True, "final_health": 1.0, "scenario": "kessler_debris", "vm_fault": None, "fee_charged_usd": 750}))
    r = stand.send(c, "a-1", {"code": "def step_site(telem, mem):\n    return {}\n", "scenario": "lunar_night"},
                   tick=490, http_transport=fa.transport(), **FAKE)
    k = c.execute("select kind, usd from budget_reservations where id=%s", (r["reservation_id"],)).fetchone()
    check("autonomy stand: PASSED on survived, site_stand 750", r["state"] == "PASSED" and k[0] == "site_stand" and float(k[1]) == 750, (r, k))

    # concurrency: 2 in flight => third refused before any HTTP
    for q in ("q1", "q2"):
        c.execute("INSERT INTO stand_requests (req_id, stand, body, body_sha256, state, sent_tick) VALUES (%s,'flight','{}','x','SENT',495)", (q,))
    stand.record_approval(c, "q3", tick=495)
    fq = Fake(ok200)
    r = stand.send(c, "q3", dict(ASCENT, dispersion_seed=3), tick=495, http_transport=fq.transport(), **FAKE)
    check("Semaphore(2): third refused, 0 HTTP", (r["refused"] or "").startswith("quota_busy") and fq.calls == 0, r)
    c.execute("DELETE FROM stand_requests WHERE req_id IN ('q1', 'q2')")
    c.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
    c.close()

    # main's ground/common.connect() default is autocommit=False: must work once the conn is idle
    n = conn(autocommit=False)
    n.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
    n.commit()
    stand.record_approval(n, "s-nac", tick=600)
    fn = Fake(ok200)
    r = stand.send(n, "s-nac", dict(ASCENT, dispersion_seed=42), tick=600, http_transport=fn.transport(), **FAKE)
    check("non-autocommit idle connection works", r["state"] == "PASSED" and fn.calls == 1, r)
    n.execute("SELECT 1")
    try:
        budget.reserve(n, "x", 1, "action")
        check("open transaction refused", False)
    except budget.BudgetError:
        check("open transaction refused (no lock held across HTTP)", True)
    n.rollback()
    n.close()


def main():
    if not DSN:
        sys.exit("PG_DSN missing")
    setup()
    try:
        budget_tests()
        stand_tests()
    finally:
        with conn() as c:
            c.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
    print(f"ALL OK ({ok_count} checks), schema {SCHEMA} dropped")


if __name__ == "__main__":
    main()
