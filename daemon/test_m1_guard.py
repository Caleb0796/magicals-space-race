"""Offline test: M1 launch task through ground/send_batch.py (fake client, fake stream packets),
CONTRACT 11:40 autonomy rules (launch gate, BIND_AUTONOMY -> AUTONOMY_VERIFY -> ACTIVE) and the guard.
Throwaway schema on local PG, dropped at the end. No live HTTP.
    .venv/bin/python daemon/test_m1_guard.py
"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from daemon import budget, env, guard, m1, m2, stand, testkit  # noqa: E402
from daemon import config  # noqa: E402
# Fixtures are SZX live receipts at Hanle; pin config to them so the team config (Esrange) does not matter.
config.HOME, config.DESTINATION, config.AZIMUTH_DEG = "earth_ladakh", "leo_return", 132.5
config.ROUTE["launch_origin_for_destination"] = {k: v for k, v in config.ROUTE.get("launch_origin_for_destination", {}).items() if k != "leo_return"}  # fixture launches leo_return from Hanle

SCHEMA = f"daemon_m_{os.getpid()}"
LOCK = random.randint(10**9, 2 * 10**9)
ASM = "asm-37114"
SRC = "def step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 90}\n"
n_ok = 0
seq = [1000]
CONNS = []


def check(name, cond, detail=""):
    global n_ok
    if not cond:
        raise AssertionError(f"FAIL {name} {detail}")
    n_ok += 1
    print(f"ok  {name}")


class FakeClient:
    def __init__(self):
        self.sent = []

    def submit_actions(self, actions, idempotency_key=None):
        self.sent.append((idempotency_key, actions))
        return {"ok": True, "queued": 1, "deduplicated": False}


def pkt(c, kind, tick, data):
    seq[0] += 1
    c.execute("""INSERT INTO stream_packets (stream_epoch, local_recovery, seq, company_id, tick, kind, packet, source)
                 VALUES (1, 0, %s, 'co-test', %s, %s, %s, 'test')""",
              (seq[0], tick, kind, Jsonb({"seq": seq[0], "tick": tick, "kind": kind, "data": data})))
    c.commit()


def pulse(c, tick, node="earth_ladakh", bus=296.0, batt=60.0, fault=False, clearance="clear"):
    pkt(c, "telemetry_pulse", tick, {"tick": tick, "cash": 3_600_000.0, "home_weather": {"clearance": clearance,
        "next_clear_eta_ticks": 0}, "assemblies": [{"assembly_id": ASM, "label": "szx-lifter-2", "node_id": node,
        "in_transit": False, "bus_temp_k": bus, "battery_kwh": batt, "has_fault": fault, "health": 1.0}]})


def receipt_for_last(c, client, tick, ok=True, created_id=None):
    key, acts = client.sent[-1]       # live receipt text shapes (send_batch matches kind + key fields)
    pkt(c, "action_receipt", tick, {"ok": ok, "summary": testkit.fake_summary(acts[0], created_id),
                                     "created_id": created_id, "tick": tick})


def setup():
    with psycopg.connect(env.get("PG_DSN"), autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {SCHEMA}")
    c = psycopg.connect(env.get("PG_DSN"), autocommit=False, options=f"-c search_path={SCHEMA}")
    c.execute((HERE.parent / "ground" / "schema.sql").read_text())
    c.execute((HERE / "schema_daemon.sql").read_text())
    c.execute("UPDATE meta SET value = %s WHERE key = 'writer_lock'", (Jsonb({"lock_id": LOCK}),))
    c.execute("""INSERT INTO meta (key, value) VALUES ('writer', '{"writer": "daemon"}'),
                 ('allowed_kinds', %s), ('default_fdir_program', '{"program_id": "edge-500"}')""",
              (Jsonb({"kinds": ["spot_trade", "refuel_assembly", "upload_flight_software", "bind_flight_software",
                                "launch_transit", "bind_site_autonomy"]}),))
    c.execute("INSERT INTO stream_cursor (company_id, stream_epoch, local_recovery, last_seq) VALUES ('co-test', 1, 0, 0)")
    c.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
    c.commit()
    CONNS.append(c)
    budget.ensure_row(c, hourly_cap_usd=1_000_000)
    budget.note_cash(c, 3_600_000, 699)
    return c


def drive(c, client, task, tick, until, created=None, max_steps=40):
    """advance; when an action was sent, deliver an ok receipt next tick and run M2's tick."""
    created = created or {}
    for _ in range(max_steps):
        cur = m1.current(c, task)["step"]
        if cur == until:
            return tick
        out = m1.advance(c, task, tick=tick, client=client)
        p = out["proposal"]
        if p["kind"] == "action":
            st = out["m2"]["state"]
            assert st == "QUEUED", out
            tick += 1
            receipt_for_last(c, client, tick, created_id=created.get(p["action"]["kind"]))
            m2.tick(c, tick, client=client)
        elif p["kind"] == "transition":
            continue
        else:
            return tick
        tick += 1
    return tick


