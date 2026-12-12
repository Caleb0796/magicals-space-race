"""Budget guardrails (plan §6 item 11, §12 item 1, A6).

One shared spendable balance for every paid entry point (orders and stands):
    spendable = latest confirmed cash - open reservations - this quote  >= floor
plus the team rolling one-hour cap (paid + open within ceil(3,600,000 / tick_ms) ticks) and the
cumulative stand fund (flight + site stands, paid + open, <= 30,000).

State:
  meta['budget'] (JSONB, one row)  -- floor, caps, latest cash + its tick, latest tick, tick_ms, endgame
  budget_reservations              -- daemon/schema_daemon.sql

Concurrency: every mutation runs in ONE short transaction that first takes
`SELECT ... FROM meta WHERE key='budget' FOR UPDATE`, then reads/writes, then commits. The caller's
connection must be idle (no open transaction) so the commit really releases the row lock before any
HTTP call. Use psycopg.connect(dsn, autocommit=True). Session advisory locks survive the commit.

Typical flow (before J4, main):  ensure_row -> set_params(hourly_cap_usd=...) -> note_cash(whoami)
  -> reserve -> send -> record_charge / release -> note_cash(newer whoami) -> settle
"""
from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

KINDS = ("flight_stand", "site_stand", "action")
STAND_KINDS = ("flight_stand", "site_stand")
BUDGET_KEY = "budget"

DEFAULT_ROW = {
    "floor_usd": 500_000,          # plan §6.11 (button range 200k..2M)
    "hourly_cap_usd": None,        # plan §12.1: main writes 2 x (rocket + full refuel); unset => refuse
    "stand_cap_usd": 30_000,       # cumulative stand fund (paid + open)
    "cash_usd": None,              # latest confirmed cash (whoami / telemetry_pulse, newer tick wins)
    "cash_tick": None,
    "cash_source": None,
    "tick": None,                  # latest known server tick
    "tick_ms": 2500,               # re-read /v1/health; never hardcode
    "match_end_tick": 10080,       # scoring moment tick (world end unless organizer says otherwise)
    "endgame_mode": "sell_repay_only",   # or value_gated
    "endgame_window_ticks": None,  # None => ceil(3,600,000 / tick_ms)
}

FLOOR_MIN, FLOOR_MAX = 200_000, 2_000_000
HOURLY_MAX = 10_000_000


class BudgetError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers

def _ensure_idle(conn) -> None:
    st = conn.info.transaction_status
    if st != psycopg.pq.TransactionStatus.IDLE:
        raise BudgetError(
            "budget needs an idle connection (use autocommit=True or commit first); "
            f"transaction_status={st.name}"
        )


def _num(x) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def hour_ticks(tick_ms) -> int:
    return math.ceil(3_600_000 / float(tick_ms))


def endgame_window(row: dict) -> tuple[int, int]:
    """(start_tick, end_tick) of the endgame window, computed from tick_ms (never a constant)."""
    w = row.get("endgame_window_ticks") or hour_ticks(row.get("tick_ms") or 2500)
    end = int(row.get("match_end_tick") or 10080)
    return end - int(w), end


def _lock_row(cur) -> dict | None:
    cur.execute("SELECT value FROM meta WHERE key = %s FOR UPDATE", (BUDGET_KEY,))
    r = cur.fetchone()
    return dict(r[0]) if r else None


def _write_row(cur, row: dict) -> None:
    cur.execute(
        "UPDATE meta SET value = %s, updated_at = now() WHERE key = %s", (Jsonb(row), BUDGET_KEY)
    )


