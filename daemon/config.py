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
CATALOG_LIVE = REPO / "ops" / "live" / "catalog.json"   # free_read refresh (newer tick wins in load_catalog_latest)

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
# zero-g route (research/zerog/actions_factory.json). Write it to meta['allowed_kinds'] to enable;
# ground/send_batch.DEFAULT_ALLOWED is NOT widened. scrap_assembly is never in a default list.
ALLOWED_KINDS["zero_g_route"] = [
    "set_peering_policy", "spot_trade", "refuel_assembly", "register_blueprint", "build_assembly",
    "upload_site_autonomy", "bind_site_autonomy", "upload_flight_software", "bind_flight_software",
    "launch_transit", "deploy_kit", "set_policy", "transfer_cargo",
]
# Tenerife beam route (ops/playbooks/tenerife_beam_v1.json): the brain writes this list to meta['allowed_kinds'].
ALLOWED_KINDS["tenerife_beam"] = [
    "set_peering_policy", "register_blueprint", "build_assembly", "earth_surface_transfer",
    "upload_site_autonomy", "bind_site_autonomy", "upload_flight_software", "bind_flight_software",
    "launch_transit", "deploy_kit",
]

# ---- zero-g manufacturing route (send_batch validation + budget.quote_action)
PROPELLANTS = ("lox", "lh2", "rp1", "lch4")            # AMM k = 0.00026 (SKILL_live 4.3 item 4)
AMM_K_PROPELLANT = 0.00026
AMM_K_OTHER = 0.0052                                   # xenon, metals, parts, rare; also unlisted (silicon, water_ice)
PROPELLANT_MULT_CLASS = ("lox", "lh2", "rp1", "lch4", "xenon")   # spaceport propellant_cost_mult; rest manufacturing
INSURANCE_MULT = 1.08
ROUTE = {
    # spot_trade BUY: commodity -> max |delta_tonnes| per single action (node must be HOME or 'earth')
    "buy_max_t": {"lox": 500.0, "lch4": 500.0, "lh2": 500.0, "structural_parts": 500.0,
                  "refined_rare": 3.0, "silicon": 3.0, "water_ice": 10.0},
    # spot_trade SELL (delta < 0): only these physically returned exports, only at an earth_* node
    "export_goods": ("zero_g_biopharma", "zblan_fiber", "zero_g_semiconductors", "pgms", "thorium_isotopes",
                     "refined_rare"),
    "sell_max_t": 500.0,
    "max_launch_cargo_t": 13.5,        # Starter payload incl. kit (SZX asset.md); cargo alone must fit
    "transfer_to_companies": (),       # transfer_cargo gives goods away: recipient must be listed here
    # blueprint compositions known before a register receipt exists (build quote = sum import_cost x mfg mult)
    "blueprints": {"magicals_zfab_bp1": {"frame": "frame_orbital",
                                         "modules": ["shipyard_core", "solar_array", "radiator"]}},
    # blueprints whose base price is known only from receipts (211,034 at Ladakh / 1.06 = 199,089)
    "blueprint_base_usd": {"bp_starter_lifter_mk1": 199_100.0},
    # scrap_assembly must carry {"_approval": {"req_id": "scrap:<assembly_id>..."}} with an approved
    # human_requests row (daemon/stand.check_approval); send_batch strips the marker before persist/POST
    "approval_field": "_approval",
    # ---- Tenerife beam route (ops/playbooks/tenerife_beam_v1.json; owner 2026-12-12 13:48 gated auto-launch)
    # set_peering_policy: non-zero fee ceilings only up to these values (send_batch hard caps 5000 / 100).
    # Remove the key (or set None) to go back to "both fees must be 0".
    "peering_max_fees": {"max_auto_pad_fee": 3000.0, "max_auto_relay_fee": 0.0},
    # Earth spaceports besides HOME where build_assembly (cash) and surface launches are allowed. Kits cannot ride
    # earth_surface_transfer (cargo = commodities only), so the payload kit is built at the launch site.
    "build_spaceports": ("earth_tenerife",),
    "launch_spaceports": ("earth_tenerife",),
    # surface launches to these destinations only from the pinned spaceport, and only when the newest pulse
    # shows the rocket there (unknown origin => refused): a lagging pulse can never fly the Tenerife plan
    # from the Esrange pad (az 86.5 is also inside the Esrange corridor).
    "launch_origin_for_destination": {"leo_freeflyer": "earth_tenerife", "leo_return": "earth_tenerife"},
    # earth_surface_transfer quote: billed mass x great-circle km x usd_per_t_km. Conservative: the full fueled
    # Starter (43.6 t dry + 520 t propellant) is billed; unknown assembly => no quote (never 0).
    "surface_transfer": {"usd_per_t_km": 0.08, "earth_radius_km": 6371.0,
                         "spaceports": ("earth_esrange", "earth_tenerife"),
                         "billed_mass_t": {"asm_starter_lifter_1": 563.6}},
}
ROUTE["blueprints"]["magicals_beam_tf1"] = {"frame": "frame_orbital",
                                           "modules": ["solar_power_transmitter", "radiator"]}