def run():
    testkit.block_live_http()
    c = setup()
    cl = FakeClient()
    pulse(c, 700)
    m1.create(c, "L2", program_name="ascent_v1", program_source=SRC, assembly_id=ASM, tick=700)
    t = drive(c, cl, "L2", 700, "QUALIFIED")
    p = m1.plan_next(c, "L2", t)
    check("BUILT waits for M11 qualification", m1.current(c, "L2")["step"] == "BUILT" and p.kind == "wait", p.brief())
    body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "script": SRC, "spaceport_id": "earth_ladakh",
            "launch_azimuth_deg": 132.5, "payload_mass_t": 0.0}
    for rq, seed in (("n", None), ("s1", 11), ("s2", 22)):
        b = dict(body, **({"dispersion_seed": seed} if seed else {}))
        c.execute("INSERT INTO stand_requests (req_id, stand, body, body_sha256, state) VALUES (%s,'flight',%s,'x','PASSED')",
                  (rq, Jsonb(b)))
    c.commit()
    t = drive(c, cl, "L2", t, "PROPELLANT_READY")
    kinds = [a[0]["kind"] for _, a in cl.sent]
    check("QUALIFIED -> 3 spot_trade buys, one at a time, then PROPELLANT_READY",
          kinds == ["spot_trade"] * 3 and m1.current(c, "L2")["step"] == "PROPELLANT_READY", kinds)
    res = c.execute("SELECT count(*), count(charge_tick) FROM budget_reservations WHERE key LIKE 'm2:L2:buy:%'").fetchone()
    c.commit()
    check("each buy reserved via budget and charged at its receipt tick", res == (3, 3), res)
    t = drive(c, cl, "L2", t, "SOFTWARE_BOUND", created={"upload_flight_software": "gnc-90001"})
    acts = [a[0] for _, a in cl.sent[3:]]
    check("refuel -> upload -> bind with upload created_id",
          [a["kind"] for a in acts] == ["refuel_assembly", "upload_flight_software", "bind_flight_software"]
          and acts[2]["program_id"] == "gnc-90001", acts)
    t = drive(c, cl, "L2", t, "LAUNCH_SENT")
    p = m1.plan_next(c, "L2", t)
    check("launch refused without edge-* autonomy program", p.kind == "problem" and "edge-" in p.why, p.why)
    m1.record_autonomy(c, "L2", "edge-500", tick=t)
    p = m1.plan_next(c, "L2", t)
    check("launch refused without PASSED kessler_debris stand", p.kind == "problem" and "kessler" in p.why, p.why)
    c.execute("""INSERT INTO stand_requests (req_id, stand, body, body_sha256, state)
                 VALUES ('k1','autonomy','{"program_id":"edge-500","scenario":"kessler_debris"}','x','PASSED')""")
    c.commit()
    p = m1.plan_next(c, "L2", t)
    check("then captain approval required for the real launch", p.kind == "approval", p.brief())
    stand.record_approval(c, "L2:launch", tick=t)
    n_before = len(cl.sent)
    t = drive(c, cl, "L2", t, "LAUNCH_SENT")
    la = cl.sent[-1][1][0]
    check("launch_transit sent once with explicit azimuth",
          len(cl.sent) == n_before + 1 and la["kind"] == "launch_transit" and la["launch_azimuth_deg"] == 132.5, la)
    p = m1.plan_next(c, "L2", t)
    check("no playback yet = wait, not failure", p.kind == "wait", p.brief())
    pkt(c, "flight_playback", t + 1, {"assembly_id": ASM, "phase": "ascent", "outcome": "success", "id": "flt-1"})
    t = drive(c, cl, "L2", t + 1, "AUTONOMY_VERIFY")
    steps = [r["step"] for r in m1.history(c, "L2")]
    check("ORBITED is never DONE: -> BIND_AUTONOMY -> AUTONOMY_VERIFY",
          "DONE" not in steps and steps[-3:] == ["ORBITED", "BIND_AUTONOMY", "AUTONOMY_VERIFY"], steps[-5:])
    b = cl.sent[-1][1][0]
    check("bind_site_autonomy uses the task's edge program", b == {"kind": "bind_site_autonomy", "assembly_id": ASM,
                                                                     "program_id": "edge-500"}, b)
    p = m1.plan_next(c, "L2", t)
    check("verify waits for a pulse after the bind", p.kind == "wait", p.brief())
    pulse(c, t + 1, node="leo_return", bus=300.0, batt=58.0)
    t = drive(c, cl, "L2", t + 1, "ACTIVE")
    check("healthy pulse within 4 ticks -> ACTIVE", m1.current(c, "L2")["step"] == "ACTIVE")

    # ---- guard
    f = guard.scan(c, event_since_tick=t)
    check("guard quiet: bound program known from bind receipt, pulse healthy", f == [], [x.key for x in f])
    pulse(c, t + 2, node="leo_return", bus=360.0, batt=5.0, fault=True)
    pkt(c, "event", t + 2, {"category": "impact", "severity": "warning",
                            "message": f"Hypervelocity debris strike at leo_return: Lifter ({ASM}) hit"})
    f = guard.scan(c, event_since_tick=t + 1)
    check("guard fires: bus_hot, battery_low, has_fault, event", sorted({x.reason for x in f}) ==
          ["battery_low", "bus_hot", "event", "has_fault"], [x.key for x in f])
    hr0 = c.execute("SELECT count(*) FROM human_requests").fetchone()[0]
    sent0 = len(cl.sent)
    plans = guard.act(c, f, live=False, tick=t + 2)
    hr1 = c.execute("SELECT count(*) FROM human_requests").fetchone()[0]
    c.commit()
    check("shadow act writes nothing and sends nothing", hr1 == hr0 and len(cl.sent) == sent0 and plans, plans)
    guard.act(c, f, live=True, tick=t + 2, client=cl)
    guard.act(c, guard.scan(c, event_since_tick=t + 1), live=True, tick=t + 3, client=cl)
    hr2 = c.execute("SELECT count(*) FROM human_requests WHERE kind='problem' AND body ? 'guard_key'").fetchone()[0]
    c.commit()
    rb = [a[0] for _, a in cl.sent[sent0:]]
    check("live: one problem row per finding (deduped); approved program already bound -> no re-bind",
          hr2 == 4 and rb == [] and all("already bound" in str(p["rebind"]) or "no approved" in str(p["rebind"])
                                        for p in plans if p["rebind"]), (hr2, rb, plans))
    # history replay shape: rocket in orbit, never bound
    c.execute("TRUNCATE action_batches")
    c.execute("DELETE FROM stream_packets WHERE kind = 'action_receipt'")
    c.commit()
    f = guard.scan(c, event_since_tick=t + 10)
    check("no bind evidence at an orbital node -> no_autonomy_program", any(x.reason == "no_autonomy_program" for x in f))
    c.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
    c.commit()
    c.close()


def main():
    try:
        run()
    finally:
        for c in CONNS:
            c.close()
        with psycopg.connect(env.get("PG_DSN"), autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    print(f"ALL OK ({n_ok} checks), schema {SCHEMA} dropped")


if __name__ == "__main__":
    main()
