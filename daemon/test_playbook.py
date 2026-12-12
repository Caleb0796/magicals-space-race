"""Offline test of the playbook executor (daemon/playbook.py) + its live/shadow wiring. Throwaway schema,
fake client, receipts in the server's shapes; live HTTP blocked.
    .venv/bin/python daemon/test_playbook.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import functools  # noqa: E402

import httpx  # noqa: E402

from daemon import autogate, budget, config, m2, main as dmain, playbook as pbk, stand, testkit  # noqa: E402
from daemon.testkit import FakeClient, TestDB  # noqa: E402

check = testkit.Checks()
KINDS = ["spot_trade", "refuel_assembly", "upload_flight_software", "bind_flight_software", "launch_transit",
         "bind_site_autonomy", "register_blueprint", "build_assembly", "deploy_kit", "upload_site_autonomy",
         "transfer_cargo", "set_policy"]


def summary(a: dict, cid: str | None) -> str:
    k = a["kind"]
    if k == "register_blueprint":
        return f"registered blueprint '{a['name']}' ({cid})"
    if k == "build_assembly":
        return f"packed kit '{a['label']}' ({cid}) at {a['node_id']} for $101200"
    return testkit.fake_summary(a, cid)


def deliver(db, cl, tick, ok=True, cid=None, text=None, idx=-1):
    """Receipt for a sent action at `tick`, then M2 claims it."""
    _, acts = cl.sent[idx]
    db.receipt(tick, text or summary(acts[0], cid), ok=ok, created_id=cid)
    m2.tick(db.c, tick, client=cl, writer="daemon")


def nb(db, pid):
    return db.c.execute("SELECT count(*) FROM action_batches WHERE task_id = %s", (pid,)).fetchone()[0]


def run(tmp: Path):
    db = TestDB("pb", writer="daemon")
    others = []
    try:
        c = db.c
        kinds = (getattr(config, "ALLOWED_KINDS", {}) or {}).get("zero_g_route") or KINDS   # test schema only
        c.execute("UPDATE meta SET value = %s WHERE key = 'allowed_kinds'", (Jsonb({"kinds": kinds}),))
        db.budget(cash=3_000_000.0, tick=1000)
        db.take_lock()
        db.pulse(1000, [], clearance="clear")
        cl = FakeClient()

        # ---- 1. placeholder fill from captured created_id across steps
        pb = {"id": "zf", "steps": [
            {"id": "reg", "actions": [{"kind": "register_blueprint", "name": "zfab_bp1", "frame": "frame_orbital",
                                       "modules": ["shipyard_core"]}], "capture": {"bp": "created_id"}},
            {"id": "build", "actions": [{"kind": "build_assembly", "blueprint_id": "{{reg.bp}}",
                                         "node_id": "earth_esrange", "packed": True, "label": "zfab-1"}],
             "quote_usd": 101200, "gates": {"max_quote_usd": 120000}},
            {"id": "deploy", "actions": [{"kind": "deploy_kit", "kit_id": "{{build.created_id}}"}],
             "expect": {"ok": True, "summary_regex": r"^deployed kit"}},
            {"id": "bind", "actions": [{"kind": "bind_site_autonomy", "assembly_id": "{{deploy.0.created_id}}",
                                        "program_id": "edge-7"}]}]}
        pbk.create(c, pb, tick=1000)
        r = pbk.advance(c, "zf", 1000, client=cl)
        check("step 1 sent through M2 with the m2 idem key",
              [k for k, _ in cl.sent] == ["zf:reg:0:a1"] and r["sent"][0]["state"] == "QUEUED", r)
        r = pbk.advance(c, "zf", 1000, client=cl)
        check("no receipt yet -> wait, nothing re-sent", len(cl.sent) == 1 and r["proposal"]["kind"] == "wait", r)
        deliver(db, cl, 1001, cid="bp-9001")
        r = pbk.advance(c, "zf", 1002, client=cl)
        a = cl.sent[-1][1][0]
        check("receipt ok -> STEP_DONE + next step sent with {{reg.bp}} filled from created_id",
              a["kind"] == "build_assembly" and a["blueprint_id"] == "bp-9001" and len(cl.sent) == 2, (r, a))
        res = c.execute("SELECT usd FROM budget_reservations WHERE key = 'm2:zf:build:0:a1'").fetchone()
        check("paid step reserved its quote via budget", res and float(res[0]) == 101200.0, res)
        deliver(db, cl, 1003, cid="kit-77")
        pbk.advance(c, "zf", 1004, client=cl)
        deliver(db, cl, 1005, cid="asm-555")
        pbk.advance(c, "zf", 1006, client=cl)
        a = cl.sent[-1][1][0]
        check("{{deploy.0.created_id}} (per-action capture) fills the bind target",
              a == {"kind": "bind_site_autonomy", "assembly_id": "asm-555", "program_id": "edge-7"}, a)
        deliver(db, cl, 1007)
        r = pbk.advance(c, "zf", 1008, client=cl)
        check("all steps ok -> DONE, nothing more sent",
              pbk.current(c, "zf")["step"] == "DONE" and len(cl.sent) == 4, (r, pbk.current(c, "zf")))

        # ---- 2. gates
        cat = tmp / "catalog.json"

        def write_cat(risk):
            cat.write_text(json.dumps({"nodes": [{"id": "sso_polar", "node_id": None, "collision_risk_pct": risk}]}))
        write_cat(36.7)
        pbk.create(c, {"id": "gw", "steps": [{"id": "go", "actions": [
            {"kind": "set_policy", "assembly_id": "asm-2", "recipe": "zero_g_biopharma", "duty_cycle": 1.0}],
            "quote_usd": 0, "gates": {"weather_clear": True, "max_risk_pct_at": {"node": "sso_polar", "pct": 20},
                                      "not_before_tick": 1010}}]}, tick=1008)
        n0 = len(cl.sent)
        r = pbk.advance(c, "gw", 1009, client=cl, catalog_path=cat)
        check("not_before_tick blocks", len(cl.sent) == n0 and "not_before_tick" in r["proposal"]["why"], r)
        db.pulse(1010, [], clearance="caution")
        r = pbk.advance(c, "gw", 1010, client=cl, catalog_path=cat)
        check("weather caution blocks (wait, nothing sent)",
              len(cl.sent) == n0 and r["proposal"]["kind"] == "wait" and "weather" in r["proposal"]["why"], r)
        db.pulse(1011, [], clearance="clear")
        r = pbk.advance(c, "gw", 1011, client=cl, catalog_path=cat)
        check("risk 36.7% > 20% blocks", len(cl.sent) == n0 and "36.7% > 20" in r["proposal"]["why"], r)
        write_cat(10.0)
        old = time.time() - 300
        os.utime(cat, (old, old))
        r = pbk.advance(c, "gw", 1011, client=cl, catalog_path=cat)
        check("catalog file older than 120 s blocks (fail closed)",
              len(cl.sent) == n0 and "s old" in r["proposal"]["why"], r)
        os.utime(cat, None)
        r = pbk.advance(c, "gw", 1011, client=cl, catalog_path=cat)
        check("fresh catalog, risk 10% <= 20%, clear, tick ok -> sent",
              len(cl.sent) == n0 + 1 and cl.sent[-1][1][0]["kind"] == "set_policy", r)
        deliver(db, cl, 1012)
        pbk.advance(c, "gw", 1013, client=cl, catalog_path=cat)
        check("gated playbook done", pbk.current(c, "gw")["step"] == "DONE")

        # approval
        pbk.create(c, {"id": "ap", "steps": [{"id": "s1", "gates": {"approve": True}, "actions": [
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": 10.0}]}]})
        n0 = len(cl.sent)
        r = pbk.advance(c, "ap", 1013, client=cl)
        hid = r.get("approval_request_id")
        row = c.execute("SELECT kind, status, body->>'req_id' FROM human_requests WHERE id = %s", (hid,)).fetchone()
        check("approve gate: one approval human_requests row, nothing sent",
              len(cl.sent) == n0 and row == ("approval", "open", "pb:ap:s1"), (r, row))
        r = pbk.advance(c, "ap", 1014, client=cl)
        cnt = c.execute("SELECT count(*) FROM human_requests WHERE body->>'req_id' = 'pb:ap:s1'").fetchone()[0]
        check("approval pending: still nothing sent, no duplicate row",
              len(cl.sent) == n0 and cnt == 1 and r["proposal"]["kind"] == "approval", (r, cnt))
        check("CLI approve answers the row", pbk.approve(c, hid)["ok"])
        r = pbk.advance(c, "ap", 1015, client=cl)
        check("approved -> sent (spot buy quote from config.quote_spot)",
              len(cl.sent) == n0 + 1 and cl.sent[-1][0] == "ap:s1:0:a1", r)

        # ---- 3. failed receipt -> stop ; retry:1 -> one more attempt, then FAILED
        pbk.create(c, {"id": "fs", "steps": [
            {"id": "x", "actions": [{"kind": "set_policy", "assembly_id": "asm-3", "enabled": True}], "quote_usd": 0},
            {"id": "y", "actions": [{"kind": "deploy_kit", "kit_id": "k-1"}]}]})
        n0 = len(cl.sent)
        pbk.advance(c, "fs", 1016, client=cl)
        deliver(db, cl, 1017, ok=False, text="set_policy failed: no such recipe")
        r = pbk.advance(c, "fs", 1018, client=cl)
        hr = c.execute("SELECT count(*) FROM human_requests WHERE body->>'daemon_key' = 'pb:fs:x:failed'").fetchone()[0]
        check("failed receipt + on_fail stop -> FAILED, problem row, later steps never sent",
              pbk.current(c, "fs")["step"] == "FAILED" and len(cl.sent) == n0 + 1 and hr == 1, (r, hr))
        r = pbk.advance(c, "fs", 1019, client=cl)
        check("FAILED playbook stays put", len(cl.sent) == n0 + 1 and r["proposal"]["kind"] == "done", r)

        pbk.create(c, {"id": "rt", "steps": [{"id": "x", "on_fail": "retry:1", "quote_usd": 0, "actions": [
            {"kind": "set_policy", "assembly_id": "asm-4", "enabled": True}]}]})
        n0 = len(cl.sent)
        pbk.advance(c, "rt", 1020, client=cl)
        deliver(db, cl, 1021, ok=False, text="set_policy failed: busy")
        pbk.advance(c, "rt", 1022, client=cl)
        check("retry:1 -> second attempt with a new idem key", [k for k, _ in cl.sent[n0:]] == ["rt:x:0:a1", "rt:x:0:a2"],
              cl.sent[n0:])
        deliver(db, cl, 1023, ok=False, text="set_policy failed: busy")
        pbk.advance(c, "rt", 1024, client=cl)
        check("retries used up -> FAILED", pbk.current(c, "rt")["step"] == "FAILED" and len(cl.sent) == n0 + 2)

        # ---- 4. restart safety: new executor (new connection, lock moved) mid-run, no double send
        pbk.create(c, {"id": "rs", "steps": [
            {"id": "a", "actions": [{"kind": "deploy_kit", "kit_id": "k-9"}]},
            {"id": "b", "actions": [{"kind": "bind_site_autonomy", "assembly_id": "{{a.created_id}}",
                                     "program_id": "edge-8"}]}]})
        n0 = len(cl.sent)
        pbk.advance(c, "rs", 1025, client=cl)
        c.execute("SELECT pg_advisory_unlock(%s)", (db.lock,))
        c2 = db.connect()
        others.append(c2)
        db.take_lock(c2)
        cl2 = FakeClient()
        for t in (1025, 1026):
            r = pbk.advance(c2, "rs", t, client=cl2)
        check("new executor while step a's batch is open: waits, sends nothing",
              not cl2.sent and r["proposal"]["kind"] == "wait" and nb(db, "rs") == 1, r)
        db.receipt(1026, summary(cl.sent[-1][1][0], "asm-901"), created_id="asm-901")
        m2.tick(c2, 1026, client=cl2, writer="daemon")
        pbk.advance(c2, "rs", 1027, client=cl2)
        pbk.advance(c2, "rs", 1027, client=cl2)
        check("new executor finishes step a and sends step b exactly once (filled)",
              [k for k, _ in cl2.sent] == ["rs:b:0:a1"] and cl2.sent[0][1][0]["assembly_id"] == "asm-901"
              and len(cl.sent) == n0 + 1, cl2.sent)

        # ---- 4b. multi-action step: one send per advance, own-step ref, created_id from the summary
        pbk.create(c, {"id": "ma", "steps": [{"id": "s", "quote_usd": 5000, "actions": [
            {"kind": "deploy_kit", "kit_id": "kit-37327"},
            {"kind": "bind_site_autonomy", "assembly_id": "{{s.0.created_id}}", "program_id": "edge-37431"},
            {"kind": "set_policy", "assembly_id": "{{s.0.created_id}}", "recipe": "zero_g_biopharma"}]}]})
        cl3 = FakeClient()
        keys = []
        for t in (1030, 1032, 1034):
            pbk.advance(c2, "ma", t, client=cl3)
            keys.append([k for k, _ in cl3.sent])
            st = pbk.current(c, "ma")["step"]
            if t == 1030:
                db.receipt(t + 1, "deployed kit kit-37327 as 'compsat-129133-0' (asm-37466) at leo_return")
            else:
                db.receipt(t + 1, summary(cl3.sent[-1][1][0], None) if t == 1032 else "policy set on asm-37466")
            m2.tick(c2, t + 1, client=cl3, writer="daemon")
        check("multi-action step: actions 0,1,2 sent one per advance, STEP_DONE only after the last",
              keys == [["ma:s:0:a1"], ["ma:s:0:a1", "ma:s:1:a1"], ["ma:s:0:a1", "ma:s:1:a1", "ma:s:2:a1"]]
              and st == "LOADED", (keys, st))
        check("created_id null on the deploy receipt -> taken from '(asm-37466)' in the summary",
              cl3.sent[1][1][0]["assembly_id"] == "asm-37466" and cl3.sent[2][1][0]["assembly_id"] == "asm-37466",
              cl3.sent)
        pbk.advance(c2, "ma", 1036, client=cl3)
        res = c.execute("SELECT count(*) FROM budget_reservations WHERE key LIKE 'm2:ma:%'").fetchone()[0]
        check("multi-action done; scalar quote_usd not reserved on free kinds",
              pbk.current(c, "ma")["step"] == "DONE" and res == 0, (pbk.current(c, "ma"), res))
        _, miss = pbk.fill({"kind": "x", "a": "{{reg}}"}, {})
        check("malformed {{reg}} counts as unresolved", miss == ["{{reg}}"], miss)

        # ---- 5. writer != daemon -> nothing sent, nothing written
        pbk.create(c, {"id": "wr", "steps": [{"id": "a", "gates": {"approve": True},
                                               "actions": [{"kind": "deploy_kit", "kit_id": "k-10"}]}]})
        c.execute("UPDATE meta SET value = %s WHERE key = 'writer'", (Jsonb({"writer": "observer"}),))
        hr0 = c.execute("SELECT count(*) FROM human_requests").fetchone()[0]
        r = pbk.advance(c2, "wr", 1028, client=cl2)
        r2 = pbk.advance(c2, "rs", 1028, client=cl2)
        hr1 = c.execute("SELECT count(*) FROM human_requests").fetchone()[0]
        check("writer=observer: advance skipped, no send, no human_requests row, no batch",
              "skipped" in r and "skipped" in r2 and len(cl2.sent) == 1 and hr1 == hr0 and nb(db, "wr") == 0,
              (r, r2, hr0, hr1))
        sh = dmain.snapshot(c, {})
        check("shadow snapshot lists playbook briefs (plan_next) separately from M1 tasks",
              sh["playbooks"].get("wr", {}).get("kind") == "approval" and "wr" not in sh["tasks"]
              and sh["playbooks"]["zf"]["kind"] == "done", sh["playbooks"])
        c.execute("UPDATE meta SET value = %s WHERE key = 'writer'", (Jsonb({"writer": "daemon"}),))

        # ---- 6. cancel + import of the planners' stage file shape
        check("cancel -> CANCELLED, then nothing advances",
              pbk.cancel(c, "wr")["ok"] and pbk.advance(c2, "wr", 1029, client=cl2)["proposal"]["kind"] == "done"
              and nb(db, "wr") == 0)
        stages = {"stages": [{"stage": "C1", "actions": [{"kind": "deploy_kit", "kit_id": "zf-1"}]},
                             {"stage": "C2", "actions": [{"kind": "bind_site_autonomy",
                                                          "assembly_id": "<FAB_ASM_ID from deploy_kit receipt>",
                                                          "program_id": "edge-1"}]},
                             {"stage": "B", "actions": [{"kind": "launch_transit", "assembly_id": "a",
                                                         "destination_node": "sso_polar"}]}]}
        n = pbk.normalize(stages, "imp")
        g = [s["gates"] for s in n["steps"]]
        check("stages import: free steps ungated, launch gets approve+weather+risk(sso_polar 10%), <X from deploy_kit "
              "receipt> ref", g[0] == {} and g[1] == {} and g[2] == {"approve": True, "weather_clear": True,
              "max_risk_pct_at": {"node": "sso_polar", "pct": 10.0}}
              and n["steps"][1]["actions"][0]["assembly_id"] == "{{C1.0.created_id}}", n["steps"])
        n = pbk.normalize({"stages": [{"stage": "A2", "actions": [{"kind": "build_assembly", "blueprint_id": "b",
                                                                  "node_id": "earth_esrange", "packed": True}]}]}, "i2")
        check("stages import: costed step (build) gets approve", n["steps"][0]["gates"] == {"approve": True}, n)
        pbk.create(c, {"id": "nq", "steps": [{"id": "x", "actions": [{"kind": "spot_trade", "node_id": "earth_esrange",
                                                                     "commodity": "unobtainium", "delta_tonnes": 1}]}]})
        r = pbk.advance(c2, "nq", 1029, client=cl2)
        check("missing quote -> step blocked, nothing sent, no batch",
              r["proposal"]["kind"] == "blocked" and nb(db, "nq") == 0 and len(cl2.sent) == 1, r)
        real = Path(__file__).resolve().parent.parent / "research" / "zerog" / "actions_factory.json"
        if real.exists():
            n = pbk.normalize(json.loads(real.read_text()), "factory")
            check("planners' actions_factory.json normalizes", len(n["steps"]) >= 1, [s["id"] for s in n["steps"]])
        _, miss = pbk.fill({"kind": "x", "assembly_id": "<CARRIER_ASSEMBLY_ID>", "source": "if a < B and c > d"}, {})
        check("unresolved <PLACEHOLDER> outside code is refused; code text is not", miss == ["<CARRIER_ASSEMBLY_ID>"],
              miss)
    finally:
        for o in others:
            o.close()
        db.close()


# ---------------------------------------------------------------- hands-off gates (daemon/autogate.py)

class FakeStand:
    """httpx.MockTransport handler for the real stand.send: counts physical calls, never leaves the process."""
    def __init__(self, data):
        self.calls, self.data = 0, data

    def __call__(self, request):
        self.calls += 1
        return httpx.Response(200, json=self.data)

    def send(self):
        return functools.partial(stand.send, base_url="http://fake.invalid", token="test-token",
                                 http_transport=httpx.MockTransport(self))


def hrows(c, like):
    return c.execute("SELECT kind, status, title, body FROM human_requests WHERE body->>'req_id' LIKE %s "
                     "OR body->>'daemon_key' LIKE %s ORDER BY id", (like, like)).fetchall()


def run_auto(tmp: Path):
    db = TestDB("pba", writer="daemon")
    try:
        c = db.c
        kinds = list((getattr(config, "ALLOWED_KINDS", {}) or {}).get("zero_g_route") or KINDS)
        c.execute("UPDATE meta SET value = %s WHERE key = 'allowed_kinds'",
                  (Jsonb({"kinds": kinds + ["scrap_assembly"]}),))
        db.budget(cash=3_000_000.0, tick=1000)
        db.take_lock()
        db.pulse(1000, [testkit.asm("asm-l1", "lifter-1", "earth_esrange"),
                        testkit.asm("asm-l2", "lifter-2", "earth_esrange")], clearance="clear")
        cl = FakeClient()
        hist, macro = tmp / "risk_history.jsonl", tmp / "macro.json"
        pol = {"kind": "set_policy", "assembly_id": "asm-2", "recipe": "zero_g_biopharma", "duty_cycle": 1.0}

        # ---- A. sustained risk gate (logs/risk_history.jsonl shape)
        def write_hist(vals, age=0.0, ts_fmt=float):
            now = time.time()
            lines = [json.dumps({"ts": ts_fmt(now - age - 60 * (len(vals) - 1 - k)), "tick": 2000 + k,
                                 "risk": {"sso_polar": v, "leo": 99.0}}) for k, v in enumerate(vals)]
            hist.write_text("\n".join(lines) + "\n")
        pbk.create(c, {"id": "sr", "steps": [{"id": "go", "actions": [pol], "quote_usd": 0,
                                               "gates": {"max_risk_pct_sustained": {"node": "sso_polar", "pct": 10}}}]})
        kw = {"client": cl, "risk_history_path": hist, "macro_path": macro}
        n0 = len(cl.sent)
        r = pbk.advance(c, "sr", 1001, catalog_path=None, **kw)
        check("sustained: no history file -> wait (fail closed)",
              len(cl.sent) == n0 and r["proposal"]["kind"] == "wait" and "unreadable" in r["proposal"]["why"], r)
        write_hist([5.0] * 19)
        r = pbk.advance(c, "sr", 1001, **kw)
        check("sustained: 19 of 20 samples -> wait", len(cl.sent) == n0 and "19 of 20" in r["proposal"]["why"], r)
        write_hist([5.0] * 10 + [12.0] + [5.0] * 9)
        r = pbk.advance(c, "sr", 1001, **kw)
        check("sustained: one sample 12% > 10% among the last 20 -> wait",
              len(cl.sent) == n0 and "12.0% > 10" in r["proposal"]["why"], r)
        write_hist([5.0] * 20, age=200)
        r = pbk.advance(c, "sr", 1001, **kw)
        check("sustained: newest entry 200 s old (>= 150 s) -> wait",
              len(cl.sent) == n0 and "s old" in r["proposal"]["why"], r)
        write_hist([12.0] * 5 + [5.0] * 20)
        with open(hist, "a") as f:
            f.write('{"ts": ')                   # writer mid-append: half line ignored
        r = pbk.advance(c, "sr", 1001, **kw)
        check("sustained: last 20 fresh samples all <= 10% (older spike, half-written tail ignored) -> sent",
              len(cl.sent) == n0 + 1 and cl.sent[-1][1][0]["kind"] == "set_policy", r)
        check("sustained: ts as epoch ms and ISO-8601 parse; naive ISO fails closed",
              abs(autogate._ts(1.7e12) - 1.7e9) < 1 and autogate._ts("2026-12-12T20:00:00Z") is not None
              and autogate._ts("2026-12-12T20:00:00") is None)

        # ---- A2. macro price gate (ops/live/macro.json shape)
        def write_macro(price, age=0.0):
            macro.write_text(json.dumps({"tick": 2000, "macro_economy": {"sectors": {"beamed_energy": {
                "sector_id": "beamed_energy", "clearing_price_usd": price, "base_price_usd": 480.0}}}}))
            t = time.time() - age
            os.utime(macro, (t, t))
        pbk.create(c, {"id": "mp", "steps": [{"id": "go", "actions": [dict(pol, assembly_id="asm-3")], "quote_usd": 0,
                                               "gates": {"min_macro_price": {"sector": "beamed_energy", "usd": 350}}}]})
        n0 = len(cl.sent)
        write_macro(303.56)
        r = pbk.advance(c, "mp", 1002, **kw)
        check("macro: beamed_energy $303.56 < $350 -> wait",
              len(cl.sent) == n0 and "303.56 < $350" in r["proposal"]["why"], r)
        write_macro(400.0, age=200)
        r = pbk.advance(c, "mp", 1002, **kw)
        check("macro: file 200 s old -> wait (fail closed)", len(cl.sent) == n0 and "s old" in r["proposal"]["why"], r)
        write_macro(400.0)
        r = pbk.advance(c, "mp", 1002, **kw)
        check("macro: fresh file, $400 >= $350 -> sent", len(cl.sent) == n0 + 1, r)
        check("macro: unknown sector fails closed",
              "no clearing_price_usd" in (autogate.macro_price("orbital_compute", 1, macro) or ""))

        # ---- B. stand steps through the real stand.send (fake transport)
        body = {"blueprint_id": "{{reg.bp}}", "phase": "ascent", "script": "def step(t, m):\n    return {}\n",
                "launch_azimuth_deg": -14.9, "payload_mass_t": 0}
        ok_st = FakeStand({"outcome": "success", "fee_charged_usd": 2000.0, "tick": 1004})
        pbk.create(c, {"id": "st1", "steps": [
            {"id": "reg", "actions": [{"kind": "register_blueprint", "name": "st_bp", "frame": "frame_orbital",
                                       "modules": ["shipyard_core"]}], "capture": {"bp": "created_id"}},
            {"id": "qual", "stand": {"kind": "flight", "body": body}, "expect": {"passed": True}},
            {"id": "after", "actions": [dict(pol, assembly_id="asm-4")], "quote_usd": 0}]})
        kw_ok = dict(kw, stand_send=ok_st.send())
        n0 = len(cl.sent)
        pbk.advance(c, "st1", 1003, **kw_ok)
        deliver(db, cl, 1003, cid="bp-777")
        r = pbk.advance(c, "st1", 1004, **kw_ok)
        hr = hrows(c, "pb:st1:qual")
        check("stand step (not auto): implied approve gate -> approval row, no POST",
              ok_st.calls == 0 and r["proposal"]["kind"] == "approval" and hr and hr[0][0] == "approval", (r, hr))
        pbk.approve(c, r["approval_request_id"])
        r = pbk.advance(c, "st1", 1004, **kw_ok)
        row = stand.get(c, "pb:st1:qual")
        sr = c.execute("SELECT body FROM stand_requests WHERE req_id = 'pb:st1:qual'").fetchone()[0]
        check("approved stand: one POST via stand.send, PASSED, placeholder filled, STEP_DONE",
              ok_st.calls == 1 and row["state"] == "PASSED" and sr["blueprint_id"] == "bp-777"
              and pbk.variables(c, "st1")["qual"]["passed"] is True, (r, row))
        led = [h for h in pbk.history(c, "st1") if h["step"] == "LEDGER"]
        check("stand spend lands in the fsm LEDGER payload (spend_usd 2000)",
              led and led[-1]["payload"]["spend_usd"] == 2000.0, led)
        r = pbk.advance(c, "st1", 1005, **kw_ok)
        check("after a passed stand the next step is sent; the stand is never re-posted",
              ok_st.calls == 1 and cl.sent[-1][1][0].get("assembly_id") == "asm-4" and len(cl.sent) == n0 + 2, r)

        bad_st = FakeStand({"survived": False, "ok": True, "fee_charged_usd": 750.0, "tick": 1006})
        pbk.create(c, {"id": "st2", "auto": True, "steps": [
            {"id": "qa", "stand": {"kind": "autonomy", "body": {"code": "fn main() {}", "scenario": "kessler"}}},
            {"id": "after", "actions": [dict(pol, assembly_id="asm-5")], "quote_usd": 0}]})
        n0 = len(cl.sent)
        pbk.advance(c, "st2", 1006, **kw, stand_send=bad_st.send())
        r = pbk.advance(c, "st2", 1007, **kw, stand_send=bad_st.send())
        auto_rows = c.execute("""SELECT answer->>'by' FROM human_requests WHERE body->>'req_id' = 'pb:st2:qa'
                                   AND status = 'answered'""").fetchall()
        check("auto stand: approval written by autogate, one POST, not survived -> FAILED, next step never sent",
              bad_st.calls == 1 and auto_rows == [("autogate:st2",)] and pbk.current(c, "st2")["step"] == "FAILED"
              and len(cl.sent) == n0 and hrows(c, "pb:st2:qa:failed"), (r, auto_rows))

        # ---- C. time gates
        pbk.create(c, {"id": "ta", "steps": [{"id": "go", "actions": [dict(pol, assembly_id="asm-6")], "quote_usd": 0,
                                               "gates": {"not_before_tick": 1000, "not_after_tick": 1050}}]})
        n0 = len(cl.sent)
        r = pbk.plan_next(c, "ta", 1050)
        check("not_after_tick 1050 at tick 1050 -> still allowed", r.kind == "action", r.brief())
        r = pbk.advance(c, "ta", 1051, **kw)
        check("not_after_tick passed -> FAILED + problem row, nothing sent",
              pbk.current(c, "ta")["step"] == "FAILED" and len(cl.sent) == n0 and hrows(c, "pb:ta:go:failed"), r)
        es = budget.status(c, 1000)["endgame_start_tick"]
        launch = {"kind": "launch_transit", "assembly_id": "asm-l2", "destination_node": "sso_polar",
                  "launch_azimuth_deg": -14.9}
        pbk.create(c, {"id": "le", "steps": [{"id": "up", "actions": [launch]}]})
        r = pbk.advance(c, "le", es, **kw)
        check(f"launch at endgame_start_tick {es} -> refused (blocked), nothing sent",
              es == 8640 and len(cl.sent) == n0 and r["proposal"]["kind"] == "blocked"
              and "endgame_start_tick" in r["proposal"]["why"], r)
        check("launch one tick before endgame start passes the time gate", pbk.plan_next(c, "le", es - 1).kind == "action")
        pbk.cancel(c, "le")

        # ---- D. auto approval vs scrap, cap -> human request
        check("auto default cap is $400k", autogate.settings({"auto": True})["cap"] == 400_000.0)
        buy = {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": 10.0}
        pbk.create(c, {"id": "cap", "auto": True, "max_total_usd": 150000, "steps": [
            {"id": "b1", "actions": [buy], "quote_usd": 100000, "gates": {"approve": True}},
            {"id": "b2", "actions": [dict(buy, commodity="lh2")], "quote_usd": 100000, "gates": {"approve": True}}]})
        n0 = len(cl.sent)
        r = pbk.advance(c, "cap", 1100, **kw)
        check("auto: approve gate passes by itself (no human row), costed buy sent",
              len(cl.sent) == n0 + 1 and not hrows(c, "pb:cap:b1"), r)
        deliver(db, cl, 1101)
        r = pbk.advance(c, "cap", 1102, **kw)
        hr = hrows(c, "pb:cap:b2")
        check("auto: spent 100k + quote 100k > max_total_usd 150k -> approval row with reason, nothing sent",
              len(cl.sent) == n0 + 1 and r["proposal"]["kind"] == "approval" and hr and hr[0][1] == "open"
              and "max_total_usd" in hr[0][2], (r, hr))
        led = [h["payload"].get("spend_usd") for h in pbk.history(c, "cap") if h["step"] in ("LEDGER", "STEP_DONE")]
        check("cumulative spend stamped in fsm payloads", led and led[-1] == 100000.0, led)
        pbk.approve(c, r.get("approval_request_id") or c.execute(
            "SELECT id FROM human_requests WHERE body->>'req_id' = 'pb:cap:b2'").fetchone()[0])
        r = pbk.advance(c, "cap", 1103, **kw)
        check("a person's approval lets the over-cap step through", len(cl.sent) == n0 + 2, r)

        pbk.create(c, {"id": "sc", "auto": True, "steps": [{"id": "s", "gates": {"approve": True}, "actions": [
            {"kind": "scrap_assembly", "assembly_id": "asm-l2"}]}]})
        n0 = len(cl.sent)
        r = pbk.advance(c, "sc", 1104, **kw)
        hr = hrows(c, "pb:sc:s")
        check("auto: scrap_assembly never auto-approves -> approval row, nothing sent",
              len(cl.sent) == n0 and r["proposal"]["kind"] == "approval" and hr and "scrap" in hr[0][2], (r, hr))
        pbk.cancel(c, "sc")

        # ---- E. cash floor (newest telemetry_pulse cash - quote < floor_usd)
        budget.set_params(c, floor_usd=500_000)
        db.pulse(1105, [], cash=550_000.0)
        pbk.create(c, {"id": "fl", "auto": True, "steps": [{"id": "b", "actions": [dict(buy, commodity="lch4")],
                                                             "quote_usd": 100000}]})
        n0 = len(cl.sent)
        r = pbk.advance(c, "fl", 1105, **kw)
        check("floor: pulse cash 550k - quote 100k < floor 500k -> blocked, problem row, nothing sent",
              len(cl.sent) == n0 and r["proposal"]["kind"] == "blocked" and "cash floor" in r["proposal"]["why"]
              and hrows(c, "pb:fl:b:problem:%"), r)
        db.pulse(1106, [testkit.asm("asm-l1", "lifter-1", "earth_esrange"),
                        testkit.asm("asm-l2", "lifter-2", "earth_esrange")], cash=3_000_000.0)
        check("floor: cash back to 3M -> step proposes the send", pbk.plan_next(c, "fl", 1106).kind == "action")
        pbk.cancel(c, "fl")

        # ---- F. max_launches (Earth launch_transit sends of this playbook)
        pbk.create(c, {"id": "ml", "auto": True, "max_launches": 1, "steps": [
            {"id": "L1", "actions": [dict(launch, assembly_id="asm-l1")], "gates": {"approve": True}},
            {"id": "L2", "actions": [dict(launch, assembly_id="asm-l2")], "gates": {"approve": True}}]})
        n0 = len(cl.sent)
        r = pbk.advance(c, "ml", 1107, **kw)
        check("max_launches 1: first Earth launch sent (auto)",
              len(cl.sent) == n0 + 1 and cl.sent[-1][1][0]["kind"] == "launch_transit", r)
        deliver(db, cl, 1108)
        r = pbk.advance(c, "ml", 1109, **kw)
        check("max_launches 1: second Earth launch refused, nothing sent",
              len(cl.sent) == n0 + 1 and r["proposal"]["kind"] == "blocked" and "max_launches" in r["proposal"]["why"]
              and autogate.earth_launches(c, "ml") == 1, (r, pbk.current(c, "ml")))
        check("orbital transfer (tof_hours, no azimuth) is not an Earth launch",
              not autogate.is_earth_launch({"kind": "launch_transit", "tof_hours": 12.0})
              and autogate.is_earth_launch(launch))
        check("normalize keeps auto / max_total_usd / max_launches; stand+actions together refused",
              pbk.spec(c, "ml")["max_launches"] == 1 and pbk.spec(c, "cap")["max_total_usd"] == 150000.0
              and _raises(lambda: pbk.normalize({"id": "x", "steps": [{"id": "a", "actions": [pol],
                                                                        "stand": {"kind": "flight", "body": {}}}]})))
    finally:
        db.close()


def _raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def _stand_tripwire():
    """Any stand.send without a fake transport would POST with the team token: refuse it."""
    real = stand.send

    def guarded(*a, **k):
        if k.get("http_transport") is None:
            raise RuntimeError("stand.send without a fake http_transport in an offline test")
        return real(*a, **k)
    stand.send = guarded


def main():
    testkit.block_live_http()
    _stand_tripwire()
    with tempfile.TemporaryDirectory() as d:
        run(Path(d))
    with tempfile.TemporaryDirectory() as d:
        run_auto(Path(d))
    print(f"ALL OK ({check.n} checks)")


if __name__ == "__main__":
    main()