def _usage(cur, tick: int, row: dict) -> dict:
    """Sums under the held budget-row lock. Amount of a row = actual fee if known, else quote."""
    win = hour_ticks(row.get("tick_ms") or 2500)
    cur.execute(
        """
        SELECT
          COALESCE(SUM(COALESCE(fee_charged_usd, usd)) FILTER (WHERE status = 'open'), 0),
          COALESCE(SUM(COALESCE(fee_charged_usd, usd)) FILTER (
              WHERE status = 'open'
                 OR (status = 'settled' AND COALESCE(charge_tick, created_tick) > %s)), 0),
          COALESCE(SUM(COALESCE(fee_charged_usd, usd)) FILTER (
              WHERE status IN ('open','settled') AND kind IN ('flight_stand','site_stand')), 0)
        FROM budget_reservations
        """,
        (tick - win,),
    )
    open_usd, hour_usd, stand_usd = cur.fetchone()
    return {"open_usd": float(open_usd), "hour_usd": float(hour_usd),
            "stand_usd": float(stand_usd), "hour_window_ticks": win}


# ---------------------------------------------------------------- row management

def ensure_row(conn, **overrides) -> dict:
    """Create meta['budget'] with defaults if missing (existing values are kept). Returns the row."""
    _ensure_idle(conn)
    row = dict(DEFAULT_ROW)
    row.update(overrides)
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                (BUDGET_KEY, Jsonb(row)),
            )
            cur.execute("SELECT value FROM meta WHERE key = %s", (BUDGET_KEY,))
            return dict(cur.fetchone()[0])


def get_row(conn) -> dict | None:
    with conn.cursor() as cur:
        cur.execute("SELECT value FROM meta WHERE key = %s", (BUDGET_KEY,))
        r = cur.fetchone()
    if conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS and not conn.autocommit:
        conn.rollback()
    return dict(r[0]) if r else None


def set_params(conn, **kv) -> dict:
    """Change guardrail params with bounds (floor 200k..2M, hourly cap 0..10M, mode enum)."""
    allowed = {"floor_usd", "hourly_cap_usd", "stand_cap_usd", "tick_ms", "match_end_tick",
               "endgame_mode", "endgame_window_ticks"}
    bad = set(kv) - allowed
    if bad:
        raise BudgetError(f"unknown budget params: {sorted(bad)}")
    if "floor_usd" in kv and not (FLOOR_MIN <= float(kv["floor_usd"]) <= FLOOR_MAX):
        raise BudgetError("floor_usd out of 200,000..2,000,000")
    if kv.get("hourly_cap_usd") is not None and not (0 <= float(kv["hourly_cap_usd"]) <= HOURLY_MAX):
        raise BudgetError("hourly_cap_usd out of 0..10,000,000")
    if "endgame_mode" in kv and kv["endgame_mode"] not in ("sell_repay_only", "value_gated"):
        raise BudgetError("endgame_mode must be sell_repay_only or value_gated")
    if kv.get("endgame_window_ticks") is not None and not (1 <= int(kv["endgame_window_ticks"]) <= 7200):
        raise BudgetError("endgame_window_ticks out of 1..7200")
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            row = _lock_row(cur)
            if row is None:
                raise BudgetError("no meta['budget'] row; call ensure_row first")
            row.update(kv)
            _write_row(cur, row)
            return row


def note_cash(conn, cash_usd, tick: int, source: str = "whoami") -> bool:
    """Record a confirmed cash reading. Only moves forward: ignored unless tick > stored cash_tick.
    Also advances the stored latest tick. Returns True if the cash reading was taken."""
    cash = _num(cash_usd)
    if cash is None or tick is None:
        raise BudgetError("note_cash needs a numeric cash_usd and a tick")
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            row = _lock_row(cur)
            if row is None:
                raise BudgetError("no meta['budget'] row; call ensure_row first")
            took = row.get("cash_tick") is None or int(tick) > int(row["cash_tick"])
            if took:
                row.update(cash_usd=cash, cash_tick=int(tick), cash_source=source)
                cur.execute("SELECT now()")
                row["cash_noted_at"] = cur.fetchone()[0].isoformat()
            if row.get("tick") is None or int(tick) > int(row["tick"]):
                row["tick"] = int(tick)
            _write_row(cur, row)
            return took


def note_tick(conn, tick: int) -> None:
    """Advance the stored latest server tick (forward only)."""
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            row = _lock_row(cur)
            if row is None:
                raise BudgetError("no meta['budget'] row; call ensure_row first")
            if row.get("tick") is None or int(tick) > int(row["tick"]):
                row["tick"] = int(tick)
                _write_row(cur, row)


