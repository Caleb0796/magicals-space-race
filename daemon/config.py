"""Daemon guardrail defaults (plan §5 buttons, §6 items 6 + 11, §12 item 1). One place, read by budget/m1/main.

These are defaults for meta['budget'] (budget.ensure_row(conn, **budget_defaults(...))). Live values in
meta win; the dashboard buttons change meta, not this file. tick_ms is re-read from /v1/health.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CATALOG = REPO / "ops" / "catalog.json"

# ---- money (plan §6.11)
FLOOR_USD = 500_000                 # button range 200k..2M
STAND_FUND_USD = 30_000             # cumulative flight+site stand spend (paid + open)
HOURLY_CAP_USD = None               # §12.1: 2 x (rocket + full refuel); main writes it -> default_hourly_cap()
ASK_MULT = 1.07                     # catalog mid -> ask (bid_ask_spread 0.14 / 2)
QUOTE_MARGIN = 1.15                 # unverified per-order impact; conservative quote only, never sent
STARTER_ROCKET_USD = 199_100        # SZX console price at Hanle (mfg x1.06); Esrange mfg x0.92 is cheaper -> conservative

# ---- clock and endgame (plan §6.6)
TICK_MS_DEFAULT = 2500              # re-read /v1/health every 10 min; never hardcode in logic
MATCH_END_TICK = 10080              # scoring = NEV at match end (CONTRACT 11:08)
ENDGAME_MODE = "sell_repay_only"    # or value_gated (dashboard asks 15 min before the window)


def hour_ticks(tick_ms: float) -> int:
    return math.ceil(3_600_000 / float(tick_ms))


def endgame_window_ticks(tick_ms: float) -> int:
    """Last real hour before the scoring tick: 1,440 ticks at 2.5 s (today's value, not a constant)."""
    return hour_ticks(tick_ms)


def endgame_start_tick(tick_ms: float, match_end_tick: int = MATCH_END_TICK) -> int:
    return match_end_tick - endgame_window_ticks(tick_ms)


# ---- first launch (CONTRACT live facts; plan J3 row, M1)
# MagicalS (co-38557): Esrange, lat 67.893, corridor -15..95 deg (ops/catalog.json). From here leo_return
# needs ~2,168 m/s of plane change (tools/astro.py); the only cheap shell is sso_polar (az -15, ~269 m/s).
# DESTINATION/AZIMUTH below are the computed default; the owner decides the target before any launch task.
HOME = "earth_esrange"
ASSEMBLY = "asm_starter_lifter_1"
BLUEPRINT = "bp_starter_lifter_mk1"
DESTINATION = "sso_polar"         # owner to confirm (catalog risk 33.8% at tick ~144)
AZIMUTH_DEG = -15.0                 # Esrange corridor edge for sso_polar; always explicit (omitted => 90 deg clamp)
BUY_T = {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}          # minus same-node inventory
REFUEL_T = {"lox": 414.0, "lch4": 90.2, "lh2": 15.73}      # 519.93 t: server refused 520.10 total + lh2 15.80
SPOT_MAX_T = 500.0                  # |delta_tonnes| <= 500 per spot_trade
FUELED_MAX_WAIT_TICKS = 60          # cryo boil-off: write a Problem after this

# ---- actions the sender may emit per phase (plan §9); ground/send_batch.py enforces meta.allowed_kinds
ALLOWED_KINDS = {
    "j1": ["set_peering_policy"],
    "first_flight": ["set_peering_policy", "spot_trade", "refuel_assembly", "upload_flight_software",
                     "bind_flight_software", "launch_transit"],
}


def load_catalog(path: Path = CATALOG) -> dict | None:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def spaceport(catalog: dict, sp_id: str = HOME) -> dict:
    for s in (catalog or {}).get("earth_spaceports", []):
        if s.get("id") == sp_id:
            return s
    return {}


def quote_spot(catalog: dict | None, commodity: str, tonnes: float, sp_id: str = HOME) -> float | None:
    """Conservative buy quote: tonnes x mid x 1.07 x max(region mult, 1) x margin. None if no price
    (a missing quote is never 0; budget.reserve refuses None)."""
    if not catalog:
        return None
    mid = (catalog.get("spot_prices_earth") or {}).get(commodity)
    if mid is None or tonnes is None:
        return None
    mult = spaceport(catalog, sp_id).get("propellant_cost_mult") or 1.0
    return round(float(tonnes) * float(mid) * ASK_MULT * max(float(mult), 1.0) * QUOTE_MARGIN, 2)


def default_hourly_cap(catalog: dict | None, rocket_usd: float = STARTER_ROCKET_USD) -> float | None:
    """§12.1 default: 2 x (one rocket + one full refuel purchase), conservative quotes.
    TODO(main): confirm rocket price from the catalog/blueprint list; write via budget.set_params."""
    fuel = [quote_spot(catalog, c, t) for c, t in BUY_T.items()]
    if any(q is None for q in fuel):
        return None
    return round(2 * (rocket_usd + sum(fuel)), 2)


def budget_defaults(tick_ms: float = TICK_MS_DEFAULT, catalog: dict | None = None) -> dict:
    return {
        "floor_usd": FLOOR_USD,
        "hourly_cap_usd": default_hourly_cap(catalog) if catalog else HOURLY_CAP_USD,
        "stand_cap_usd": STAND_FUND_USD,
        "tick_ms": tick_ms,
        "match_end_tick": MATCH_END_TICK,
        "endgame_mode": ENDGAME_MODE,
        "endgame_window_ticks": None,     # computed from tick_ms
    }


if __name__ == "__main__":
    cat = load_catalog()
    print(json.dumps({"budget_defaults": budget_defaults(catalog=cat),
                      "quotes": {c: quote_spot(cat, c, t) for c, t in BUY_T.items()},
                      "endgame_start_tick@2500ms": endgame_start_tick(2500)}, indent=1))
