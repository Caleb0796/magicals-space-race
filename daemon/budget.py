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


# ---------------------------------------------------------------- action quotes (zero-g route)
# One entry point for every costed kind: quote_action(action, catalog=None, conn=None) -> float | None.
# None = no quote => reserve()/send_batch refuse (a missing quote is never 0).

FREE_KINDS = ("register_blueprint", "upload_site_autonomy", "bind_site_autonomy", "upload_flight_software",
              "bind_flight_software", "deploy_kit", "transfer_cargo", "set_peering_policy", "set_policy",
              "refuel_assembly", "launch_transit", "scrap_assembly",
              # trade route (research/trade/licensing.md): listings, tariffs and license accepts cost $0
              # (an accepted software_license escrows nothing of ours; send_batch refuses every other term)
              "publish_service_listing", "cancel_listing", "accept_p2p_contract", "set_earth_pad_tariff",
              "cancel_market_order")   # releases escrow; costs $0
COSTED_KINDS = ("spot_trade", "build_assembly", "earth_surface_transfer", "post_market_order")


def _config():
    try:
        from . import config
    except ImportError:
        import config  # type: ignore
    return config


def _cat(catalog):
    return catalog if catalog is not None else _config().load_catalog_latest()


def _ceil_cents(x: float) -> float:
    return math.ceil(round(x * 100.0, 6)) / 100.0


def quote_spot_buy(catalog: dict | None, commodity: str, tonnes, node_id: str | None = None) -> float | None:
    """Conservative spot BUY quote (SKILL_live 4.3 item 4):
        tonnes x mid x 1.07 (ask) x exp(k x tonnes) (AMM; end-of-trade price >= the integrated average)
    mid = max(spot_prices_by_hub[node][c], spot_prices_earth[c] x spaceport mult). The hub mid already carries the
    regional mult (silicon 1656 = 1800 x 0.92), so the mult is applied once, never twice.
    k = 0.00026 for lox/lh2/rp1/lch4, 0.0052 otherwise. mult = propellant_cost_mult for propellants+xenon,
    manufacturing_cost_mult otherwise. Checked >= real fills at Esrange t2675 ($132 lox, $297 lch4, $548 lh2)."""
    cfg = _config()
    t = _num(tonnes)
    if not catalog or t is None or t <= 0:
        return None
    sp_id = cfg.HOME if node_id in (None, "earth") else node_id
    earth = _num((catalog.get("spot_prices_earth") or {}).get(commodity))
    hub = _num(((catalog.get("spot_prices_by_hub") or {}).get(sp_id) or {}).get(commodity))
    sp = cfg.spaceport(catalog, sp_id)
    key = "propellant_cost_mult" if commodity in cfg.PROPELLANT_MULT_CLASS else "manufacturing_cost_mult"
    mult = _num(sp.get(key))
    cands = [p for p in (hub, None if earth is None or mult is None else earth * mult) if p is not None and p > 0]
    if not cands:
        return None
    k = cfg.AMM_K_PROPELLANT if commodity in cfg.PROPELLANTS else cfg.AMM_K_OTHER
    return _ceil_cents(t * max(cands) * cfg.ASK_MULT * math.exp(k * t))


def _registered_blueprint(conn, bp_id: str) -> dict | None:
    """frame + modules of a blueprint we registered (by name, or by the bp-* id in its receipt)."""
    if conn is None:
        return None
    rows = conn.execute(
        """SELECT actions->0, receipts FROM action_batches
            WHERE actions->0->>'kind' = 'register_blueprint' ORDER BY id DESC""").fetchall()
    if not conn.autocommit and conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
        conn.rollback()
    for a, rec in rows:
        ids = {a.get("name")} | {(e.get("data") or {}).get("created_id") for e in (rec or [])}
        if bp_id in ids:
            return {"frame": a.get("frame"), "modules": a.get("modules") or []}
    return None


def blueprint_base_usd(catalog: dict | None, bp_id: str, conn=None) -> float | None:
    """Sum of catalog module import_cost for frame + modules (no 1.25 markup: SZX T3 import_cost 200,000 ->
    cost_basis 212,000 at x1.06), or a receipt-derived base price. None if any part is unknown."""
    cfg = _config()
    known = cfg.ROUTE.get("blueprint_base_usd", {}).get(bp_id)
    if known is not None:
        return float(known)
    comp = cfg.ROUTE.get("blueprints", {}).get(bp_id) or _registered_blueprint(conn, bp_id)
    if not comp or not catalog or not comp.get("frame"):
        return None
    price = {m.get("kind"): _num(m.get("import_cost")) for m in catalog.get("modules") or []}
    parts = [comp["frame"]] + list(comp.get("modules") or [])
    if any(price.get(p) is None for p in parts):
        return None
    return float(sum(price[p] for p in parts))


