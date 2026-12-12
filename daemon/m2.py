"""M2 glue: budget reservation + ground/send_batch.py (the only sender). No sending, retry or receipt
matching is reimplemented here; send_batch.send_batch / send_batch.tick own all of that.

submit(conn, task_id=..., step=..., action=..., quote_usd=...)  reserve (if paid) -> send_batch
tick(conn, tick)                                                 send_batch.tick -> money follow-up -> settle
Reservation key = 'm2:' + idem_key, so one batch <-> one reservation.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

try:
    from . import budget, safeguards
except ImportError:
    import budget  # type: ignore
    import safeguards  # type: ignore

REPO = Path(__file__).resolve().parent.parent


def _sb():
    """Lazy import of the data line's sender (ground/send_batch.py)."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    return importlib.import_module("ground.send_batch")


def _idle(conn) -> None:
    """send_batch commits on the shared connection; finish any read-only implicit transaction so the
    budget functions get an idle connection."""
    import psycopg

    if not conn.autocommit and conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
        conn.commit()


def idem_key(task_id: str, step: str, sub: str | None = None, attempt: int = 1) -> str:
    """One-shot step key: task + step + commodity/split index + attempt (plan §9). No agent names."""
    parts = [task_id, step] + ([sub] if sub else []) + [f"a{int(attempt)}"]
    return ":".join(parts)


def batch(conn, key: str) -> dict | None:
    r = conn.execute(
        """SELECT id, idem_key, task_id, step, state, actions, receipts, receipt_tick, last_send_tick,
                  first_send_tick, note FROM action_batches WHERE idem_key = %s""", (key,)).fetchone()
    if r is None:
        return None
    cols = ("id idem_key task_id step state actions receipts receipt_tick last_send_tick "
            "first_send_tick note").split()
    return dict(zip(cols, r))


def last_receipt(b: dict | None) -> dict | None:
    """Latest claimed action_receipt data of a batch (ok, summary, created_id, tick) or None."""
    if not b:
        return None
    for e in reversed(b.get("receipts") or []):
        if e.get("kind") == "action_receipt":
            return e.get("data") or {}
    return None


def submit(conn, *, task_id: str, step: str, action: dict, quote_usd: float | None = 0.0,
           sub: str | None = None, attempt: int = 1, writer: str = "daemon", client=None,
           tick: int | None = None) -> dict:
    """Reserve (paid actions) then send one action through send_batch. Returns send_batch's dict plus
    reservation_id; {'state': 'REFUSED', 'reason': ...} if the budget refuses (nothing sent)."""
    key = idem_key(task_id, step, sub, attempt)
    rid = None
    if quote_usd is None or quote_usd > 0:
        _idle(conn)
        # Safeguard A: server's real balance (newest pulse) + spend outside our ledger in the hour.
        cash = safeguards.refresh_cash(conn)
        ext = safeguards.hour_external(conn, tick if tick is not None else (cash["tick"] or 0))
        _idle(conn)
        r = budget.reserve(conn, f"m2:{key}", quote_usd, "action", tick=tick, ref=key,
                           note=f"{task_id} {step} {action.get('kind')}", extra_hour_usd=ext)
        if isinstance(r, str):
            return {"state": "REFUSED", "idem_key": key, "reason": f"budget:{r}"}
        rid = r
    res = _sb().send_batch(conn, key, [action], writer=writer, client=client, tick=tick,
                           task_id=task_id, step=step, est_spend_usd=float(quote_usd or 0))
    res["reservation_id"] = rid
    if rid is not None and res.get("state") in ("REFUSED", "LOCKED") and batch(conn, key) is None:
        _idle(conn)
        budget.release(conn, rid, f"not sent: {res.get('reason')}")   # provably never sent
    return res


def follow_money(conn) -> dict:
    """For batches with an open 'm2:' reservation: REJECTED (400, not enqueued) -> release;
    RECEIPT_OK / RECEIPT_FAIL -> record the charge at the receipt tick (conservative: a failed receipt
    keeps the quote held until a newer cash reading); then settle what newer cash covers."""
    rows = conn.execute(
        """SELECT r.id, b.state, COALESCE(b.receipt_tick, b.last_send_tick), r.charge_tick
             FROM budget_reservations r JOIN action_batches b ON r.key = 'm2:' || b.idem_key
            WHERE r.status = 'open' AND b.state IN ('REJECTED','RECEIPT_OK','RECEIPT_FAIL')""").fetchall()
    _idle(conn)
    out = {"released": [], "charged": [], "settled": []}
    for rid, state, rtick, ctick in rows:
        if state == "REJECTED":
            budget.release(conn, rid, "batch REJECTED (400, not enqueued)")
            out["released"].append(rid)
        elif ctick is None and rtick is not None:
            budget.record_charge(conn, rid, rtick)
            out["charged"].append(rid)
    out["settled"] = budget.settle_ready(conn)
    return out


def tick(conn, tick: int, *, writer: str = "daemon", client=None) -> dict:
    """Per-tick M2 work for the lock holder: send_batch.tick (claims, same-key resends, reconcile),
    then reservation follow-up."""
    res = _sb().tick(conn, tick, client=client, writer=writer)
    res["money"] = follow_money(conn)
    return res
