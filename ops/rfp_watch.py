#!/usr/bin/env python3
"""RFP-wave watcher. Every 60 s: ./run.sh python3 ops/free_read.py rfps (only allowed server access, free, cached 30 s).
New RFP with bid_deadline_tick > current tick (logs/status.json) and not seen before -> alert line in logs/alerts.jsonl + stdout.
Usage: .venv/bin/python -u ops/rfp_watch.py [--once]      Seen ids persist in logs/rfp_seen.json."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(ROOT, "logs")
ALERTS = os.path.join(LOGS, "alerts.jsonl")
SEEN = os.path.join(LOGS, "rfp_seen.json")
STATUS = os.path.join(LOGS, "status.json")
RFPS = os.path.join(ROOT, "ops", "live", "rfps.json")
SKIP = {"id", "payout", "bid_deadline_tick", "bids", "awarded_bidders", "winners", "my_bid", "bid_count"}


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def poll(seen):
    r = subprocess.run(["./run.sh", "python3", "ops/free_read.py", "rfps"], cwd=ROOT,
                       capture_output=True, text=True, timeout=45)
    if r.returncode != 0:
        print(f"[rfp_watch] free_read failed rc={r.returncode}: {r.stderr.strip()[-200:]}", flush=True)
        return
    rfps = load(RFPS, {}).get("rfps") or []
    tick = load(STATUS, {}).get("tick")
    for x in rfps:
        rid = x.get("id")
        if rid is None or rid in seen:
            continue
        seen.add(rid)
        dl = x.get("bid_deadline_tick")
        if tick is None or dl is None or dl <= tick:
            continue
        req = {k: v for k, v in x.items() if k not in SKIP and v not in (None, [], {})}
        rec = {"kind": "RFP", "id": rid, "payout": x.get("payout"), "bid_deadline_tick": dl, "requirements": req,
               "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tick": tick,
               "type": "RFP", "message": f"new RFP {rid} payout {x.get('payout')} bid by tick {dl}"}
        line = json.dumps(rec)
        with open(ALERTS, "a") as f:
            f.write(line + "\n")
        print(line, flush=True)
    with open(SEEN, "w") as f:
        json.dump(sorted(seen), f)


def main():
    os.makedirs(LOGS, exist_ok=True)
    seen = set(load(SEEN, []))
    once = "--once" in sys.argv
    while True:
        try:
            poll(seen)
        except Exception as e:  # keep watching
            print(f"[rfp_watch] error: {e!r}", flush=True)
        if once:
            return
        time.sleep(60)


if __name__ == "__main__":
    main()
