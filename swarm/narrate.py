#!/usr/bin/env python3
"""One line per notable event -> logs/narration.log. Code writes the wordings; Haiku 5.5 only picks one (first on any failure).
Usage: .venv/bin/python swarm/narrate.py [--once] [--dry]"""
import argparse, json, sys, time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm.common import *  # noqa

OUT = LOGS / "narration.log"
PROMPT = Path(__file__).resolve().parent / "prompts" / "narrator_magicals.md"
NARRATOR_MODEL = "claude-haiku-5-5"


def W(*pairs):
    """Wordings from (text, status) pairs; ids w1..wN. Code-written, numbers from the ledger only."""
    return [{"wording_id": f"w{i + 1}", "text": t, "asserts_status": s} for i, (t, s) in enumerate(pairs)]


def pick(event, daemon_env=None):
    """Haiku picks one wording_id. Any failure/refusal/bad JSON -> first wording (code default)."""
    ws = event["wordings"]
    key = (daemon_env or env).get("ANTHROPIC_API_KEY")
    if not key or len(ws) < 2:
        return ws[0]
    try:
        import anthropic
        c = anthropic.Anthropic(api_key=key, timeout=60, max_retries=1)
        inp = {k: event[k] for k in ("event_id", "event_type", "status", "phase", "label", "metrics")}
        inp["wordings"] = [{k: w[k] for k in ("wording_id", "text", "asserts_status")} for w in ws]
        r = c.messages.create(model=NARRATOR_MODEL, max_tokens=1024, output_config={"effort": "low"},
                              system=PROMPT.read_text(),
                              messages=[{"role": "user", "content": "INPUT\n" + json.dumps(inp, ensure_ascii=False)}])
        if r.stop_reason == "refusal":
            return ws[0]
        txt = "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()
        o = json.loads(txt)
        if not isinstance(o, dict) or o.get("event_id") != event["event_id"]:
            return ws[0]
        for w in ws:
            if w["wording_id"] == o.get("wording_id") and w["asserts_status"] == event["status"]:
                return w
    except Exception as e:
        print(f"[swarm] narrator fallback: {type(e).__name__}", file=sys.stderr)
    return ws[0]


def one(t, n):
    t = " ".join(str(t or "").replace("*", "").split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "..."


def ev(eid, tick, etype, status, metrics, ws):
    return dict(event_id=eid, tick=tick, event_type=etype, status=status, phase="match", label="live",
                metrics=[{"name": n, "value": v, "unit": u} for n, v, u in metrics], wordings=ws)


def events(conn, st):
    out = []
    recs, off = jsonl(LOGS / "alerts.jsonl", st.get("alert_off", 0))
    st["alert_off"] = off
    for i, a in enumerate(recs):
        t = str(a.get("type") or "alert")
        # alert text may quote other teams: only the type (our own code's label) goes to the model
        out.append(ev(f"alert-{off}-{i}", a.get("tick"), "alert", "info", [],
                      W((f"Alert raised: {t} at tick {a.get('tick')}", "info"), (f"Alert raised: {t}", "info"))))
    last = st.get("dec_id", 0)
    for r in conn.execute("SELECT id, tick, role, reason FROM decisions WHERE id>%s ORDER BY id LIMIT 50", (last,)).fetchall():
        last = r[0]
        if r[2] != "swarm-test":
            out.append(ev(f"dec-{r[0]}", r[1], "decision", "info", [],
                          W((f"Strategist ({r[2]}): {one(r[3], 220)}", "info"), (f"Strategist ({r[2]}) decided: {one(r[3], 110)}", "info"))))
    st["dec_id"] = last
    rid = st.get("rcpt_seq", 0)
    for r in conn.execute("""SELECT seq, tick, packet->'data' FROM stream_packets WHERE kind='action_receipt' AND seq>%s ORDER BY seq LIMIT 20""", (rid,)).fetchall():
        rid = r[0]
        d = r[2] or {}
        k = str(d.get("kind") or d.get("action") or "action")
        ok = bool(d.get("ok", True)); s = "ok" if ok else "failed"
        out.append(ev(f"rcpt-{r[0]}", r[1], "action_receipt", s, [("seq", r[0], "")],
                      W((f"Action receipt: {k} {'ok' if ok else 'failed'}", s),
                        (f"The {k} action {'went through' if ok else 'failed'} (receipt {r[0]})", s))))
    st["rcpt_seq"] = rid
    # playbook step changes
    seen = st.setdefault("pb_step", {})
    for tid, step, tick, p in conn.execute("""SELECT DISTINCT ON (task_id) task_id, step, tick, payload FROM fsm
                                              ORDER BY task_id, version DESC""").fetchall():
        if isinstance(p, dict) and p.get("task_type") == "playbook" and seen.get(tid) != step:
            if tid in seen:
                out.append(ev(f"pb-{tid}-{step}", tick, "playbook_step", "info", [("tick", tick, "")],
                              W((f"Playbook {tid} moved to step {step}", "info"), (f"Playbook {tid}: now at step {step} (tick {tick})", "info"))))
            seen[tid] = step
    # gate blocks / unblocks: clearance change
    cl = (jload(LOGS / "status.json", {}) or {}).get("clearance")
    if "clearance" in st and cl != st["clearance"] and cl is not None:
        was = st["clearance"]
        s = "cleared" if cl == "clear" else "blocked"
        out.append(ev(f"gate-{time.time():.0f}", None, "gate", s, [],
                      W((f"Gate {'unblocked' if s == 'cleared' else 'blocked'}: clearance {was} -> {cl}", s),
                        (f"Clearance changed from {was} to {cl}", s))))
    if cl is not None:
        st["clearance"] = cl
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--once", action="store_true"); ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    st = state_load()
    while True:
        try:
            conn = env.connect(read_only=True)
            first = "dec_id" not in st
            ev = events(conn, st)  # noqa
            status = jload(LOGS / "status.json", {})
            conn.close()
            if first and not ev:
                tx = f"Status: cash ${status.get('cash', 0):,.0f}, {len(status.get('assemblies', []))} assembly(ies), clearance {status.get('clearance')}"
                ev = [dict(event_id="status-0", tick=status.get("tick"), event_type="status", status="info", phase="match",
                           label="live", metrics=[], wordings=W((tx, "info")))]
            lines = []
            for e in ev[-40:]:
                w = pick(e)
                lines.append(f"{datetime.now(timezone.utc):%H:%M:%S} t{e['tick']} {w['text']}")
            for l in lines:
                print(l)
            if lines and not a.dry:
                with open(OUT, "a") as f:
                    f.write("\n".join(lines) + "\n")
            if not a.dry:
                state_save({**state_load(), **st})
        except Exception as e:
            print(f"[swarm] narrate error: {type(e).__name__}: {e}", file=sys.stderr)
        if a.once:
            return 0
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
