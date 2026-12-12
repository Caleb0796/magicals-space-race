#!/usr/bin/env python3
"""Always-on strategist. Reads local ledger + ops/live caches; writes decisions + deduped human_requests. Never sends actions.
Usage: .venv/bin/python swarm/strategist.py [--once] [--every-ticks 40] [--tag swarm-test] [--dry] [--refresh]"""
import argparse, hashlib, json, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm.common import *  # noqa

RISK_PAUSE_PCT = 2.0
SPEND_APPROVE_USD = 5000.0
STALE_FEED_S = 60
EXPORT_GOODS = {"metals", "pgms", "rare_earths", "refined_rare", "avionics", "semiconductors", "thorium", "parts"}
FREE_READS = ["leaderboard", "rfps", "macro", "catalog"]
DEST_KEYS = ("destination", "dest", "target_node", "to_node", "node_id", "destination_node")


def maybe_refresh(st):
    """At most ONE free read per 60 s (stalest endpoint first)."""
    now = time.time()
    if now - st.get("last_free_read", 0) < 60:
        return
    name = min(FREE_READS, key=lambda n: st.get("fr_" + n, 0))
    st["last_free_read"] = now; st["fr_" + name] = now
    try:
        subprocess.run(["./run.sh", "python3", "ops/free_read.py", name], cwd=ROOT, timeout=45,
                       capture_output=True)
    except Exception as e:
        print(f"[swarm] free_read {name} failed: {type(e).__name__}", file=sys.stderr)


def gather(conn):
    g = {"status": jload(LOGS / "status.json", {}), "catalog": jload(LIVE / "catalog.json", {}),
         "macro": jload(LIVE / "macro.json", {}), "lb": jload(LIVE / "leaderboard.json", {}),
         "rfps": jload(LIVE / "rfps.json", {})}
    g["tick"] = g["status"].get("tick")
    g["alerts"], _ = jsonl(LOGS / "alerts.jsonl", 0)
    g["alerts"] = g["alerts"][-30:]
    rows = conn.execute("""SELECT DISTINCT ON (task_id) task_id, kind, step, tick, payload FROM fsm
                           ORDER BY task_id, version DESC""").fetchall()
    g["tasks"] = [dict(task_id=r[0], kind=r[1], step=r[2], tick=r[3], payload=r[4] or {}) for r in rows]
    g["human_open"] = conn.execute("SELECT id,kind,title FROM human_requests WHERE status='open'").fetchall()
    g["meta_budget"] = (conn.execute("SELECT value FROM meta WHERE key='budget'").fetchone() or [{}])[0]
    snap = conn.execute("SELECT data FROM snapshots WHERE status='OK' ORDER BY id DESC LIMIT 1").fetchone()
    g["snapshot"] = snap[0] if snap else None
    return g


def node_risk(cat):
    return {n["id"]: n.get("collision_risk_pct", 0) or 0 for n in cat.get("nodes", [])}


