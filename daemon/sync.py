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

import importlib.util
import json
import subprocess
from pathlib import Path
from urllib.parse import quote

import psycopg

REPO = Path(__file__).resolve().parent.parent


def _sfa():
    spec = importlib.util.spec_from_file_location("ops_sync_from_azure", REPO / "ops" / "sync_from_azure.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


class AzureSync:
    """Callable sync(conn) -> {"azure_rows", "new_rows", "max_tick", "epoch_moved"}. Raises on failure."""

    def __init__(self):
        m = _sfa()
        self.host, self.company = m.AZ_HOST, m.COMPANY
        self._dsn = None

    def _dsn_get(self) -> str:
        if self._dsn is None:
            pw = subprocess.run(["security", "find-generic-password", "-a", "ground", "-s", "hackathon-pg", "-w"],
                                capture_output=True, text=True, check=True, timeout=20).stdout.strip()
            self._dsn = f"postgresql://ground:{quote(pw, safe='')}@{self.host}:5432/postgres?sslmode=require"
        return self._dsn

    def __call__(self, conn) -> dict:
        ing = _ingest()
        since = conn.execute("SELECT coalesce(max(tick), 0) FROM stream_packets").fetchone()[0] - 2
        with psycopg.connect(self._dsn_get(), connect_timeout=15, options="-c statement_timeout=20000") as az:
            az.execute("SET TRANSACTION READ ONLY")
            rows = az.execute("SELECT stream_epoch, data FROM cloud_feed WHERE tick >= %s ORDER BY stream_epoch, seq",
                              (since,)).fetchall()
        new = 0
        for epoch, pkt in rows:
            if isinstance(pkt, str):
                pkt = json.loads(pkt)
            new += ing.store_packet(conn, {"company_id": self.company, "stream_epoch": epoch, "local_recovery": 0,
                                           "source": "azure", "packet": pkt})
        if not conn.autocommit:
            conn.commit()
        moved = follow_epoch(conn, company_id(conn, self.company))
        last = conn.execute("SELECT max(tick) FROM stream_packets").fetchone()[0]
        return {"azure_rows": len(rows), "new_rows": new, "max_tick": last, "epoch_moved": moved}


class LocalFeed:
    """MagicalS live-mode feed check. Packets reach stream_packets through the local ingest
    (ground/ingest.py: $0 cursor polling of OUR OWN company stream). This callable never calls the game
    server and never touches Azure; it only reports what the ingest stored and flags a new stream epoch.
    Same return shape as AzureSync."""

    def __init__(self):
        self._n = None
        self._epoch = None

    def __call__(self, conn) -> dict:
        n, last, ep = conn.execute(
            "SELECT count(*), max(tick), max(stream_epoch) FROM stream_packets").fetchone()
        new = 0 if self._n is None else n - self._n
        moved = None
        if ep is not None and self._epoch is not None and ep > self._epoch:
            moved = {"from": self._epoch, "to": int(ep)}
        self._n, self._epoch = n, (int(ep) if ep is not None else self._epoch)
        follow_epoch(conn, company_id(conn) or "")      # no-op when the ingest already wrote the cursor row
        return {"azure_rows": 0, "new_rows": new, "max_tick": last, "epoch_moved": moved}
