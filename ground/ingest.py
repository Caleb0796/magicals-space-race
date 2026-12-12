#!/usr/bin/env python3
"""Stream receiver (M3) + store_packet.

  .venv/bin/python ground/ingest.py                      # follow live stream (cursor polling), write PG
  .venv/bin/python ground/ingest.py --import-jsonl ground/data/packets_raw.jsonl
Falls back to ground/data/packets.jsonl while PG is down; flushed into PG when it is back.
Rows are {company_id, stream_epoch, local_recovery, source, packet}; dedup key (epoch, local_recovery, seq).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

try:
    from . import common
except ImportError:  # run as a script
    import common

FALLBACK = common.DATA / "packets.jsonl"
POLL_IDLE_S = 1.0
BACKOFF = (0.5, 1.0, 2.0)


def log(msg: str) -> None:
    print(f"[ingest {datetime.now().strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- storage

def store_packet(conn, row: dict) -> bool:
    """Insert one packet row; True if new, False if duplicate. Does not commit."""
    pkt = row["packet"]
    cur = conn.execute(
        """INSERT INTO stream_packets
             (stream_epoch, local_recovery, seq, company_id, tick, kind, packet, source)
           VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
           ON CONFLICT (stream_epoch, local_recovery, seq) DO NOTHING""",
        (
            int(row.get("stream_epoch") or 0),
            int(row.get("local_recovery") or 0),
            int(pkt["seq"]),
            row["company_id"],
            pkt.get("tick"),
            pkt.get("kind") or "unknown",
            json.dumps(pkt, separators=(",", ":")),
            row.get("source") or "unknown",
        ),
    )
    return cur.rowcount == 1


def _cursor_row(conn, company, epoch, lr):
    r = conn.execute(
        "SELECT last_seq, gaps FROM stream_cursor WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s",
        (company, epoch, lr),
    ).fetchone()
    return r


def ensure_cursor(conn, company, epoch, lr, hello=None):
    conn.execute(
        """INSERT INTO stream_cursor (company_id, stream_epoch, local_recovery, last_seq, hello)
           VALUES (%s,%s,%s,0,%s::jsonb)
           ON CONFLICT (company_id, stream_epoch, local_recovery) DO UPDATE
             SET hello = COALESCE(EXCLUDED.hello, stream_cursor.hello), updated_at = now()""",
        (company, epoch, lr, json.dumps(hello) if hello is not None else None),
    )


def record_gap(conn, company, epoch, lr, from_seq, to_seq, reason, tick=None):
    gap = {"from_seq": from_seq, "to_seq": to_seq, "reason": reason, "tick": tick,
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    conn.execute(
        """UPDATE stream_cursor SET gaps = gaps || %s::jsonb, updated_at = now()
           WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s""",
        (json.dumps([gap]), company, epoch, lr),
    )
    return gap


def advance_cursor(conn, company, epoch, lr) -> int:
    """Move last_seq forward over the contiguous run of stored packets. Returns new last_seq.
    First packets of a cursor (last_seq 0) start at the lowest stored seq (earlier ones were
    already evicted from the server window; that is recorded as a gap by the caller if known)."""
    ensure_cursor(conn, company, epoch, lr)
    last = conn.execute(
        "SELECT last_seq FROM stream_cursor WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s",
        (company, epoch, lr),
    ).fetchone()[0]
    rows = conn.execute(
        """SELECT seq FROM stream_packets WHERE stream_epoch=%s AND local_recovery=%s
           AND company_id=%s AND seq > %s ORDER BY seq""",
        (epoch, lr, company, last),
    ).fetchall()
    cur = last
    for (s,) in rows:
        if cur == 0 or s == cur + 1:
            cur = s
        else:
            break
    if cur != last:
        conn.execute(
            """UPDATE stream_cursor SET last_seq=%s, updated_at=now()
               WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s""",
            (cur, company, epoch, lr),
        )
    return cur


def write_fallback(rows: list[dict]) -> None:
    FALLBACK.parent.mkdir(parents=True, exist_ok=True)
    with open(FALLBACK, "a") as f:
        for r in rows:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")


def flush_fallback(conn) -> int:
    """Import ground/data/packets.jsonl into PG, then move it aside."""
    if not FALLBACK.exists() or FALLBACK.stat().st_size == 0:
        return 0
    n = 0
    keys = set()
    with open(FALLBACK) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if store_packet(conn, r):
                n += 1
            keys.add((r["company_id"], r["stream_epoch"], r.get("local_recovery") or 0))
    for k in keys:
        advance_cursor(conn, *k)
    conn.commit()
    FALLBACK.rename(FALLBACK.with_suffix(f".flushed.{int(time.time())}.jsonl"))
    return n


# --------------------------------------------------------------------------- import

def import_jsonl(conn, path: str, company: str, epoch: int | None, source: str = "official_demo_jsonl",
                 epoch_by_seq: list | None = None) -> dict:
    """Import raw-packet-per-line (official demo) or row-per-line ({packet:...}) files. Idempotent."""
    new = dup = bad = 0
    keys = set()
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                bad += 1  # e.g. a half-written last line while the demo is still appending
                continue
            if "packet" in obj and "seq" not in obj:
                row = obj
                row.setdefault("company_id", company)
                row.setdefault("source", source)
                if row.get("stream_epoch") is None:
                    row["stream_epoch"] = epoch or 0
            else:
                if "seq" not in obj:
                    bad += 1
                    continue
                row = {"company_id": company, "stream_epoch": epoch or 0, "local_recovery": 0,
                       "source": source, "packet": obj}
            if epoch_by_seq and "stream_epoch_explicit" not in row:
                for max_seq, ep in epoch_by_seq:   # e.g. [(352, 5)]: seq <= 352 belongs to epoch 5
                    if int(row["packet"]["seq"]) <= max_seq:
                        row["stream_epoch"] = ep
                        break
            if store_packet(conn, row):
                new += 1
            else:
                dup += 1
            keys.add((row["company_id"], int(row["stream_epoch"]), int(row.get("local_recovery") or 0)))
    for k in keys:
        advance_cursor(conn, *k)
    conn.commit()
    return {"new": new, "duplicate": dup, "bad_lines": bad}


# --------------------------------------------------------------------------- live receiver

class Receiver:
    def __init__(self, source: str = "ingest-local"):
        self.client = common.make_client(source="custom")
        self.source = source
        self.conn = None
        self.company = None
        self.epoch = None
        self.lr = 0
        self.last = 0          # contiguous cursor in memory (mirrors DB)
        self.backoff_i = 0
        self.stored = 0

    # -- db
    def db(self):
        if self.conn is not None and not self.conn.closed:
            return self.conn
        try:
            self.conn = common.connect()
            n = flush_fallback(self.conn)
            if n:
                log(f"flushed {n} fallback packets into PG")
            return self.conn
        except Exception as e:  # PG down
            self.conn = None
            log(f"PG unavailable ({type(e).__name__}); using {FALLBACK.name}")
            return None

    def load_state(self, conn, probe):
        """Pick cursor for the server's current epoch."""
        epoch = int(probe.get("stream_epoch") or 0)
        lr = 0
        if conn is not None:
            r = conn.execute(
                """SELECT stream_epoch, local_recovery, last_seq FROM stream_cursor WHERE company_id=%s
                   ORDER BY stream_epoch DESC, local_recovery DESC LIMIT 1""", (self.company,)
            ).fetchone()
            if r and r[0] == epoch:
                lr, self.last = r[1], r[2]
            elif r and r[0] > epoch:
                log(f"WARNING stored epoch {r[0]} > server epoch {epoch}; treating as new recovery")
                lr = r[1] + 1
                self.last = 0
            else:
                self.last = 0 if not r or r[0] != epoch else r[2]
        self.epoch, self.lr = epoch, lr

    def poll(self, after):
        try:
            self.backoff_i = 0
            return self.client.poll_stream(after_seq=after, limit=1000)
        except Exception as e:
            d = BACKOFF[min(self.backoff_i, len(BACKOFF) - 1)]
            self.backoff_i += 1
            log(f"poll failed ({str(e)[:120]}); retry in {d}s")
            time.sleep(d)
            return None

    def run(self, max_seconds: float | None = None):
        t_end = time.time() + max_seconds if max_seconds else None
        # identify the company without printing anything secret
        while self.company is None:
            try:
                w = self.client.whoami()
                self.company = w["company_id"]
                log(f"whoami ok: {self.company} tick={w.get('tick')} latest_seq={w.get('stream_latest_seq')}")
            except Exception as e:
                log(f"whoami failed ({str(e)[:100]}); retry")
                time.sleep(1.0)
        started = False
        while t_end is None or time.time() < t_end:
            conn = self.db()
            if not started:
                probe = self.poll(0 if self.last == 0 else self.last)
                if probe is None:
                    continue
                self.load_state(conn, probe)
                started = True
                log(f"start epoch={self.epoch} lr={self.lr} cursor={self.last} server latest={probe.get('latest_seq')} min={probe.get('min_available_seq')}")
                if conn is not None:
                    ensure_cursor(conn, self.company, self.epoch, self.lr,
                                  {k: v for k, v in probe.items() if k != "packets"})
                    conn.commit()
            resp = self.poll(self.last)
            if resp is None:
                continue
            try:
                self.handle(conn, resp)
            except Exception as e:
                if conn is not None and getattr(e, "__class__", None).__module__.startswith("psycopg"):
                    log(f"PG error {type(e).__name__}; falling back")
                    try:
                        conn.close()
                    except Exception:
                        pass
                    self.conn = None
                    # re-handle into the fallback file, without cursor advance from DB
                    self.handle(None, resp)
                else:
                    raise
            if not resp.get("has_more"):
                time.sleep(POLL_IDLE_S)

    def handle(self, conn, resp):
        epoch = int(resp.get("stream_epoch") or 0)
        latest = int(resp.get("latest_seq") or 0)
        minav = int(resp.get("min_available_seq") or 0)
        tick = resp.get("current_tick")
        hello = {k: v for k, v in resp.items() if k != "packets"}

        # epoch change, or same-epoch regression -> new cursor row, replay from 0
        if epoch != self.epoch or latest < self.last:
            reason = "epoch_change" if epoch != self.epoch else "seq_regression"
            log(f"{reason}: epoch {self.epoch}->{epoch}, latest {latest} < cursor {self.last}" if reason == "seq_regression"
                else f"{reason}: epoch {self.epoch}->{epoch}")
            if epoch != self.epoch:
                self.lr = 0
            else:
                self.lr += 1
            self.epoch = epoch
            self.last = 0
            if conn is not None:
                ensure_cursor(conn, self.company, self.epoch, self.lr, hello)
                record_gap(conn, self.company, self.epoch, self.lr, 0, 0, reason, tick)
                conn.commit()
            return  # next poll replays with after_seq=0

        # hole before the oldest retained packet -> record, jump
        if minav > self.last + 1 and self.last > 0:
            log(f"GAP seq {self.last + 1}..{minav - 1} evicted from server window")
            if conn is not None:
                record_gap(conn, self.company, self.epoch, self.lr, self.last + 1, minav - 1, "evicted", tick)
                conn.execute(
                    "UPDATE stream_cursor SET last_seq=%s, updated_at=now() WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s",
                    (minav - 1, self.company, self.epoch, self.lr))
                conn.commit()
            self.last = minav - 1
            return  # re-poll from after_seq = min_available_seq - 1

        pkts = resp.get("packets") or []
        rows = [{"company_id": self.company, "stream_epoch": self.epoch, "local_recovery": self.lr,
                 "source": self.source, "packet": p} for p in pkts]
        if not rows:
            if conn is not None:
                ensure_cursor(conn, self.company, self.epoch, self.lr, hello)
                conn.commit()
            return
        if conn is None:
            write_fallback(rows)
            # in-memory contiguous advance
            for r in rows:
                s = int(r["packet"]["seq"])
                if self.last == 0 or s == self.last + 1:
                    self.last = s
            self.stored += len(rows)
            return
        new = sum(1 for r in rows if store_packet(conn, r))
        if self.last == 0:
            ensure_cursor(conn, self.company, self.epoch, self.lr, hello)
        self.last = advance_cursor(conn, self.company, self.epoch, self.lr)
        # holes inside a page (not at the edge): record once, keep going
        seqs = sorted(int(p["seq"]) for p in pkts)
        if seqs and self.last < seqs[-1]:
            nxt = next(s for s in seqs if s > self.last)
            log(f"GAP inside page: {self.last + 1}..{nxt - 1}")
            record_gap(conn, self.company, self.epoch, self.lr, self.last + 1, nxt - 1, "hole_in_page", tick)
            self.last = advance_cursor_force(conn, self.company, self.epoch, self.lr, nxt)
        conn.execute("UPDATE stream_cursor SET hello=%s::jsonb, updated_at=now() WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s",
                     (json.dumps(hello), self.company, self.epoch, self.lr))
        conn.commit()
        self.stored += new
        if new:
            kinds = {}
            for p in pkts:
                kinds[p.get("kind")] = kinds.get(p.get("kind"), 0) + 1
            log(f"+{new} packets seq<= {self.last} tick={tick} {kinds}")