# backup playbook ops/playbooks/esrange_beam_v1.json: same station, own name (a second register of one name may fail)
ROUTE["blueprints"]["magicals_beam_es1"] = dict(ROUTE["blueprints"]["magicals_beam_tf1"])

# ---- trade route (research/trade/licensing.md, research/trade/tariffs.md; ops/playbooks/trade_*_v1.json)
# All $0 kinds. meta['allowed_kinds'] is ONE list: the brain writes the union of the active route's list and
# this one, or trade actions are refused. DEFAULT_ALLOWED in ground/send_batch.py is NOT widened.
COMPANY_ID = "co-38557"
ALLOWED_KINDS["trade"] = [
    "upload_flight_software", "upload_site_autonomy", "publish_service_listing", "cancel_listing",
    "accept_p2p_contract", "set_earth_pad_tariff",
]
ROUTE["listing_kinds"] = ("software_license", "launch_rideshare")   # publish_service_listing service_kind
ROUTE["listing_max_capacity"] = 50.0
ROUTE["listing_description_max"] = 160          # /v1/p2p/listings shows ~160 chars; longer text is cut
# set_earth_pad_tariff: spaceport_id must be HOME; with public_access true both fees are required, in range
ROUTE["tariff"] = {"launch_fee_usd": (1000.0, 10000.0), "dish_peering_fee_usd": (5.0, 100.0)}
# software licensing: program upload name -> floor price (listing unit_price >= it; accepted payment >= it).
# Program ids (gnc-*/edge-*) come from our upload receipts in action_batches; "program_ids" pins them by hand.
ROUTE["licensing"] = {
    "programs": {
        "mgs_lic_es_ascent": {"kind": "upload_flight_software", "price_usd": 4000.0},
        "mgs_lic_tf_ascent": {"kind": "upload_flight_software", "price_usd": 4500.0},
        "mgs_lic_fdir": {"kind": "upload_site_autonomy", "price_usd": 4000.0},
    },
    "program_ids": {},                           # optional manual pin {name: "gnc-123"}
    "contracts_path": str(REPO / "ops" / "live" / "p2p_contracts.json"),   # free_read p2p_contracts
    "listings_path": str(REPO / "ops" / "live" / "p2p_listings.json"),     # free_read p2p_listings
    "contracts_max_age_s": 180,                  # accept only against a fresh free read
    "open_statuses": ("proposed",),              # PROTOCOL_ICD: proposed | active | completed | defaulted
    "resolved_statuses": ("completed", "expired", "cancelled"),   # canary: earlier accept no longer pending
    "min_deadline_margin_ticks": 4,              # deadline_tick >= now + 4 (accept must execute first)
    "max_deadline_ahead_ticks": 600,             # deadline_tick <= now + 600 (a long contract would hold the canary)
    "last_accept_tick": MATCH_END_TICK - 10,
    "max_accepts": 20,
}

# ---- metals probe (ops/playbooks/probe_metals_v1.json; research/trade/arbitrage.md candidate A)
# Optional playbook: the brain adds these two kinds to the meta['allowed_kinds'] union only when Fable enables it.
ALLOWED_KINDS["probe"] = ["post_market_order", "cancel_market_order"]
ROUTE["market_order"] = {
    "commodities": ("metals", "structural_parts"),
    "nodes": ("leo_return", "sso_polar"),
    "max_qty_t": 5.0,                  # per order
    "max_price_x_hub_mid": 1.0,        # limit_price <= 1.0 x catalog spot_prices_by_hub[node][commodity]
    "fee_mult": 1.005,                 # 50 bps clearing fee (ACTIONS_REF post_market_order)
}



def load_catalog_latest() -> dict | None:
    """Newest of ops/live/catalog.json and ops/catalog.json by 'tick' (prices drift; module list does not)."""
    cats = [c for c in (load_catalog(CATALOG_LIVE), load_catalog(CATALOG)) if isinstance(c, dict)]
    return max(cats, key=lambda c: c.get("tick") or 0) if cats else None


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