def quote_build(catalog: dict | None, action: dict, conn=None) -> float | None:
    """build_assembly cash quote = blueprint base x spaceport manufacturing_cost_mult (x 1.08 if insured).
    Off-Earth local fabrication is $0 cash but is not part of this route (send_batch refuses it)."""
    cfg = _config()
    catalog = _cat(catalog)
    if not catalog:
        return None
    base = blueprint_base_usd(catalog, action.get("blueprint_id"), conn)
    mult = _num(cfg.spaceport(catalog, action.get("node_id")).get("manufacturing_cost_mult"))
    if base is None or mult is None:
        return None
    return _ceil_cents(base * mult * (cfg.INSURANCE_MULT if action.get("insured") is True else 1.0))


def great_circle_km(catalog: dict | None, a: str, b: str) -> float | None:
    """Haversine km between two catalog earth_spaceports (lat/lon); None if either is unknown."""
    cfg = _config()
    catalog = _cat(catalog) or {}
    pa, pb = cfg.spaceport(catalog, a), cfg.spaceport(catalog, b)
    la1, lo1, la2, lo2 = (_num(pa.get("lat_deg")), _num(pa.get("lon_deg")), _num(pb.get("lat_deg")),
                          _num(pb.get("lon_deg")))
    if None in (la1, lo1, la2, lo2):
        return None
    r = float((cfg.ROUTE.get("surface_transfer") or {}).get("earth_radius_km") or 6371.0)
    p1, p2, dp, dl = map(math.radians, (la1, la2, la2 - la1, lo2 - lo1))
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def quote_surface_transfer(catalog: dict | None, action: dict) -> float | None:
    """earth_surface_transfer, conservative: (billed assembly mass + cargo t) x great-circle km x $/t-km.
    The billed mass of an assembly is the FULL fueled mass from config.ROUTE (no doc says whether tank
    propellant is billed). Unknown assembly, spaceport or cargo => None (never 0)."""
    cfg = _config()
    st = cfg.ROUTE.get("surface_transfer") or {}
    rate = _num(st.get("usd_per_t_km"))
    km = great_circle_km(_cat(catalog), action.get("from_spaceport"), action.get("to_spaceport"))
    if rate is None or km is None or km <= 0:
        return None
    t = 0.0
    if action.get("assembly_id") is not None:
        m = _num((st.get("billed_mass_t") or {}).get(action.get("assembly_id")))
        if m is None or m <= 0:
            return None
        t += m
    cargo = action.get("cargo") or {}
    if not isinstance(cargo, dict):
        return None
    for v in cargo.values():
        x = _num(v)
        if x is None or x < 0:
            return None
        t += x
    if t <= 0:
        return None
    return _ceil_cents(t * km * rate)


def quote_action(action: dict, catalog: dict | None = None, conn=None) -> float | None:
    """USD to reserve before sending `action`. 0.0 for free kinds and spot SELLs; None if unknown/unpriceable."""
    k = (action or {}).get("kind")
    if k in FREE_KINDS:
        return 0.0
    if k == "spot_trade":
        d = _num(action.get("delta_tonnes"))
        if d is None or d == 0:
            return None
        if d < 0:
            return 0.0
        return quote_spot_buy(_cat(catalog), action.get("commodity"), d, action.get("node_id"))
    if k == "build_assembly":
        return quote_build(catalog, action, conn)
    if k == "earth_surface_transfer":
        return quote_surface_transfer(catalog, action)
    if k == "post_market_order":
        return quote_market_order(action)
    return None


def quote_market_order(action: dict) -> float | None:
    """post_market_order BUY escrow, conservative: quantity x limit_price x 1.005 (50 bps clearing fee).
    Sells and bad numbers => None (send_batch refuses sells; a missing quote is never 0)."""
    if (action or {}).get("side") != "buy":
        return None
    q, px = _num(action.get("quantity")), _num(action.get("limit_price"))
    if q is None or px is None or q <= 0 or px <= 0:
        return None
    fee = float((_config().ROUTE.get("market_order") or {}).get("fee_mult") or 1.005)
    return _ceil_cents(q * px * max(fee, 1.005))
