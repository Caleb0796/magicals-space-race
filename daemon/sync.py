"""Live-mode ledger refresh: copy the Azure mirror (cloud_feed) into local stream_packets.

Same reads as ops/sync_from_azure.py (our own Azure Postgres, read-only transaction; NEVER the game
server; host + company constants are taken from that file), plus what an unattended loop needs:
  - the Keychain password is read once per process (20 s timeout) and kept in memory only, never printed
  - connect/statement timeouts, so a slow Azure cannot hang the daemon
  - a stream_cursor row for a new stream epoch (ingest.ensure_cursor), so ground/send_batch.py's
    stream_position follows the new epoch and keeps claiming receipts (it reads the newest cursor row).
Call at most once per ~10 ticks (owner cost rule).
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import psycopg

REPO = Path(__file__).resolve().parent.parent




def _ingest():
    import sys
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from ground import ingest
    return ingest


def company_id(conn, default: str | None = None) -> str:
    r = conn.execute("SELECT value->>'company_id' FROM meta WHERE key = 'env'").fetchone()
    return (r[0] if r and r[0] else None) or default


def follow_epoch(conn, company: str) -> dict | None:
    """If packets exist for an epoch newer than every stream_cursor row: add its cursor row so
    send_batch.stream_position moves to it. Returns {"from", "to"} when it moved, else None."""
    ing = _ingest()
    top_pkt = conn.execute("SELECT max(stream_epoch) FROM stream_packets").fetchone()[0]
    top_cur = conn.execute("SELECT max(stream_epoch) FROM stream_cursor").fetchone()[0]
    if top_pkt is None or (top_cur is not None and top_pkt <= top_cur):
        return None
    ing.ensure_cursor(conn, company, int(top_pkt), 0)
    if not conn.autocommit:
        conn.commit()
    return {"from": top_cur, "to": int(top_pkt)}



class LocalFeed:
    """MagicalS live-mode feed check. Packets reach stream_packets through the local ingest
    (ground/ingest.py: $0 cursor polling of OUR OWN company stream). This callable never calls the game
    server and never touches Azure; it only reports what the ingest stored and flags a new stream epoch.
    Same return shape as AzureSync."""

    def __init__(self):
        self._n = None
        self._epoch = None

    def __call__(self, conn) -> dict:
        age = conn.execute("SELECT extract(epoch FROM now() - max(received_at)) FROM stream_packets "
                           "WHERE kind = 'telemetry_pulse'").fetchone()[0]
        if age is None or float(age) > 30.0:
            raise RuntimeError(f"local feed stale: newest telemetry_pulse arrived {age} s ago (ingest down?)")
        n, last, ep = conn.execute(
            "SELECT count(*), max(tick), max(stream_epoch) FROM stream_packets").fetchone()
        new = 0 if self._n is None else n - self._n
        moved = None
        if ep is not None and self._epoch is not None and ep > self._epoch:
            moved = {"from": self._epoch, "to": int(ep)}
        self._n, self._epoch = n, (int(ep) if ep is not None else self._epoch)
        follow_epoch(conn, company_id(conn) or "")      # no-op when the ingest already wrote the cursor row
        return {"azure_rows": 0, "new_rows": new, "max_tick": last, "epoch_moved": moved}
