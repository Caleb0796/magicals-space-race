"""Offline tests for daemon/safeguards.py (A-D) and the live loop. Throwaway schemas on local PG, fake
client, fake sync; live HTTP is blocked (testkit.block_live_http). Receipt fixtures are the live
server's exact texts from stream_packets (ticks 344-1015).
    .venv/bin/python daemon/test_safeguards.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from psycopg.types.json import Jsonb  # noqa: E402

from daemon import budget, guard, m1, m2, safeguards, testkit  # noqa: E402
from daemon.testkit import FakeClient, TestDB, asm  # noqa: E402
from daemon import config  # noqa: E402
# Fixtures are SZX live receipts at Hanle; pin config to them so the team config (Esrange) does not matter.
config.HOME, config.DESTINATION, config.AZIMUTH_DEG = "earth_ladakh", "leo_return", 132.5

check = testkit.Checks()
ROCKET, STATION = "asm-37326", "asm-37466"
LIVE_RECEIPTS = [   # (tick, ok, summary) as seen live
    (776, True, "built 'szx-lifter-3' (asm-37326) at earth_ladakh for $211034"),
    (776, True, "packed payload kit 'szx-compute-2' (kit-37327, blueprint SZX-Compute-2, 12.8t) at earth_ladakh for $212000"),
    (984, True, "deployed kit kit-37327 as 'compsat-129133-0' (asm-37466) at leo_return"),
    (986, True, "bound Edge Site Autonomy 'compsat_v1' (edge-37431) to asm-37466 (0-lag local control active)"),
    (986, True, "updated policy on asm-37466"),
    (1000, True, "bound Edge Site Autonomy 'compsat_v1' (edge-37431) to asm-37326 (0-lag local control active)"),
]
FIX_RECEIPTS = [
    (1014, True, "bound Edge Site Autonomy 'compute_v2' (edge-37272) to asm-37466 (0-lag local control active)"),
    (1015, True, "bound Edge Site Autonomy 'launcher_safe_v2' (edge-37273) to asm-37326 (0-lag local control active)"),
]


def two_assets(t, bus=275.0):
    return [asm(ROCKET, "szx-lifter-3", "leo_return", bus=bus), asm(STATION, "compsat-129133-0", "leo_return",
                                                                    batt=940.0)]


def test_b():
    db = TestDB("sg_b")
    try:
        c = db.c
        db.take_lock()
        db.budget()
        for t, ok, s in LIVE_RECEIPTS:
            db.receipt(t, s, ok)
        db.pulse(1013, two_assets(1013))
        cls = safeguards.asset_classes(c)
        check("B: classes from receipts (built => rocket, deployed kit => station)",
              cls == {ROCKET: "rocket", STATION: "station"}, cls)
        check("B: approved per class from meta default_fdir_program",
              safeguards.approved_program(c, ROCKET)[0] == "edge-37273"
              and safeguards.approved_program(c, STATION)[0] == "edge-37272")
        f = [x for x in guard.scan(c, event_since_tick=1013) if x.reason == "program_overwrite"]
        got = sorted((x.assembly_id, x.evidence["program_id"], x.evidence["approved"]) for x in f)
        check("B: replay at 1013 flags both assets bound to compsat_v1 (edge-37431)",
              got == [(ROCKET, "edge-37431", "edge-37273"), (STATION, "edge-37431", "edge-37272")], got)

        cl = FakeClient()
        plans = guard.act(c, f, live=True, tick=1013, client=cl)
        sent = sorted((a[0]["assembly_id"], a[0]["program_id"]) for _, a in cl.sent)
        check("B live: re-binds the APPROVED program per asset (station gets compute_v2, not launcher)",
              sent == [(ROCKET, "edge-37273"), (STATION, "edge-37272")], (sent, plans))
        hr = c.execute("SELECT count(*) FROM human_requests WHERE body->>'reason' = 'program_overwrite'").fetchone()[0]
        check("B live: one human_requests row per overwrite", hr == 2, hr)
        guard.act(c, guard.scan(c, event_since_tick=1013), live=True, tick=1015, client=cl)
        guard.act(c, guard.scan(c, event_since_tick=1013), live=True, tick=1017, client=cl)
        hr = c.execute("SELECT count(*) FROM human_requests WHERE body->>'reason' = 'program_overwrite'").fetchone()[0]
        check("B live: same bucket -> same key; next bucket while batch open -> LOCKED; no new sends, rows deduped",
              len(cl.sent) == 2 and hr == 2, (len(cl.sent), hr))

        for t, ok, s in FIX_RECEIPTS:
            db.receipt(t, s, ok)
        db.pulse(1016, two_assets(1016))
        m2.tick(c, 1016, client=cl)
        st = [r[0] for r in c.execute("SELECT state FROM action_batches ORDER BY id").fetchall()]
        check("B: real bind receipts claim both re-bind batches", st == ["RECEIPT_OK", "RECEIPT_OK"], st)
        f = [x for x in guard.scan(c, event_since_tick=1016) if x.reason == "program_overwrite"]
        check("B: replay at 1016 (after 1014/1015 binds) is clean", f == [], [x.key for x in f])

        # health event on an asset already running its approved program: human row only, no bind
        db.pkt("event", 1017, {"category": "subsystem_fault", "severity": "warning",
                               "message": "TELEMETRY ANOMALY [coolant_loop] on compsat-129133-0 (asm-37466) at "
                                          "leo_return: Coolant Loop-A header pressure decaying"})
        db.pulse(1017, two_assets(1017))
        n0 = len(cl.sent)
        f = guard.scan(c, event_since_tick=1017)
        plans = guard.act(c, f, live=True, tick=1017, client=cl)
        check("B: warning on an approved-bound asset -> human row, no re-bind (mem kept)",
              len(cl.sent) == n0 and any("already bound" in str(p["rebind"]) for p in plans), plans)

        # unknown class bound to a non-approved program: report, never bind
        db.receipt(1018, "bound Edge Site Autonomy 'x' (edge-999) to asm-55555 (0-lag local control active)")
        db.pulse(1018, two_assets(1018) + [asm("asm-55555", "mystery", "leo_return")])
        f = [x for x in guard.scan(c, event_since_tick=1018) if x.assembly_id == "asm-55555"]
        plans = guard.act(c, f, live=True, tick=1018, client=cl)
        check("B: unknown-class asset on a non-approved program -> finding, human row only",
              f and f[0].reason == "program_overwrite" and len(cl.sent) == n0
              and all(not isinstance(p["rebind"], dict) for p in plans), plans)
        # teammate overwrites the rocket again -> re-bind once more in a new bucket
        db.receipt(1020, "bound Edge Site Autonomy 'compsat_v1' (edge-37431) to asm-37326 (0-lag local control active)")
        db.pulse(1021, two_assets(1021))
        f = [x for x in guard.scan(c, event_since_tick=1021) if x.reason == "program_overwrite"]
        guard.act(c, f, live=True, tick=1021, client=cl)
        check("B: a later overwrite (new bound tick) -> new human row + one re-bind",
              [a[0] for _, a in cl.sent[n0:]] == [{"kind": "bind_site_autonomy", "assembly_id": ROCKET,
                                                   "program_id": "edge-37273"}], cl.sent[n0:])
    finally:
        db.close()


def test_a():
    db = TestDB("sg_a")
    try:
        c = db.c
        db.take_lock()
        db.budget(cash=3_000_000.0, tick=1000, cap=1_300_000)     # stale whoami reading
        db.pulse(1150, [], cash=640_000.0)                          # teammates spent 2.36M meanwhile
        cl = FakeClient()
        buy = {"kind": "spot_trade", "node_id": "earth_ladakh", "commodity": "lox", "delta_tonnes": 415.0}
        r = m2.submit(c, task_id="T", step="buy", sub="lox1", action=buy, quote_usd=200_000.0, tick=1150, client=cl)
        row = budget.get_row(c)
        check("A: reserve uses the newest pulse cash (640k), not the stale 3.0M -> below floor, nothing sent",
              r["state"] == "REFUSED" and "below_floor" in r["reason"] and not cl.sent
              and row["cash_usd"] == 640_000.0 and row["cash_source"] == "telemetry_pulse", (r, row))
        held = c.execute("SELECT count(*) FROM budget_reservations").fetchone()[0]
        check("A: refused reserve holds nothing", held == 0, held)

        db.pulse(1160, [], cash=3_000_000.0)
        for t, s_ in [(1151, "built 'farm-lifter-129133-1' (asm-37608) at earth_ladakh for $211034"),
                      (1151, "packed payload kit 'compsat-129133-1' (kit-37609, blueprint SZX-Compute-2, 12.8t) at earth_ladakh for $212000"),
                      (1152, "bought 415.00t lox at earth_ladakh for $67939 ($164/t)"),
                      (1161, "built 'farm-lifter-129133-2' (asm-37614) at earth_ladakh for $211034"),
                      (1161, "packed payload kit 'compsat-129133-2' (kit-37615, blueprint SZX-Compute-2, 12.8t) at earth_ladakh for $212000"),
                      (1162, "bought 415.00t lox at earth_ladakh for $75116 ($181/t)")]:
            db.receipt(t, s_)
        db.receipt(1162, "off-Earth repair at 'leo_return' requires co-located robotic capability", ok=False)
        ext, items = safeguards.external_spend(c, 1160 - 1440, 1162)
        check("A: external spend = charged ok receipts outside our ledger (6 items, 989,123)",
              len(items) == 6 and abs(ext - (211034 * 2 + 212000 * 2 + 67939 + 75116)) < 0.01, (ext, items))
        r = m2.submit(c, task_id="T", step="buy", sub="lox1", attempt=2, action=buy, quote_usd=400_000.0, tick=1162,
                      client=cl)
        check("A: teammates' 989k in the hour + 400k quote > 1.3M cap -> refused, nothing sent",
              r["state"] == "REFUSED" and "hourly_cap" in r["reason"] and "external" in r["reason"] and not cl.sent, r)
        r = m2.submit(c, task_id="T", step="buy", sub="lox1", attempt=3, action=buy, quote_usd=round(max(70_000.0, budget.quote_action(buy) or 0) * 1.02, 2), tick=1163,
                      client=cl)
        check("A: a quote that fits floor + cap is reserved and sent", r["state"] == "QUEUED" and len(cl.sent) == 1, r)
        db.receipt(1164, "bought 415.00t lox at earth_ladakh for $66000 ($159/t)")
        m2.tick(c, 1164, client=cl)
        ext2, items2 = safeguards.external_spend(c, 1160 - 1440, 1164)
        check("A: our own reserved buy is not double counted as external", abs(ext2 - ext) < 0.01 and len(items2) == 6,
              (ext, ext2))
    finally:
        db.close()


RF = "refueled {a} at earth_ladakh: onboard now {tot}t total (LOX {x}, LH2 {h}, LCH4 {m}, RP1 0.0, Xe 0.0) / 520.0t cap"
STOCK_RECEIPTS = [   # live texts, ticks 344-1182 (buys, refuels, refused refuels)
    (344, True, "bought 415.00t lox at earth_ladakh for $65174 ($157/t)"),
    (344, True, "bought 91.00t lch4 at earth_ladakh for $32190 ($354/t)"),
    (344, True, "bought 16.00t lh2 at earth_ladakh for $10462 ($654/t)"),
    (348, False, "onboard propellant 520.10t exceeds active tank capacity (520.0t)"),
    (354, False, "lh2 load (15.80t) exceeds dedicated lh2 tank compartment capacity (15.73t) on 'Starter Lifter Mk-I'"),
    (358, True, RF.format(a="asm_starter_lifter_1", tot="519.90", x="414.0", h="15.7", m="90.2")),
    (609, True, "bought 415.00t lox at earth_ladakh for $66896 ($161/t)"),
    (609, True, "bought 91.00t lch4 at earth_ladakh for $32369 ($356/t)"),
    (610, True, "bought 17.00t lh2 at earth_ladakh for $11128 ($655/t)"),
    (644, True, RF.format(a="asm-37114", tot="519.93", x="414.0", h="15.7", m="90.2")),
    (777, True, "bought 0.65t structural_parts at earth_ladakh for $2636 ($4056/t)"),
    (935, True, "bought 415.00t lox at earth_ladakh for $66722 ($161/t)"),
    (935, True, "bought 91.00t lch4 at earth_ladakh for $32348 ($355/t)"),
    (935, True, "bought 16.00t lh2 at earth_ladakh for $10472 ($654/t)"),
    (935, False, "onboard propellant 520.10t exceeds active tank capacity (520.0t)"),
    (979, True, RF.format(a="asm-37326", tot="519.96", x="414.1", h="15.7", m="90.2")),
] + [r for t, a, usd in ((1152, "asm-37608", 67939), (1162, "asm-37614", 75116), (1172, "asm-37633", 82682),
                         (1182, "asm-37640", 90657))
     for r in ((t, True, f"bought 415.00t lox at earth_ladakh for ${usd} ($164/t)"),
               (t, True, "bought 91.00t lch4 at earth_ladakh for $32472 ($357/t)"),
               (t, True, "bought 16.00t lh2 at earth_ladakh for $10478 ($655/t)"),
               (t, True, RF.format(a=a, tot="519.96", x="414.1", h="15.7", m="90.2")))]
SNAP_537 = {"earth_ladakh": {"lh2": 0.27, "lox": 0.93, "lch4": 0.8}}
SNAP_790 = {"earth_ladakh": {"lh2": 1.54, "lox": 1.86, "lch4": 1.6, "structural_parts": 0.65}}


def test_c():
    db = TestDB("sg_c")
    try:
        c = db.c
        db.take_lock()
        db.budget(cash=3_000_000.0, tick=1000)
        for t, ok, s_ in STOCK_RECEIPTS:
            db.receipt(t, s_, ok)
        db.pulse(1190, [], cash=2_400_000.0)
        nb = {}
        inv = safeguards.inventory(c, "earth_ladakh", 790, boiloff=nb)
        truth = SNAP_790["earth_ladakh"]
        check("C: receipts only (no snapshot) never overstate stock vs snapshot 790",
              all(inv.get(k, 0) <= truth[k] + 1e-9 and truth[k] - inv.get(k, 0) < 0.35 for k in truth), (inv, truth))
        inv537 = safeguards.inventory(c, "earth_ladakh", 537, boiloff=nb)
        check("C: refused refuels (348/354) load nothing", inv537["lox"] <= 0.93 and inv537["lh2"] <= 0.27, inv537)
        for t, data in ((537, SNAP_537), (790, SNAP_790)):
            c.execute("INSERT INTO snapshots (tick, compact, status, data) VALUES (%s, true, 'OK', %s)",
                      (t, Jsonb({"tick": t, "inventories": data})))
        inv = safeguards.inventory(c, "earth_ladakh", 790, boiloff=nb)
        check("C: anchored on the newest OK snapshot (790) exactly", inv == {k: round(v, 3) for k, v in truth.items()}, inv)
        inv = safeguards.inventory(c, "earth_ladakh", 1190, boiloff=nb)
        hi = {"lox": 1.86 + 5 * (415 - 414.05), "lch4": 1.6 + 5 * (91 - 90.15), "lh2": 1.54 + 5 * (16 - 15.65)}
        check("C: 5 later buy+refuel cycles: stock stays below the best case (printed - 0.05 t)",
              all(0 <= inv[k] <= hi[k] for k in hi) and inv["structural_parts"] == 0.65, (inv, hi))
        inv_b = safeguards.inventory(c, "earth_ladakh", 1190)
        check("C: LH2 boil-off haircut lowers LH2 only", inv_b["lh2"] < inv["lh2"] and inv_b["lox"] == inv["lox"],
              (inv_b, inv))

        # M1 QUALIFIED buys only the shortfall; refuel within tank caps
        m1.create(c, "L9", program_name="ascent_v1", program_source="def step(t, m):\n    return {}\n",
                  assembly_id="asm-50001", tick=1190)
        m1.append(c, "L9", "QUALIFIED", {"qualification": "test"}, tick=1190)
        want = safeguards.cap_refuel(m1.facts(c, "L9")["refuel_t"])
        check("C: task refuel within tank caps (LH2 15.73, total <= 519.95)",
              want == {"lox": 414.0, "lch4": 90.2, "lh2": 15.73}, want)
        cl = FakeClient()
        t = 1190
        for _ in range(8):
            if m1.current(c, "L9")["step"] == "PROPELLANT_READY":
                break
            r = m1.advance(c, "L9", tick=t, client=cl)
            p = r["proposal"]
            if p["kind"] != "action":
                if p["kind"] == "transition":
                    continue
                break
            t += 1
            db.receipt(t, testkit.fake_summary(p["action"]))
            m2.tick(c, t, client=cl)
        buys = {a[0]["commodity"]: a[0]["delta_tonnes"] for _, a in cl.sent if a[0]["kind"] == "spot_trade"}
        exp, _ = safeguards.shortfall(c, "earth_ladakh", want, at_tick=1190)
        check("C: M1 bought exactly the shortfall (want + 0.3 margin + LH2 boil-off for 20 ticks - on hand); "
              "LOX/LCH4 below the old fixed 415/91",
              buys == exp and buys["lox"] < 414.0 and buys["lch4"] < 90.2 and buys["lh2"] < 16.5, (buys, exp))
        inv_after = safeguards.inventory(c, "earth_ladakh", t)
        check("C: after the buys on-hand covers the capped refuel",
              m1.current(c, "L9")["step"] == "PROPELLANT_READY"
              and all(inv_after[k] >= want[k] for k in want), (inv_after, want))
        m1.advance(c, "L9", tick=t, client=cl)
        ref = [a[0] for _, a in cl.sent if a[0]["kind"] == "refuel_assembly"]
        check("C: refuel action uses the capped amounts",
              ref and (ref[0]["lox_tonnes"], ref[0]["lch4_tonnes"], ref[0]["lh2_tonnes"]) == (414.0, 90.2, 15.73), ref)

        # a teammate already bought LOX: M1 skips LOX
        m1.create(c, "L10", program_name="ascent_v1", program_source="def step(t, m):\n    return {}\n",
                  assembly_id="asm-50002", tick=t)
        m1.append(c, "L10", "QUALIFIED", {"qualification": "test"}, tick=t)
        db.receipt(t + 1, "bought 415.00t lox at earth_ladakh for $70000 ($168/t)")
        p = m1.plan_next(c, "L10", t + 1)
        check("C: stock bought by someone else is used: first buy is lch4, not lox",
              p.kind == "action" and p.action["commodity"] == "lch4", p.brief())
    finally:
        db.close()


def main():
    testkit.block_live_http()
    test_b()
    test_a()
    test_c()
    print(f"ALL OK ({check.n} checks)")


if __name__ == "__main__":
    main()
