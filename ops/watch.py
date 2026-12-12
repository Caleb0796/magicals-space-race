#!/usr/bin/env python3
"""Read-only alert watcher. Reads stream_packets from local Postgres; never calls the game server.
Usage: .venv/bin/python ops/watch.py [--once] [--interval 2]
Writes logs/alerts.jsonl and logs/status.json.
"""
import argparse, json, os, sys, time
from datetime import datetime, timezone
import psycopg

DSN = "postgresql://match@localhost:55433/spacerace_magicals"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(ROOT, "logs")
ALERTS = os.path.join(LOGS, "alerts.jsonl")
STATUS = os.path.join(LOGS, "status.json")

SPEND_THRESH = 5000.0
STALE_S = 30
DEDUPE_S = 60
LAUNCH_WORDS = ("launch_transit", "flight_playback", "launched", "orbit")
HAZ_SEV = {"warning", "alert", "critical"}
HAZ_CAT = ("impact", "fault", "collision", "conjunction")


class Watcher:
    def __init__(self, conn):
        self.conn = conn
        self.cursor = 0
        self.recent = {}          # alert text -> wall time
        self.prev_asm = {}        # assembly_id -> last assembly dict
        self.max_batt = {}        # assembly_id -> max battery seen
        self.cash_by_tick = {}    # tick -> cash (max seq pulse)
        self.receipt_ticks = set()
        self.receipts = []
        self.cash0 = None
        self.last_pulse_wall = None
        self.last_pulse_seq = 0
        self.latest = {}
        self.first_run = True

    # ---- alert output
    def emit(self, typ, msg, tick=None, seq=None):
        now = time.time()
        key = typ + "|" + msg
        for k in [k for k, t in self.recent.items() if now - t > DEDUPE_S]:
            del self.recent[k]
        if key in self.recent:
            return
        self.recent[key] = now
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "type": typ, "tick": tick, "seq": seq, "message": msg}
        with open(ALERTS, "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"[{typ}] t={tick} {msg}", flush=True)

    # ---- packet handlers
    def on_receipt(self, seq, tick, d):
        ok = d.get("ok")
        self.receipt_ticks.add(tick if tick is not None else d.get("tick"))
        self.receipts.append({"seq": seq, "tick": tick, "ok": ok, "summary": d.get("summary"),
                              "created_id": d.get("created_id")})
        self.receipts = self.receipts[-10:]
        self.emit("ACTION", f"{'ok' if ok else 'FAILED'}: {d.get('summary')}", tick, seq)

    def on_event(self, seq, tick, kind, d):
        sev = str(d.get("severity", "")).lower()
        cat = str(d.get("category", "")).lower()
        if sev in HAZ_SEV or any(c in cat for c in HAZ_CAT):
            self.emit("HAZARD", f"{kind} {cat}/{sev}: {d.get('message', '')}", tick, seq)

    def on_pulse(self, seq, tick, d):
        asms = d.get("assemblies") or []
        for a in asms:
            aid = a.get("assembly_id")
            lab = a.get("label") or aid
            p = self.prev_asm.get(aid)
            if p:
                if (p.get("health") or 0) - (a.get("health") or 0) >= 0.02:
                    self.emit("ASSET", f"{lab} health {p['health']:.3f} -> {a['health']:.3f}", tick, seq)
                if p.get("node_id") != a.get("node_id"):
                    self.emit("ASSET", f"{lab} node {p.get('node_id')} -> {a.get('node_id')}", tick, seq)
            if a.get("has_fault"):
                self.emit("ASSET", f"{lab} has_fault=true", tick, seq)
            if (a.get("bus_temp_k") or 0) > 345:
                self.emit("ASSET", f"{lab} bus_temp_k={a['bus_temp_k']}", tick, seq)
            b = a.get("battery_kwh")
            if b is not None:
                self.max_batt[aid] = max(self.max_batt.get(aid, 0), b)
                if b < 0.2 * self.max_batt[aid]:
                    self.emit("ASSET", f"{lab} battery low {b} kWh (max {self.max_batt[aid]})", tick, seq)
            self.prev_asm[aid] = a

    def check_spend(self, tick):
        """Compare cash at tick vs previous tick (using max-seq pulse per tick)."""
        prev = [t for t in self.cash_by_tick if t < tick]
        if not prev or tick not in self.cash_by_tick:
            return
        pt = max(prev)
        drop = self.cash_by_tick[pt][0] - self.cash_by_tick[tick][0]
        if drop > SPEND_THRESH and not any(t in self.receipt_ticks for t in (tick, pt + 1)
                                           ) and tick not in self.receipt_ticks:
            self.emit("UNEXPLAINED SPEND",
                      f"cash -${drop:,.0f} ({pt}->{tick}) with no receipt", tick, self.cash_by_tick[tick][1])

    def step(self):
        rows = self.conn.execute(
            "select seq, tick, kind, packet from stream_packets where seq > %s order by seq",
            (self.cursor,)).fetchall()
        first = self.first_run
        ticks_touched = set()
        # pulses: only the max-seq pulse per tick is analysed
        last_pulse = {}
        for seq, tick, kind, pkt in rows:
            if kind == "telemetry_pulse":
                last_pulse[tick] = (seq, pkt)
        for seq, tick, kind, pkt in rows:
            self.cursor = max(self.cursor, seq)
            d = pkt.get("data") or {}
            txt = (kind + " " + str(d.get("summary", ""))).lower()
            if kind == "action_receipt":
                self.on_receipt(seq, tick, d)
            elif kind == "telemetry_pulse":
                self.last_pulse_seq = max(self.last_pulse_seq, seq)
                if last_pulse[tick][0] != seq:
                    continue
                cash = d.get("cash")
                if cash is not None:
                    self.cash_by_tick[tick] = (cash, seq)
                    if self.cash0 is None:
                        self.cash0 = cash
                    ticks_touched.add(tick)
                self.on_pulse(seq, tick, d)
                self.latest = {"seq": seq, "tick": tick, "cash": cash, "debt": d.get("credit_debt"),
                               "clearance": (d.get("home_weather") or {}).get("clearance"),
                               "queue": d.get("command_queue_len"),
                               "assemblies": [{k: a.get(k) for k in
                                               ("assembly_id", "label", "node_id", "health", "fuel_t",
                                                "has_fault", "bus_temp_k", "battery_kwh", "in_transit")}
                                              for a in d.get("assemblies") or []]}
                continue
            elif kind != "assay_discovery":
                if any(w in txt for w in LAUNCH_WORDS) or kind == "flight_playback":
                    self.emit("LAUNCH", f"{kind}: {d.get('summary') or d.get('message') or ''}"[:200], tick, seq)
                self.on_event(seq, tick, kind, d)
            if kind == "action_receipt" and d.get("ok") and any(w in txt for w in LAUNCH_WORDS):
                self.emit("LAUNCH", f"{d.get('summary')}"[:200], tick, seq)
        for t in sorted(ticks_touched):
            self.check_spend(t)
        # stale feed
        now = time.time()
        if rows and any(r[2] == "telemetry_pulse" for r in rows):
            self.last_pulse_wall = now
        elif self.last_pulse_wall is None:
            self.last_pulse_wall = now
        age = now - self.last_pulse_wall
        if age > STALE_S:
            self.emit("FEED STALE", f"no new telemetry_pulse for {age:.0f}s (ingest down?)",
                      self.latest.get("tick"), None)
        self.first_run = False
        self.write_status(age)

    def write_status(self, age):
        cash = self.latest.get("cash")
        st = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "tick": self.latest.get("tick"), "cash": cash,
              "cash_delta_since_watch_start": (cash - self.cash0) if cash is not None and self.cash0 is not None else None,
              "credit_debt": self.latest.get("debt"), "clearance": self.latest.get("clearance"),
              "command_queue_len": self.latest.get("queue"),
              "assemblies": self.latest.get("assemblies", []),
              "last_receipts": self.receipts, "feed_age_s": round(age, 1), "cursor_seq": self.cursor}
        tmp = STATUS + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, indent=1)
        os.replace(tmp, STATUS)
        print(f"status tick={st['tick']} cash={cash} dCash={st['cash_delta_since_watch_start']} "
              f"feed_age={st['feed_age_s']}s asm={len(st['assemblies'])}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--replay", type=int, default=20,
                    help="on start, replay the last N packets as new (default 20)")
    a = ap.parse_args()
    os.makedirs(LOGS, exist_ok=True)
    conn = psycopg.connect(DSN, autocommit=True)
    conn.execute("set default_transaction_read_only = on")
    w = Watcher(conn)
    mx = conn.execute("select coalesce(max(seq),0) from stream_packets").fetchone()[0]
    w.cursor = max(0, mx - a.replay)
    # seed prev-state quietly with one earlier pulse so first diffs make sense
    w.step()
    while not a.once:
        time.sleep(a.interval)
        try:
            w.step()
        except psycopg.Error as e:
            print(f"db error: {e}", file=sys.stderr)
            time.sleep(5)
            conn = psycopg.connect(DSN, autocommit=True)
            w.conn = conn


if __name__ == "__main__":
    main()
