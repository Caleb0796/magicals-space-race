#!/usr/bin/env python3
"""Cross-playbook route lock + scrub-safe launch counting (daemon/autogate.py). Offline, throwaway schema."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from daemon import autogate, playbook, testkit  # noqa: E402

testkit.block_live_http()
N = [0]


def ok(name, cond, detail=None):
    N[0] += 1
    if not cond:
        raise AssertionError(f"FAIL {name} {detail}")
    print("ok ", name)


LAUNCH = {"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo_freeflyer",
          "launch_azimuth_deg": 86.5}


def main():
    db = testkit.TestDB("routeg")
    try:
        c = db.c
        for pid in ("pbA", "pbB"):
            playbook.create(c, {"id": pid, "steps": [{"id": "s1", "actions": [{"kind": "set_policy"}]}]}, tick=1)
        ok("ids lists both playbooks", sorted(autogate.playbook_ids(c)) == ["pbA", "pbB"], autogate.playbook_ids(c))
        ok("no spend anywhere -> no route block", autogate.route_block(c, "pbA") is None)
        c.execute("""INSERT INTO budget_reservations (key, kind, usd, status, created_tick)
                     VALUES ('m2:pbB:kit', 'action', 110000, 'open', 2)""")
        why = autogate.route_block(c, "pbA")
        ok("other playbook reserved money -> this one is parked", why and "pbB" in why, why)
        ok("the claiming playbook itself is not blocked", autogate.route_block(c, "pbB") is None)
        c.execute("UPDATE budget_reservations SET status='released' WHERE key='m2:pbB:kit'")
        ok("released reservation frees the route", autogate.route_block(c, "pbA") is None)

        def batch(key, state, receipts):
            c.execute("""INSERT INTO action_batches (idem_key, task_id, step, actions, state, receipts)
                         VALUES (%s, 'pbA', 'launch', %s::jsonb, %s, %s::jsonb)""",
                      (key, json.dumps([LAUNCH]), state, json.dumps(receipts)))
        batch("A:launch:1", "RECEIPT_FAIL", [{"ok": False, "summary": "launch scrubbed: weather clearance scrub at earth_tenerife"}])
        ok("weather scrub does not use up the launch", autogate.earth_launches(c, "pbA") == 0)
        batch("A:launch:2", "RECEIPT_FAIL", [{"ok": False, "summary": "RUD at max-q"}])
        ok("a real failed launch counts", autogate.earth_launches(c, "pbA") == 1)
        batch("A:launch:3", "SENT", [])
        ok("an in-flight launch counts", autogate.earth_launches(c, "pbA") == 2)
        ok("launches in A park B", "pbA" in (autogate.route_block(c, "pbB") or ""))
        batch("A:launch:4", "RECEIPT_FAIL", [{"ok": False, "summary": "pressure threshold exceeded, vehicle lost"}])
        ok("word-bounded: 'threshold' is not a weather hold -> counts", autogate.earth_launches(c, "pbA") == 3)
        batch("A:launch:5", "RECEIPT_FAIL", [{"ok": False, "summary": "public pad at earth_tenerife not available: launch fee 4200 above max_auto_pad_fee"}])
        ok("pad/fee refusal leaves the vehicle on the pad -> not counted", autogate.earth_launches(c, "pbA") == 3)
        ok("committed(): A sent launches", autogate.committed(c, "pbA"))
        ok("committed(): B sent nothing", not autogate.committed(c, "pbB"))
        import json as _j, tempfile, time as _t
        d = tempfile.mkdtemp()
        hp = Path(d) / "risk_history.jsonl"
        now = _t.time()
        hp.write_text("".join(_j.dumps({"ts": now - 60 * (19 - i), "tick": i, "risk": {"n": 5.0}}) + "\n" for i in range(20)))
        ok("20 fresh evenly spaced low-risk samples pass", autogate.sustained_risk("n", 10, 20, hp) is None,
           autogate.sustained_risk("n", 10, 20, hp))
        rows = [{"ts": now - 4000 - 60 * (18 - i), "tick": i, "risk": {"n": 5.0}} for i in range(19)]
        rows.append({"ts": now - 5, "tick": 99, "risk": {"n": 5.0}})
        hp.write_text("".join(_j.dumps(r) + "\n" for r in rows))
        why = autogate.sustained_risk("n", 10, 20, hp)
        ok("19 stale samples + 1 fresh one (outage) -> gap refusal", why and "gap" in why, why)
    finally:
        db.close()
    print(f"ALL OK ({N[0]} checks)")


if __name__ == "__main__":
    main()