# ---------------------------------------------------------------- reserve / settle

def _reserve_locked(cur, row: dict | None, key: str, usd, kind: str, tick: int | None,
                    ref: str | None = None, note: str | None = None, extra_hour_usd: float = 0.0):
    """Core check + insert. Caller holds the budget-row lock in `cur`'s transaction.
    Returns (reservation_id, None) or (None, refusal_reason)."""
    if row is None:
        return None, "no_budget_row"
    if kind not in KINDS:
        return None, f"bad_kind:{kind}"
    if not key:
        return None, "no_key"
    cur.execute("SELECT id, status, closed_reason FROM budget_reservations WHERE key = %s", (key,))
    ex = cur.fetchone()
    reopen = None
    if ex:
        if ex[1] == "released" and (ex[2] or "").startswith("not sent"):
            reopen = ex[0]                          # provably never sent: may be held again (normal checks)
        elif ex[1] == "released":
            return None, "key_released_use_new_attempt_key"
        else:
            return ex[0], None                      # same key => same reservation
    q = _num(usd)
    if q is None or q < 0:
        return None, "no_quote"                     # missing quote is never treated as 0
    t = tick if tick is not None else row.get("tick")
    if t is None:
        return None, "no_tick"
    t = int(t)
    if q > 0:
        cash = _num(row.get("cash_usd"))
        if cash is None:
            return None, "no_cash_evidence"
        start, end = endgame_window(row)
        if start <= t and row.get("endgame_mode", "sell_repay_only") == "sell_repay_only":
            return None, "endgame_sell_repay_only"
        cap = _num(row.get("hourly_cap_usd"))
        if cap is None:
            return None, "hourly_cap_unset"
        u = _usage(cur, t, row)
        floor = float(row.get("floor_usd") or DEFAULT_ROW["floor_usd"])
        if cash - u["open_usd"] - q < floor:
            return None, (f"below_floor: cash {cash:.2f} - open {u['open_usd']:.2f} - quote {q:.2f}"
                          f" < floor {floor:.0f}")
        ext = float(extra_hour_usd or 0.0)    # spending outside this ledger (safeguards.hour_external)
        if u["hour_usd"] + ext + q > cap:
            return None, (f"hourly_cap: used {u['hour_usd']:.2f} + external {ext:.2f} + {q:.2f}"
                          f" > {cap:.2f}")
        if kind in STAND_KINDS:
            scap = float(row.get("stand_cap_usd") or DEFAULT_ROW["stand_cap_usd"])
            if u["stand_usd"] + q > scap:
                return None, f"stand_fund: used {u['stand_usd']:.2f} + {q:.2f} > {scap:.2f}"
    if reopen is not None:
        cur.execute(
            """UPDATE budget_reservations SET status = 'open', kind = %s, usd = %s, created_tick = %s,
                      charge_tick = NULL, charged_at = NULL, fee_charged_usd = NULL, closed_at = NULL,
                      closed_reason = NULL, note = %s WHERE id = %s RETURNING id""",
            (kind, Decimal(str(q)), t, note, reopen))
        return cur.fetchone()[0], None
    cur.execute(
        """INSERT INTO budget_reservations (key, kind, usd, created_tick, ref, note)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
        (key, kind, Decimal(str(q)), t, ref, note),
    )
    return cur.fetchone()[0], None


def reserve(conn, key: str, usd, kind: str, *, tick: int | None = None, ref: str | None = None,
            note: str | None = None, extra_hour_usd: float = 0.0):
    """Reserve `usd` under idempotency `key`. kind in flight_stand | site_stand | action.
    extra_hour_usd: spend outside this ledger in the rolling hour (counts toward the hourly cap).
    Returns the reservation id (int) or a refusal reason (str). Same key returns the same id."""
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            row = _lock_row(cur)
            rid, why = _reserve_locked(cur, row, key, usd, kind, tick, ref, note, extra_hour_usd)
    return rid if why is None else why


def record_charge(conn, reservation_id: int, charge_tick: int, fee_usd=None, _cur=None) -> None:
    """Evidence of a charge (200 stand response / receipt). Keeps the reservation open until a cash
    reading with a later tick covers it (settle). fee_usd None => the quote keeps counting."""
    def _do(cur):
        cur.execute(
            """UPDATE budget_reservations
                  SET charge_tick = %s, charged_at = now(),
                      fee_charged_usd = COALESCE(%s, fee_charged_usd)
                WHERE id = %s AND status = 'open'""",
            (int(charge_tick), None if _num(fee_usd) is None else Decimal(str(_num(fee_usd))),
             reservation_id),
        )
    if _cur is not None:
        return _do(_cur)
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            _lock_row(cur)
            _do(cur)


def release(conn, reservation_id: int, reason: str, _cur=None) -> None:
    """Explicit refusal confirmed not charged (400/402/429/refunded 503). Frees the hold at once."""
    sql = """UPDATE budget_reservations
                SET status = 'released', fee_charged_usd = 0, closed_at = now(), closed_reason = %s
              WHERE id = %s AND status = 'open'"""
    if _cur is not None:
        _cur.execute(sql, (reason, reservation_id))
        return
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            _lock_row(cur)
            cur.execute(sql, (reason, reservation_id))


def settle(conn, reservation_id: int) -> dict:
    """Close a charged reservation once cash evidence covers it: stored cash_tick > charge_tick and the
    cash was noted after the charge was recorded. Otherwise leave it open.
    Returns {'settled': bool, 'status': ..., 'reason': ...}."""
    _ensure_idle(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            row = _lock_row(cur) or {}
            cur.execute(
                "SELECT status, charge_tick, charged_at FROM budget_reservations WHERE id = %s FOR UPDATE",
                (reservation_id,),
            )
            r = cur.fetchone()
            if r is None:
                return {"settled": False, "status": None, "reason": "no_such_reservation"}
            status, charge_tick, charged_at = r
            if status != "open":
                return {"settled": status == "settled", "status": status, "reason": "already_closed"}
            if charge_tick is None:
                return {"settled": False, "status": status, "reason": "charge_not_recorded"}
            ct = row.get("cash_tick")
            if ct is None or int(ct) <= int(charge_tick):
                return {"settled": False, "status": status,
                        "reason": f"cash_tick {ct} not after charge_tick {charge_tick}"}
            noted = row.get("cash_noted_at")
            if (noted is not None and charged_at is not None
                    and datetime.fromisoformat(noted) <= charged_at):
                return {"settled": False, "status": status, "reason": "cash noted before charge"}
            cur.execute(
                """UPDATE budget_reservations SET status = 'settled', closed_at = now(), closed_reason = %s
                    WHERE id = %s""",
                (f"cash_tick {ct} > charge_tick {charge_tick}", reservation_id),
            )
            return {"settled": True, "status": "settled", "reason": None}


def settle_ready(conn) -> list[int]:
    """Settle every open reservation whose charge is covered by the latest cash. Returns settled ids."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM budget_reservations WHERE status = 'open' AND charge_tick IS NOT NULL")
        ids = [r[0] for r in cur.fetchall()]
    if not conn.autocommit and conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
        conn.rollback()
    return [i for i in ids if settle(conn, i)["settled"]]


def status(conn, tick: int | None = None) -> dict:
    """Read-only summary for dashboards / reports (no lock)."""
    row = get_row(conn)
    if row is None:
        return {"row": None}
    t = tick if tick is not None else (row.get("tick") or 0)
    with conn.cursor() as cur:
        u = _usage(cur, int(t), row)
    if not conn.autocommit and conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
        conn.rollback()
    cash = _num(row.get("cash_usd"))
    floor = float(row.get("floor_usd") or 0)
    start, end = endgame_window(row)
    return {"row": row, **u,
            "spendable_above_floor": None if cash is None else cash - u["open_usd"] - floor,
            "endgame_start_tick": start, "endgame_end_tick": end}