def advance_cursor_force(conn, company, epoch, lr, to_seq):
    """Jump cursor over a recorded gap to to_seq, then continue contiguously."""
    conn.execute("UPDATE stream_cursor SET last_seq=%s WHERE company_id=%s AND stream_epoch=%s AND local_recovery=%s",
                 (to_seq - 1, company, epoch, lr))
    return advance_cursor(conn, company, epoch, lr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--import-jsonl", metavar="FILE")
    ap.add_argument("--epoch", type=int, default=None, help="epoch for raw JSONL (default: ask server cursor)")
    ap.add_argument("--epoch-by-seq", default=None, help="raw JSONL has no epochs: 'MAXSEQ:EPOCH,...' (seq<=MAXSEQ -> EPOCH)")
    ap.add_argument("--company", default=None)
    ap.add_argument("--seconds", type=float, default=None, help="stop after N seconds (tests)")
    ap.add_argument("--source", default="ingest-local")
    a = ap.parse_args()

    if a.import_jsonl:
        client = common.make_client(source="custom")
        company = a.company or client.whoami()["company_id"]
        epoch = a.epoch
        if epoch is None:
            epoch = int(client.poll_stream(after_seq=10**12, limit=1).get("stream_epoch") or 0)
        conn = common.connect()
        ebs = [tuple(int(x) for x in t.split(":")) for t in a.epoch_by_seq.split(",")] if a.epoch_by_seq else None
        res = import_jsonl(conn, a.import_jsonl, company, epoch, epoch_by_seq=ebs)
        log(f"import {a.import_jsonl}: {res} (company={company} epoch={epoch})")
        return
    Receiver(a.source).run(a.seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