def find_earth_inventory(obj, path="", out=None):
    """Walk a snapshot/status blob for earth_* nodes holding export goods. Returns [(node, good, qty)]."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.startswith("earth_") and isinstance(v, dict):
                inv = v.get("inventory", v.get("goods", v))
                if isinstance(inv, dict):
                    for g, q in inv.items():
                        if g in EXPORT_GOODS and isinstance(q, (int, float)) and q > 0:
                            out.append((k, g, q))
            find_earth_inventory(v, path + "/" + str(k), out)
        if str(obj.get("node_id", "")).startswith("earth_"):
            inv = obj.get("inventory") or obj.get("goods") or {}
            if isinstance(inv, dict):
                for g, q in inv.items():
                    if g in EXPORT_GOODS and isinstance(q, (int, float)) and q > 0:
                        out.append((obj["node_id"], g, q))
    elif isinstance(obj, list):
        for v in obj:
            find_earth_inventory(v, path, out)
    return out


def rules(g):
    """Return list of dicts: rule, summary, severity, human(bool), detail."""
    out, tick = [], g["tick"] or 0
    risk = node_risk(g["catalog"])
    # 1. pause when destination collision risk too high
    for t in g["tasks"]:
        if t["step"] in ("DONE", "CLOSED", "CANCELLED", "FAILED", "done", "closed"):
            continue
        p = t["payload"] if isinstance(t["payload"], dict) else {}
        dest = next((p[k] for k in DEST_KEYS if isinstance(p.get(k), str)), None)
        if dest and risk.get(dest, 0) > RISK_PAUSE_PCT:
            out.append(dict(rule="pause_risk", key=f"{t['task_id']}:{dest}", severity="high", human=True,
                            summary=f"Pause task {t['task_id']} ({p.get('task_type', t['kind'])}): destination {dest} collision risk {risk[dest]:.2f}% > {RISK_PAUSE_PCT}%",
                            detail=dict(task=t["task_id"], dest=dest, risk_pct=risk[dest])))
    # 2. sell recommendation
    inv = find_earth_inventory(g.get("snapshot") or {}) + find_earth_inventory(g["status"])
    for node, good, q in sorted(set(inv)):
        out.append(dict(rule="sell_export", key=f"{node}:{good}", severity="medium", human=False,
                        summary=f"Sell recommendation: {q:g} t {good} sitting in {node}",
                        detail=dict(node=node, good=good, qty=q)))
    # 3. RFP wave
    live = [r for r in g["rfps"].get("rfps", []) if (r.get("bid_deadline_tick") or 0) > tick and not r.get("my_bid")]
    if live:
        top = sorted(live, key=lambda r: -(r.get("payout") or 0))[:3]
        out.append(dict(rule="rfp_wave", key=f"n{len(live)}", severity="medium", human=False,
                        summary=f"RFP wave: {len(live)} open RFPs (bid_deadline_tick > {tick}); top: " +
                        ", ".join(f"{r['id']} ${r.get('payout', 0):,.0f} by t{r['bid_deadline_tick']}" for r in top),
                        detail=dict(count=len(live), top=[r["id"] for r in top])))
    # 4. stale feed
    st = g["status"]
    age = st.get("feed_age_s")
    upd = st.get("updated")
    file_age = None
    try:
        from datetime import datetime, timezone
        file_age = (datetime.now(timezone.utc) - datetime.fromisoformat(upd)).total_seconds()
    except Exception:
        pass
    if (age is not None and age > STALE_FEED_S) or (file_age is not None and file_age > STALE_FEED_S):
        out.append(dict(rule="stale_feed", key="feed", severity="high", human=True,
                        summary=f"Stale feed: feed_age_s={age}, status.json age={file_age and round(file_age)}s; ingest/watch may be down",
                        detail=dict(feed_age_s=age, status_age_s=file_age)))
    # 5. spend approvals and risk-gate failures from alerts
    for a in g["alerts"]:
        msg, typ = a.get("message", ""), a.get("type", "")
        if "spend" in typ.lower() or "spend" in msg.lower():
            out.append(dict(rule="spend_approval", key=hashlib.md5(msg.encode()).hexdigest()[:8], severity="high", human=True,
                            summary=f"Spend needs owner approval: {msg}", detail=a))
        elif "risk" in typ.lower() and ("gate" in msg.lower() or "fail" in msg.lower()):
            out.append(dict(rule="risk_gate_fail", key=hashlib.md5(msg.encode()).hexdigest()[:8], severity="high", human=True,
                            summary=f"Risk gate failure: {msg}", detail=a))
    # playbook tasks waiting on human
    for t in g["tasks"]:
        p = t["payload"] if isinstance(t["payload"], dict) else {}
        if p.get("task_type") == "playbook" and ("approval" in str(t["step"]).lower() or "wait" in str(t["step"]).lower()):
            out.append(dict(rule="playbook_wait", key=t["task_id"], severity="medium", human=True,
                            summary=f"Playbook {t['task_id']} waiting at step {t['step']}", detail=dict(task=t["task_id"], step=t["step"])))
    return out


def strategy_note(g, found):
    """Opus overview when a key exists; rule-based sentence otherwise."""
    st = g["status"]
    base = (f"tick {g['tick']}, cash ${st.get('cash', 0):,.0f}, {len(g['tasks'])} tasks, "
            f"{len(found)} findings: " + "; ".join(f["summary"] for f in found[:5]))
    ctx = json.dumps(dict(status=st, findings=[f["summary"] for f in found], budget=g["meta_budget"],
                          alerts=[a.get("message") for a in g["alerts"][-8:]],
                          leaders=[(e["rank"], e["score"].get("name"), round(e["score"].get("net_economic_value", 0))) for e in g["lb"].get("leaderboard", [])[:5]]))
    text = llm(MODEL_STRATEGY, "You are the strategist for Space Race team MagicalS. In <=60 words give the single best next move and one risk. You only recommend; you never send actions.", ctx, 200)
    return (text, "llm") if text else (base, "rules")


def write(conn, g, found, tag, dry):
    tick = g["tick"] or 0
    role = "strategist" if not tag else tag
    wrote = []
    note, mode = strategy_note(g, found)
    items = found + [dict(rule="strategy_note", key=f"t{tick}", severity="info", human=False, summary=note, detail=dict(mode=mode))]
    open_titles = {r[2] for r in g["human_open"]}
    for f in items:
        eid = f"{tag or 'swarm'}:{f['rule']}:{f['key']}:{tick // 40}"
        if dry:
            wrote.append(("dry", f)); continue
        cur = conn.execute("""INSERT INTO decisions (event_id, role, candidate_id, reason, tick, payload)
                              VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (event_id) DO NOTHING RETURNING id""",
                           (eid, role, f["rule"], f["summary"], tick,
                            json.dumps(dict(source=tag or "swarm", severity=f["severity"], detail=f["detail"], mode=mode if f["rule"] == "strategy_note" else "rules"), default=str)))
        did = cur.fetchone()
        wrote.append(("decision" if did else "dup", f))
        if f["human"]:
            title = f"[swarm] {f['summary'][:140]}"
            if title in open_titles:
                continue
            conn.execute("""INSERT INTO human_requests (kind, title, body, tick) VALUES (%s,%s,%s,%s)""",
                         (tag or "approval", title, json.dumps(dict(source=tag or "swarm", rule=f["rule"], detail=f["detail"], recommend="review"), default=str), tick))
            open_titles.add(title); wrote.append(("human_request", f))
    return wrote


def cycle(args, st):
    conn = env.connect(read_only=False)
    g = gather(conn)
    found = rules(g)
    wrote = write(conn, g, found, args.tag, args.dry)
    conn.close()
    for kind, f in wrote:
        print(f"[{kind}] {f['rule']}: {f['summary'][:200]}")
    st["last_tick"] = g["tick"] or 0
    return g


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true"); ap.add_argument("--every-ticks", type=int, default=40)
    ap.add_argument("--tag", default=""); ap.add_argument("--dry", action="store_true"); ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    st = state_load()
    if a.once:
        if a.refresh: maybe_refresh(st)
        cycle(a, st); state_save({**state_load(), **st}); return 0
    while True:
        try:
            tick = (jload(LOGS / "status.json", {}) or {}).get("tick") or 0
            maybe_refresh(st)
            if tick - st.get("last_tick", -10**9) >= a.every_ticks:
                cycle(a, st)
            state_save({**state_load(), **st})
        except Exception as e:
            print(f"[swarm] strategist loop error: {type(e).__name__}: {e}", file=sys.stderr)
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
