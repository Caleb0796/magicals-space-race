"""Sender (M2) + metered snapshot reader. Single place that writes to the game server.

send_batch(conn, key, actions, j1_replay=False, ...) -> dict   persist row (committed) BEFORE the first HTTP send
tick(conn, tick, client=None)                                   per-tick: claim receipts, resend same key, reconcile
read_snapshot(conn, compact, client=None, emergency=False)      only entrance for metered snapshot GETs

`conn` is the caller's connection that already holds the advisory writer lock. We do not open
connections or take locks; we verify the lock is held and meta.writer matches `writer`.
Never auto-retried: register, test stands, snapshot GETs. Action POSTs are retried only by tick().
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path

try:
    from . import common
    from .spacerace_client import SrHttpError, SrNetworkError
except ImportError:
    import common
    from spacerace_client import SrHttpError, SrNetworkError

OPEN = ("KEYED", "SENT", "QUEUED", "DEFERRED", "UNKNOWN", "RECONCILING", "INCIDENT")
DEFAULT_ALLOWED = {  # day-of allow-list; override with meta key 'allowed_kinds' {"kinds":[...]}
    "set_peering_policy", "spot_trade", "refuel_assembly", "upload_flight_software",
    "bind_flight_software", "launch_transit",
}
SPOT_OK = {"lox", "lch4", "lh2", "structural_parts"}
MAX_RESEND_TICKS = 6
COLS = ("id idem_key task_id step state attempts j1_replay_count stream_epoch first_send_tick last_send_tick "
        "expect_exec_tick queue_execute_tick command_id last_http receipt_seq receipt_tick note lock_key actions "
        "claimed_seqs receipts").split()


# ------------------------------------------------------------------ helpers

def _client(client):
    return client or common.make_client(source="daemon")


def _meta(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=%s", (key,)).fetchone()
    return r[0] if r else default


def _set_meta(conn, key, value):
    conn.execute("""INSERT INTO meta(key,value) VALUES (%s,%s::jsonb)
                    ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
                 (key, json.dumps(value)))


def stream_position(conn):
    """(epoch, local_recovery, current_tick) from the newest stored packet; (0,0,0) if none."""
    r = conn.execute("""SELECT stream_epoch, local_recovery, max(tick) FROM stream_packets
                        WHERE (stream_epoch, local_recovery) = (SELECT stream_epoch, local_recovery FROM stream_cursor
                          ORDER BY stream_epoch DESC, local_recovery DESC LIMIT 1)
                        GROUP BY 1,2""").fetchone()
    return (r[0], r[1], r[2] or 0) if r else (0, 0, 0)


def _holds_lock(conn) -> bool:
    lid = (_meta(conn, "writer_lock") or {}).get("lock_id")
    if lid is None:
        return False
    # bigint advisory lock: classid = high 32 bits, objid = low 32 bits
    r = conn.execute("""SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid() AND granted
                        AND classid=%s::oid AND objid=%s::oid AND objsubid=1""",
                     (lid >> 32, lid & 0xFFFFFFFF)).fetchone()
    return r is not None


def lock_key_of(a: dict) -> str:
    k = a.get("kind")
    if a.get("assembly_id"):
        return f"asm:{a['assembly_id']}"
    if k == "spot_trade":
        return f"com:{a.get('node_id')}:{a.get('commodity')}"
    if k == "set_peering_policy":
        return "policy:peering"
    if k == "publish_service_listing":       # one lock per distinct listing, not per node
        h = hashlib.sha1(str(a.get("description")).encode("utf-8")).hexdigest()[:12]
        return f"listing:{a.get('service_kind')}:{a.get('node_id')}:{h}"
    if k == "cancel_listing":
        return f"listing_cancel:{a.get('listing_id')}"
    if k == "accept_p2p_contract":
        return f"p2p:{a.get('contract_id')}"
    if k == "set_earth_pad_tariff":
        return f"tariff:{a.get('spaceport_id')}"
    if k == "post_market_order":
        return f"mkt:{a.get('node_id')}:{a.get('commodity')}:{a.get('side')}"
    if k == "cancel_market_order":
        return f"mkt_cancel:{a.get('order_id')}"
    return f"{k}:{a.get('name') or a.get('kit_id') or a.get('blueprint_id') or a.get('node_id') or ''}"


def _check_allowed(conn, a, j1_replay, catalog=None):
    k = a.get("kind")
    if j1_replay:
        if k != "set_peering_policy":
            return "j1_replay_only_set_peering_policy"
    allowed = set((_meta(conn, "allowed_kinds") or {}).get("kinds") or DEFAULT_ALLOWED)
    if k not in allowed:
        return f"kind_not_allowed:{k}"
    return validate_action(conn, a, catalog)


# ------------------------------------------------------------------ strict per-kind validation
# Field names = spacerace-docs/schema.json 'fields' (server uses deny_unknown_fields). A kind without an
# entry here is refused even if meta.allowed_kinds lists it.
FIELDS = {
    "set_peering_policy": {"max_auto_relay_fee", "max_auto_pad_fee"},
    "spot_trade": {"node_id", "commodity", "delta_tonnes"},
    "refuel_assembly": {"assembly_id", "from_assembly_id", "lox_tonnes", "lh2_tonnes", "rp1_tonnes",
                        "lch4_tonnes", "xenon_tonnes"},
    "upload_flight_software": {"name", "phase", "source"},
    "bind_flight_software": {"assembly_id", "phase", "program_id"},
    "upload_site_autonomy": {"name", "source"},
    "bind_site_autonomy": {"assembly_id", "program_id"},
    "register_blueprint": {"name", "frame", "modules"},
    "build_assembly": {"blueprint_id", "node_id", "insured", "label", "packed", "use_local_fabrication"},
    "deploy_kit": {"kit_id", "label"},
    "launch_transit": {"assembly_id", "cargo", "destination_node", "entry_fpa_deg", "kits", "launch_azimuth_deg",
                       "target_body", "target_lat_deg", "target_lon_deg", "tof_hours", "transfer_mode",
                       "weather_override"},
    "transfer_cargo": {"cargo", "kits", "node_id", "to_company_id"},
    "scrap_assembly": {"assembly_id"},
    "set_policy": {"assembly_id", "duty_cycle", "recipe", "extract_target", "priority", "enabled",
                   "power_beam_target_node", "power_beam_target_company"},
    "earth_surface_transfer": {"from_spaceport", "to_spaceport", "assembly_id", "cargo"},
    # trade route ($0; research/trade/licensing.md)
    "publish_service_listing": {"service_kind", "node_id", "unit_price", "capacity", "description",
                                "destination_node"},
    "cancel_listing": {"listing_id"},
    "accept_p2p_contract": {"contract_id"},
    "set_earth_pad_tariff": {"spaceport_id", "public_access", "launch_fee_usd", "dish_peering_fee_usd"},
    # metals probe (ops/playbooks/probe_metals_v1.json; research/trade/arbitrage.md candidate A)
    "post_market_order": {"node_id", "commodity", "side", "limit_price", "quantity", "ttl_ticks"},
    "cancel_market_order": {"order_id"},
}
REQUIRED = {
    "set_peering_policy": ("max_auto_relay_fee", "max_auto_pad_fee"),
    "spot_trade": ("node_id", "commodity", "delta_tonnes"),
    "refuel_assembly": ("assembly_id",),
    "upload_flight_software": ("name", "phase", "source"),
    "bind_flight_software": ("assembly_id", "phase", "program_id"),
    "upload_site_autonomy": ("name", "source"),
    "bind_site_autonomy": ("assembly_id", "program_id"),
    "register_blueprint": ("name", "frame", "modules"),
    "build_assembly": ("blueprint_id", "node_id"),
    "deploy_kit": ("kit_id",),
    "launch_transit": ("assembly_id",),
    "transfer_cargo": ("node_id", "to_company_id", "cargo"),
    "scrap_assembly": ("assembly_id",),
    "set_policy": ("assembly_id",),
    "earth_surface_transfer": ("from_spaceport", "to_spaceport"),
    "publish_service_listing": ("service_kind", "node_id", "unit_price", "capacity", "description"),
    "cancel_listing": ("listing_id",),
    "accept_p2p_contract": ("contract_id",),
    "set_earth_pad_tariff": ("spaceport_id", "public_access"),
    "post_market_order": ("node_id", "commodity", "side", "limit_price", "quantity"),
    "cancel_market_order": ("order_id",),
}
PEERING_HARD_MAX = {"max_auto_pad_fee": 5000.0, "max_auto_relay_fee": 100.0}   # never above, whatever ROUTE says
COMMODITIES = {"regolith", "water_ice", "lox", "lh2", "rp1", "lch4", "xenon", "metals", "silicon", "rare_earths",
               "refined_rare", "structural_parts", "avionics", "thorium_isotopes", "pgms", "zero_g_semiconductors",
               "zblan_fiber", "zero_g_biopharma"}
FLIGHT_PHASES = {"ascent", "booster_landing", "powered_descent", "atmospheric_reentry", "orbital_docking"}
TRANSFER_MODES = {"hohmann", "lambert", "fast_burn", "low_energy"}
SOURCE_MAX_BYTES = 24576
APPROVAL_FIELD = "_approval"     # scrap_assembly only; stripped before persist/POST
_REPO = Path(__file__).resolve().parent.parent


def _cfg():
    if str(_REPO) not in sys.path:
        sys.path.insert(0, str(_REPO))
    from daemon import config      # same module object the tests patch (config.HOME read at call time)
    return config


def _catalog():
    return _cfg().load_catalog_latest()


def _fnum(x):
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _sid(x, maxlen=128):
    return isinstance(x, str) and 0 < len(x.strip()) and len(x) <= maxlen


def _cargo_bad(cargo, allow_empty=False):
    if not isinstance(cargo, dict) or (not cargo and not allow_empty):
        return "cargo_must_be_nonempty_map"
    for c, t in cargo.items():
        if c not in COMMODITIES:
            return f"cargo_bad_commodity:{c}"
        v = _fnum(t)
        if v is None or v <= 0:
            return f"cargo_bad_tonnes:{c}"
    return None


def _kits_bad(kits):
    if not isinstance(kits, list) or not all(_sid(x, 64) for x in kits) or len(set(kits)) != len(kits) \
            or len(kits) > 60:
        return "kits_must_be_list_of_unique_ids"
    return None


def _assembly_node(conn, asm_id):
    """(node_id, in_transit) of an assembly in the newest telemetry_pulse, or (None, None)."""
    r = conn.execute("""SELECT packet->'data'->'assemblies' FROM stream_packets WHERE kind='telemetry_pulse'
                        ORDER BY stream_epoch DESC, local_recovery DESC, seq DESC LIMIT 1""").fetchone()
    for x in (r[0] if r and isinstance(r[0], list) else []):
        if asm_id in (x.get("assembly_id"), x.get("label")):
            return x.get("node_id"), bool(x.get("in_transit"))
    return None, None


def _check_launch(conn, a, cfg, catalog):
    if not _sid(a.get("assembly_id")):
        return "launch_assembly_id_required"
    dest = a.get("destination_node")
    tri = [a.get(f) for f in ("target_body", "target_lat_deg", "target_lon_deg")]
    has_tri = any(v is not None for v in tri)
    if dest is not None and has_tri:
        return "launch_destination_xor_target"
    if dest is None and not has_tri:
        return "launch_needs_destination_node_or_target"
    if dest is not None and not _sid(dest, 96):
        return "launch_bad_destination_node"
    if has_tri:
        lat, lon = _fnum(tri[1]), _fnum(tri[2])
        if not _sid(tri[0], 64) or lat is None or lon is None or not (-89.9 <= lat <= 89.9) \
                or not (-180 <= lon <= 180):
            return "launch_bad_target_body_lat_lon"
    if "entry_fpa_deg" in a and not (_fnum(a["entry_fpa_deg"]) is not None and -89 <= float(a["entry_fpa_deg"]) <= -0.1):
        return "launch_bad_entry_fpa_deg"
    if "transfer_mode" in a and a["transfer_mode"] not in TRANSFER_MODES:
        return "launch_bad_transfer_mode"
    if "weather_override" in a and a["weather_override"] is not False:
        return "launch_weather_override_refused"
    if "tof_hours" in a and not (_fnum(a["tof_hours"]) is not None and float(a["tof_hours"]) > 0):
        return "launch_bad_tof_hours"
    if "kits" in a and _kits_bad(a["kits"]):
        return "launch_" + _kits_bad(a["kits"])
    if "cargo" in a:
        why = _cargo_bad(a["cargo"], allow_empty=True)
        if why:
            return "launch_" + why
        if sum(float(t) for t in a["cargo"].values()) > cfg.ROUTE["max_launch_cargo_t"] + 1e-9:
            return "launch_cargo_over_max_t"
    origin, in_transit = _assembly_node(conn, a["assembly_id"])
    if in_transit:
        return "launch_assembly_in_transit"
    return_leg = (isinstance(dest, str) and dest.startswith("earth")) or tri[0] == "earth"
    surface = origin.startswith("earth") if origin else not return_leg
    if surface:
        pin = (cfg.ROUTE.get("launch_origin_for_destination") or {}).get(dest) if isinstance(dest, str) else None
        if pin and origin != pin:
            return f"launch_origin_pinned:{dest}_only_from_{pin}_rocket_at_{origin}"
        extra = tuple(cfg.ROUTE.get("launch_spaceports") or ())
        if origin and origin != cfg.HOME and origin not in extra:
            return f"launch_surface_origin_not_home:{origin}"
        if return_leg or dest is None:
            return "launch_surface_needs_orbital_destination_node"
        az = _fnum(a.get("launch_azimuth_deg"))
        if az is None:
            return "launch_azimuth_required_for_surface_launch"
        site = origin or cfg.HOME              # unknown origin: HOME corridor (the old rule)
        sp = cfg.spaceport(catalog, site) if catalog else {}
        lo, hi = _fnum(sp.get("min_azimuth_deg")), _fnum(sp.get("max_azimuth_deg"))
        if lo is None or hi is None:
            return "launch_no_catalog_corridor_for_home" if site == cfg.HOME else f"launch_no_catalog_corridor:{site}"
        if not (lo <= az <= hi):
            where = "home" if site == cfg.HOME else site
            return f"launch_azimuth_outside_{where}_corridor:{az}not_in[{lo},{hi}]"
        return None
    if "launch_azimuth_deg" in a:
        return "launch_azimuth_only_for_surface_launch"
    if _fnum(a.get("tof_hours")) is None:
        return "launch_tof_hours_required_for_orbital_leg"
    return None


def _check_spot(a, cfg):
    com, node = a.get("commodity"), a.get("node_id")
    d = _fnum(a.get("delta_tonnes"))
    if com not in COMMODITIES:
        return "spot_trade_commodity_not_allowed"
    if d is None or d == 0:
        return "spot_trade_bad_delta_tonnes"
    if abs(d) > 500:
        return "spot_trade_over_500t"
    if d > 0:
        cap = cfg.ROUTE["buy_max_t"].get(com) if com in SPOT_OK or com in cfg.ROUTE["buy_max_t"] else None
        if cap is None:
            return "spot_trade_commodity_not_allowed"
        if d > cap + 1e-9:
            return f"spot_trade_buy_over_route_max:{com}>{cap}"
        if node not in (cfg.HOME, "earth"):
            return f"spot_trade_buy_not_at_home:{node}"
        return None
    if com not in cfg.ROUTE["export_goods"]:
        return "spot_trade_sell_not_export_good"
    if not (isinstance(node, str) and node.startswith("earth_")):
        return "spot_trade_sell_not_at_earth_node"
    if -d > cfg.ROUTE["sell_max_t"] + 1e-9:
        return "spot_trade_sell_over_route_max"
    return None


def validate_action(conn, a, catalog=None):
    """None if `a` is well-formed for the route, else a refusal reason. Pure checks plus one read of the
    newest telemetry_pulse (launch origin) and of human_requests (scrap approval)."""
    k = a.get("kind")
    if k not in FIELDS:
        return f"no_validator_for_kind:{k}"
    extra = set(a) - FIELDS[k] - {"kind"} - ({APPROVAL_FIELD} if k == "scrap_assembly" else set())
    if extra:
        return f"unknown_fields:{k}:{','.join(sorted(extra))}"
    miss = [f for f in REQUIRED[k] if a.get(f) is None]
    if miss:
        return f"missing_fields:{k}:{','.join(miss)}"
    cfg = _cfg()
    for f in ("assembly_id", "program_id", "kit_id", "blueprint_id", "node_id", "from_assembly_id", "to_company_id"):
        if f in a and not _sid(a[f]):
            return f"bad_id_field:{f}"
    for f in ("packed", "insured", "use_local_fabrication", "enabled", "weather_override", "public_access"):
        if f in a and not isinstance(a[f], bool):
            return f"field_must_be_bool:{f}"
    if "label" in a and not _sid(a["label"], 64):
        return "label_must_be_1_to_64_chars"
    if "phase" in a and a["phase"] not in FLIGHT_PHASES:
        return f"bad_flight_phase:{a['phase']}"
    if k == "spot_trade":
        return _check_spot(a, cfg)
    if k == "refuel_assembly":
        for f in FIELDS[k] - {"assembly_id", "from_assembly_id"}:
            if f in a and (_fnum(a[f]) is None or float(a[f]) < 0):
                return f"refuel_bad_tonnes:{f}"
        return None
    if k in ("upload_flight_software", "upload_site_autonomy"):
        src, fn = a.get("source"), ("def step(" if k == "upload_flight_software" else "def step_site(")
        if not _sid(a.get("name"), 64):
            return "upload_bad_name"
        if not isinstance(src, str) or len(src.encode("utf-8")) > SOURCE_MAX_BYTES or fn not in src:
            return f"upload_source_must_define_{fn[4:-1]}_and_be_<=24576B"
        return None
    if k == "register_blueprint":
        catalog = catalog if catalog is not None else _catalog()
        mods = {m.get("kind"): m for m in (catalog or {}).get("modules") or []}
        if not mods:
            return "register_blueprint_no_catalog_modules"
        if not _sid(a.get("name"), 64):
            return "register_blueprint_bad_name"
        if not (mods.get(a.get("frame")) or {}).get("is_frame"):
            return f"register_blueprint_bad_frame:{a.get('frame')}"
        ms = a.get("modules")
        if not isinstance(ms, list) or not ms:
            return "register_blueprint_modules_must_be_nonempty_list"
        bad = [m for m in ms if m not in mods or mods[m].get("is_frame")]
        if bad:
            return f"register_blueprint_bad_modules:{','.join(map(str, bad))}"
        return None
    if k == "build_assembly":
        if a["node_id"] != cfg.HOME and a["node_id"] not in tuple(cfg.ROUTE.get("build_spaceports") or ()):
            return f"build_assembly_node_must_be_home:{a['node_id']}"
        if a.get("use_local_fabrication") is True:
            return "build_assembly_local_fabrication_not_in_route"
        return None
    if k == "launch_transit":
        return _check_launch(conn, a, cfg, catalog if catalog is not None else _catalog())
    if k == "transfer_cargo":
        why = _cargo_bad(a["cargo"], allow_empty=bool(a.get("kits")))
        if why:
            return "transfer_" + why
        if "kits" in a and _kits_bad(a["kits"]):
            return "transfer_" + _kits_bad(a["kits"])
        if a["to_company_id"] not in cfg.ROUTE["transfer_to_companies"]:
            return f"transfer_cargo_recipient_not_allowed:{a['to_company_id']}"
        return None
    if k == "scrap_assembly":
        ap = a.get(APPROVAL_FIELD)
        rid = ap.get("req_id") if isinstance(ap, dict) else None
        if not isinstance(rid, str) or not rid.startswith(f"scrap:{a['assembly_id']}"):
            return "scrap_needs_approval_marker"
        from daemon import stand
        why = stand.check_approval(conn, rid)
        return f"scrap_not_approved:{why}" if why else None
    if k == "set_policy":
        if "duty_cycle" in a and not (_fnum(a["duty_cycle"]) is not None and 0 <= float(a["duty_cycle"]) <= 1.5):
            return "set_policy_bad_duty_cycle"
        if "priority" in a and not (isinstance(a["priority"], int) and not isinstance(a["priority"], bool)
                                    and 1 <= a["priority"] <= 5):
            return "set_policy_bad_priority"
        for f in ("recipe", "extract_target", "power_beam_target_node", "power_beam_target_company"):
            if f in a and not _sid(a[f], 96):
                return f"set_policy_bad_{f}"
        return None
    if k == "set_peering_policy":
        return _check_peering(a, cfg)
    if k == "earth_surface_transfer":
        return _check_surface_transfer(a, cfg, catalog if catalog is not None else _catalog())
    if k == "set_earth_pad_tariff":
        return _check_tariff(a, cfg)
    if k == "publish_service_listing":
        return _check_listing(conn, a, cfg)
    if k == "cancel_listing":
        return _check_cancel_listing(a, cfg)
    if k == "accept_p2p_contract":
        return _check_accept(conn, a, cfg)
    if k == "post_market_order":
        return _check_market_order(a, cfg, catalog if catalog is not None else _catalog())
    if k == "cancel_market_order":
        return None if _sid(a.get("order_id"), 64) else "cancel_market_order_bad_order_id"
    return None


def _check_market_order(a, cfg, catalog):
    """post_market_order probe: BUY only, commodity/node in ROUTE['market_order'], 0 < quantity <= max_qty_t,
    0 < limit_price <= max_price_x_hub_mid x catalog spot_prices_by_hub[node][commodity] (missing mid => refuse)."""
    r = cfg.ROUTE.get("market_order") or {}
    com, node = a.get("commodity"), a.get("node_id")
    if a.get("side") != "buy":
        return f"market_order_side_must_be_buy:{a.get('side')}"
    if com not in tuple(r.get("commodities") or ()):
        return f"market_order_commodity_not_allowed:{com}"
    if node not in tuple(r.get("nodes") or ()):
        return f"market_order_node_not_allowed:{node}"
    q, px = _fnum(a.get("quantity")), _fnum(a.get("limit_price"))
    if q is None or q <= 0:
        return "market_order_bad_quantity"
    if q > float(r.get("max_qty_t") or 0) + 1e-9:
        return f"market_order_quantity_over_max:{q}>{r.get('max_qty_t')}"
    if px is None or px <= 0:
        return "market_order_bad_limit_price"
    if "ttl_ticks" in a:
        t = a["ttl_ticks"]
        if not (isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 1000):
            return "market_order_bad_ttl_ticks"
    mid = _fnum((((catalog or {}).get("spot_prices_by_hub") or {}).get(node) or {}).get(com))
    if mid is None or mid <= 0:
        return f"market_order_no_hub_mid:{node}:{com}"
    cap = mid * float(r.get("max_price_x_hub_mid") or 0)
    if px > cap + 1e-9:
        return f"market_order_limit_over_hub_mid:{px}>{round(cap, 2)}"
    return None


# ------------------------------------------------------------------ trade route (all $0)
# research/trade/licensing.md. Every check fails closed: missing config, file or receipt => refuse.

CLAIM_RE = re.compile(r"(?i)\bqualified\b|flight[- ]?proven|\bhitl\b|\bflown\b|live orbit")


def _check_tariff(a, cfg):
    """set_earth_pad_tariff only at HOME; with public_access true both fees are required and inside
    ROUTE['tariff'] (launch 1000..10000, dish 5..100). A missing fee could mean a free pad."""
    rng = cfg.ROUTE.get("tariff") or {}
    if a.get("spaceport_id") != cfg.HOME:
        return f"tariff_spaceport_must_be_home:{a.get('spaceport_id')}"
    for f in ("launch_fee_usd", "dish_peering_fee_usd"):
        if a.get(f) is None:
            if a["public_access"]:
                return f"tariff_{f}_required_when_public"
            continue
        v, lim = _fnum(a.get(f)), rng.get(f)
        if not lim:
            return f"tariff_no_route_range:{f}"
        if v is None or not (float(lim[0]) <= v <= float(lim[1])):
            return f"tariff_{f}_out_of_range:{a.get(f)}not_in[{lim[0]},{lim[1]}]"
    return None


def _json_file(path, max_age_s=None):
    """(data, None) or (None, why). max_age_s: refuse a file older than that (mtime)."""
    try:
        p = Path(path)
        age = time.time() - p.stat().st_mtime
        if max_age_s is not None and age > float(max_age_s):
            return None, f"stale:{int(age)}s>{int(max_age_s)}s"
        return json.loads(p.read_text()), None
    except (OSError, ValueError, TypeError) as e:
        return None, f"unreadable:{type(e).__name__}"


def license_program_ids(conn, cfg) -> dict:
    """{program_id: upload name} for ROUTE['licensing']['programs'], from our upload receipts (RECEIPT_OK
    rows in action_batches: created_id, else 'gnc-N'/'edge-N' in the summary) plus manual pins."""
    lic = cfg.ROUTE.get("licensing") or {}
    progs = lic.get("programs") or {}
    out = {pid: nm for nm, pid in (lic.get("program_ids") or {}).items() if nm in progs and _sid(pid, 64)}
    if conn is None or not progs:
        return out
    rows = conn.execute(
        """SELECT actions->0->>'name', actions->0->>'kind', receipts FROM action_batches
            WHERE actions->0->>'kind' IN ('upload_flight_software', 'upload_site_autonomy')
              AND state = 'RECEIPT_OK' AND actions->0->>'name' = ANY(%s) ORDER BY id""",
        (list(progs),)).fetchall()
    for nm, kind, rec in rows:
        if (progs.get(nm) or {}).get("kind") not in (None, kind):
            continue
        for e in reversed(rec or []):
            d = (e or {}).get("data") or {}
            if e.get("kind") != "action_receipt" or d.get("ok") is not True:
                continue
            pid = d.get("created_id")
            if not (isinstance(pid, str) and re.fullmatch(r"(?:gnc|edge)-\d+", pid)):
                m = re.search(r"\b((?:gnc|edge)-\d+)\b", str(d.get("summary") or ""))
                pid = m.group(1) if m else None
            if pid:
                out[pid] = nm
                break
    return out


def _check_listing(conn, a, cfg):
    """publish_service_listing: kinds in ROUTE['listing_kinds']; software_license at 'earth'/HOME and its
    description must name one of OUR licensed programs (upload name or resolved id) with unit_price >= that
    program's floor; launch_rideshare only at HOME, unit_price inside the tariff launch range."""
    sk, node = a.get("service_kind"), a.get("node_id")
    if sk not in tuple(cfg.ROUTE.get("listing_kinds") or ()):
        return f"listing_kind_not_allowed:{sk}"
    if a.get("destination_node") is not None:
        return "listing_destination_node_not_used"
    price, cap = _fnum(a.get("unit_price")), _fnum(a.get("capacity"))
    if price is None or price <= 0:
        return "listing_bad_unit_price"
    if cap is None or not (0 < cap <= float(cfg.ROUTE.get("listing_max_capacity") or 0)):
        return "listing_bad_capacity"
    desc, dmax = a.get("description"), int(cfg.ROUTE.get("listing_description_max") or 0)
    if not isinstance(desc, str) or not desc.strip() or len(desc) > dmax:
        return f"listing_description_must_be_1_to_{dmax}_chars"
    if "{{" in desc or "<" in desc:
        return "listing_description_unfilled_placeholder"
    if sk == "launch_rideshare":
        if node != cfg.HOME:
            return f"listing_rideshare_node_must_be_home:{node}"
        lim = (cfg.ROUTE.get("tariff") or {}).get("launch_fee_usd")
        if not lim or not (float(lim[0]) <= price <= float(lim[1])):
            return f"listing_rideshare_price_out_of_range:{price}"
        return None
    if node not in ("earth", cfg.HOME):
        return f"listing_license_node_must_be_earth:{node}"
    if CLAIM_RE.search(desc):
        return "listing_license_claim_not_allowed"        # lab-validated only: no qualified/flown claims
    progs = (cfg.ROUTE.get("licensing") or {}).get("programs") or {}
    ids = license_program_ids(conn, cfg)
    named = {nm for nm in progs if nm in desc} | {nm for pid, nm in ids.items() if re.search(rf"\b{pid}\b", desc)}
    if len(named) != 1:
        return f"listing_license_must_name_one_of_our_programs:{sorted(named)}"
    nm = named.pop()
    floor = _fnum((progs.get(nm) or {}).get("price_usd"))
    if floor is None or price + 1e-9 < floor:
        return f"listing_license_price_below_floor:{price}<{floor}"
    return None


def _check_cancel_listing(a, cfg):
    """cancel_listing only for a listing that the newest free read shows as ours."""
    lid = a.get("listing_id")
    if not (isinstance(lid, str) and re.fullmatch(r"lst-\d+", lid)):
        return "cancel_listing_bad_id"
    lic = cfg.ROUTE.get("licensing") or {}
    data, why = _json_file(lic.get("listings_path") or "")
    if why:
        return f"cancel_listing_listings_{why}"
    row = next((x for x in (data or {}).get("listings") or [] if x.get("id") == lid), None)
    if row is None:
        return f"cancel_listing_not_in_listings:{lid}"
    if row.get("company_id") != getattr(cfg, "COMPANY_ID", None):
        return f"cancel_listing_not_ours:{row.get('company_id')}"
    return None


def _check_accept(conn, a, cfg):
    """accept_p2p_contract: only an incoming software_license for one of OUR licensed programs at
    payment >= its floor, seen in a fresh p2p_contracts free read. Never commodity_delivery, haulage,
    power_sla, survey_data_transfer or blueprint_license (we hold no orbital assets). Canary: no new
    accept while an earlier accept is not completed/expired/cancelled; any defaulted contract of ours stops
    all accepts. Deadline: now + 4 <= deadline_tick <= min(now + 600, MATCH_END_TICK)."""
    lic = cfg.ROUTE.get("licensing") or {}
    me = getattr(cfg, "COMPANY_ID", None)
    cid = a.get("contract_id")
    if not me or not lic:
        return "accept_no_licensing_config"
    if not (isinstance(cid, str) and re.fullmatch(r"p2p-\d+", cid)):
        return "accept_bad_contract_id"
    data, why = _json_file(lic.get("contracts_path") or "", lic.get("contracts_max_age_s", 180))
    if why:
        return f"accept_contracts_{why}"
    rows = (data or {}).get("contracts") or []
    c = next((x for x in rows if x.get("id") == cid), None)
    if c is None:
        return f"accept_contract_not_in_free_read:{cid}"
    if any(x.get("status") == "defaulted" and me in (x.get("counterparty_id"), x.get("proposer_id")) for x in rows):
        return "accept_stopped_we_have_a_defaulted_contract"
    if c.get("status") not in tuple(lic.get("open_statuses") or ()):
        return f"accept_status_not_open:{c.get('status')}"
    if c.get("counterparty_id") != me or c.get("proposer_id") in (None, me):
        return "accept_not_incoming_to_us"
    t = c.get("terms") or {}
    if t.get("kind") != "software_license":
        return f"accept_terms_kind_refused:{t.get('kind')}"
    if set(t) != {"kind", "program_id"}:
        return f"accept_terms_extra_fields:{','.join(sorted(set(t) - {'kind', 'program_id'}))}"
    if (_fnum(c.get("escrowed_cargo_t")) or 0) != 0 or (_fnum(c.get("escrowed_provenance_t")) or 0) != 0:
        return "accept_contract_carries_cargo"
    ids = license_program_ids(conn, cfg)
    nm = ids.get(t.get("program_id"))
    if nm is None:
        return f"accept_program_not_ours:{t.get('program_id')}"
    floor = _fnum(((lic.get("programs") or {}).get(nm) or {}).get("price_usd"))
    pay = _fnum(c.get("payment"))
    if floor is None or pay is None or pay + 1e-9 < floor:
        return f"accept_payment_below_floor:{c.get('payment')}<{floor}"
    _, _, stream_tick = stream_position(conn)
    now = max(int(_fnum(data.get("tick")) or 0), int(stream_tick or 0))
    dl = _fnum(c.get("deadline_tick"))
    margin = int(lic.get("min_deadline_margin_ticks") or 0)
    if now <= 0:
        return "accept_current_tick_unknown"
    if now > int(lic.get("last_accept_tick") or 0):
        return f"accept_too_late:{now}"
    ahead = int(lic.get("max_deadline_ahead_ticks") or 0)
    if dl is None or dl < now + margin or dl > now + ahead or dl > _cfg().MATCH_END_TICK:
        return f"accept_deadline_not_sane:{c.get('deadline_tick')}@{now}"
    prior = [r[0] for r in conn.execute(
        """SELECT actions->0->>'contract_id' FROM action_batches WHERE actions->0->>'kind' = 'accept_p2p_contract'
             AND state NOT IN ('REJECTED', 'RECEIPT_FAIL') ORDER BY id""").fetchall()]
    if len(prior) >= int(lic.get("max_accepts") or 0):
        return f"accept_max_accepts:{len(prior)}"
    status = {x.get("id"): x.get("status") for x in rows}
    done = tuple(lic.get("resolved_statuses") or ("completed",))
    pending = [p for p in prior if p != cid and status.get(p) not in done]
    if pending:
        return f"accept_canary_pending:{pending[0]}:{status.get(pending[0])}"
    return None


def _check_peering(a, cfg):
    """Both fees 0 always OK. Non-zero only when config.ROUTE['peering_max_fees'] allows it, and never above
    PEERING_HARD_MAX (pad 5000, relay 100)."""
    caps = cfg.ROUTE.get("peering_max_fees") or {}
    for f in ("max_auto_pad_fee", "max_auto_relay_fee"):
        v = _fnum(a.get(f))
        if v is None or v < 0:
            return f"set_peering_policy_bad_{f}"
        if v == 0:
            continue
        cap = _fnum(caps.get(f))
        if cap is None or cap <= 0:
            return "set_peering_policy_fees_must_be_0"
        if v > min(cap, PEERING_HARD_MAX[f]) + 1e-9:
            return f"set_peering_policy_{f}_over_cap:{v}>{min(cap, PEERING_HARD_MAX[f])}"
    return None


def _check_surface_transfer(a, cfg, catalog):
    """earth_surface_transfer {from_spaceport, to_spaceport, assembly_id?, cargo?} (schema.json). Both ends are
    catalog earth_spaceports listed in config.ROUTE['surface_transfer']['spaceports']; it must move something."""
    st = cfg.ROUTE.get("surface_transfer") or {}
    ok_sp = tuple(st.get("spaceports") or ())
    ids = {s.get("id") for s in (catalog or {}).get("earth_spaceports") or []}
    fr, to = a.get("from_spaceport"), a.get("to_spaceport")
    for f, v in (("from_spaceport", fr), ("to_spaceport", to)):
        if not _sid(v, 96):
            return f"surface_transfer_bad_{f}"
        if v not in ids:
            return f"surface_transfer_unknown_spaceport:{v}"
        if v not in ok_sp:
            return f"surface_transfer_spaceport_not_in_route:{v}"
    if fr == to:
        return "surface_transfer_same_spaceport"
    cargo = a.get("cargo", {})
    why = _cargo_bad(cargo, allow_empty=True)
    if why:
        return "surface_transfer_" + why
    if a.get("assembly_id") is None and not cargo:
        return "surface_transfer_moves_nothing"
    return None


def check_quote(conn, a, est_spend_usd, catalog=None):
    """Costed kinds (spot BUY, build_assembly) need a quote (never 0) and est_spend_usd >= it."""
    if a.get("kind") not in ("spot_trade", "build_assembly", "earth_surface_transfer", "post_market_order"):
        return None
    if a.get("kind") == "spot_trade" and (_fnum(a.get("delta_tonnes")) or 0) < 0:
        return None
    _cfg()
    from daemon import budget
    q = budget.quote_action(a, catalog, conn=conn)
    if q is None:
        return f"no_quote:{a.get('kind')}"
    if _fnum(est_spend_usd) is None or float(est_spend_usd) + 0.01 < q:
        return f"est_spend_below_quote:{est_spend_usd}<{q}"
    return None


def _row(conn, key):
    r = conn.execute(f"SELECT {','.join(COLS)} FROM action_batches WHERE idem_key=%s", (key,)).fetchone()
    return dict(zip(COLS, r)) if r else None


def _log_http(conn, bid, entry):
    conn.execute("""UPDATE action_batches SET last_http=%s::jsonb,
                      http_log = http_log || %s::jsonb, updated_at=now() WHERE id=%s""",
                 (json.dumps(entry), json.dumps([entry]), bid))


def _post(client, key, actions):
    """One HTTP attempt. Returns dict(kind, ...). Never raises, never sleeps."""
    try:
        r = client.submit_actions(actions, idempotency_key=key)
        return {"kind": "http", "status": 200, "body": r}
    except SrHttpError as e:
        return {"kind": "http", "status": e.status, "body": (e.detail or "")[:500], "retry_after": e.retry_after}
    except SrNetworkError as e:
        return {"kind": "net", "error": str(e)[:300]}
    except Exception as e:  # unknown outcome: treat as transport-unknown
        return {"kind": "net", "error": f"{type(e).__name__}:{str(e)[:200]}"}


def _classify(res, resend: bool):
    """-> (new_state, note)."""
    if res["kind"] == "net":
        return "UNKNOWN", "transport_unknown"
    st = res["status"]
    if st == 200:
        b = res["body"] if isinstance(res["body"], dict) else {}
        if b.get("deduplicated"):
            return ("QUEUED", "deduplicated_on_resend") if resend else ("INCIDENT", "deduplicated_on_first_send")
        if int(b.get("queued") or 0) >= 1:
            return "QUEUED", None
        return "INCIDENT", "200_but_not_queued"
    if st in (429, 502, 503, 504):
        return "UNKNOWN", f"http_{st}"
    if st == 500:
        return "UNKNOWN", "http_500_incident"
    if 400 <= st < 500:
        return "REJECTED", f"http_{st}"
    return "UNKNOWN", f"http_{st}"


def _apply(conn, bid, tick, res, resend):
    state, note = _classify(res, resend)
    entry = dict(res, tick=tick, resend=resend)
    _log_http(conn, bid, entry)
    conn.execute("""UPDATE action_batches SET state=%s, attempts=attempts+1, last_send_tick=%s,
                    note=COALESCE(%s, note), updated_at=now() WHERE id=%s""", (state, tick, note, bid))
    if state == "INCIDENT" or note == "http_500_incident":
        conn.execute("""INSERT INTO human_requests(kind,title,body,tick) VALUES ('incident',%s,%s::jsonb,%s)""",
                     (f"batch {bid}: {note}", json.dumps({"batch_id": bid, "http": entry}), tick))
    return state


# ------------------------------------------------------------------ send_batch

def send_batch(conn, key, actions, j1_replay=False, *, writer="manual", client=None, tick=None,
               task_id=None, step=None, rule_id=None, planned_tick=None, est_spend_usd=0, catalog=None):
    """Create the batch row (committed before HTTP) and send once. Same key again = no new send
    (tick() owns same-key resends); except j1_replay=True which sends the stored set_peering_policy
    row one more time (>= 6 ticks after the first send) and records meta.j1_dedup_ticks."""
    if not key or not actions:
        raise ValueError("key and actions required")
    if len(actions) != 1:
        raise ValueError("one action per batch (plan M2)")
    a = actions[0]
    refuse = lambda why: {"state": "REFUSED", "idem_key": key, "reason": why}

    w = (_meta(conn, "writer") or {}).get("writer")
    if w != writer:
        return refuse(f"writer_mismatch meta={w} caller={writer}")
    if not _holds_lock(conn):
        return refuse("advisory_lock_not_held")
    why = _check_allowed(conn, a, j1_replay, catalog) or check_quote(conn, a, est_spend_usd, catalog)
    if why:
        return refuse(why)
    approval = (a.get(APPROVAL_FIELD) or {}).get("req_id") if a.get("kind") == "scrap_assembly" else None
    if APPROVAL_FIELD in a:      # validated above; never persisted or sent (deny_unknown_fields)
        a = {k: v for k, v in a.items() if k != APPROVAL_FIELD}
        actions = [a]

    epoch, lr, cur_tick = stream_position(conn)
    now = cur_tick if tick is None else tick
    existing = _row(conn, key)
    if existing:
        if existing["actions"] != actions:
            return refuse("key_reused_with_different_actions")
        if not j1_replay:
            return {"state": existing["state"], "idem_key": key, "batch_id": existing["id"], "existing": True}
        if existing["actions"][0].get("kind") != "set_peering_policy":
            return refuse("j1_replay_only_set_peering_policy")
        if existing["j1_replay_count"] >= 1:
            return refuse("j1_already_replayed")
        if existing["first_send_tick"] is None or existing["state"] not in ("QUEUED", "DEFERRED", "SENT", "UNKNOWN"):
            return refuse(f"j1_first_send_not_done state={existing['state']}")
        if now - existing["first_send_tick"] < 6:
            return {"state": existing["state"], "idem_key": key, "batch_id": existing["id"], "j1": "wait_6_ticks",
                    "ticks_since_first": now - existing["first_send_tick"]}
        conn.execute("UPDATE action_batches SET j1_replay_count=1, updated_at=now() WHERE id=%s", (existing["id"],))
        conn.commit()
        res = _post(_client(client), key, actions)
        _log_http(conn, existing["id"], dict(res, tick=now, j1_replay=True))
        dedup = res["kind"] == "http" and res["status"] == 200 and bool((res["body"] or {}).get("deduplicated"))
        if res["kind"] == "http" and res["status"] == 200:
            _set_meta(conn, "j1_dedup_ticks", {"ticks": (now - existing["first_send_tick"]) if dedup else 0,
                                               "deduplicated": dedup})
        else:
            conn.execute("UPDATE action_batches SET note='j1_replay_response_lost', updated_at=now() WHERE id=%s",
                         (existing["id"],))
        conn.commit()
        return {"state": existing["state"], "idem_key": key, "batch_id": existing["id"], "j1_replay": True,
                "deduplicated": dedup, "http": res}
    if j1_replay:
        return refuse("j1_replay_needs_existing_row")

    import psycopg
    try:
        r = conn.execute(
            """INSERT INTO action_batches(idem_key,task_id,step,rule_id,planned_tick,actions,lock_key,state,
                 stream_epoch,first_send_tick,last_send_tick,expect_exec_tick,est_spend_usd,note)
               VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,'KEYED',%s,%s,%s,%s,%s,%s) RETURNING id""",
            (key, task_id, step, rule_id, planned_tick, json.dumps(actions), lock_key_of(a), epoch, now, now,
             now + 1, est_spend_usd, f"approval:{approval}" if approval else None)).fetchone()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        return {"state": "LOCKED", "idem_key": key, "lock_key": lock_key_of(a),
                "reason": "an unfinished batch holds this asset/commodity"}
    bid = r[0]
    conn.commit()                         # intent is on disk before any HTTP
    res = _post(_client(client), key, actions)
    conn.execute("UPDATE action_batches SET state='SENT' WHERE id=%s", (bid,))
    state = _apply(conn, bid, now, res, resend=False)
    conn.commit()
    return {"state": state, "idem_key": key, "batch_id": bid, "http": res}


# ------------------------------------------------------------------ tick

def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def match_receipt(action: dict, data: dict):
    """True = receipt is clearly about this action, False = clearly not, None = cannot tell.
    Keyed on action kind + key fields against the real summary texts."""
    summ = (data.get("summary") or "")
    low = summ.lower()
    k = action.get("kind")
    asm = action.get("assembly_id")
    if not data.get("ok", True):
        m = re.search(r"unknown assembly '([^']+)'", summ)
        if m and asm:
            return m.group(1) == asm
    if k == "spot_trade":
        m = re.search(r"(?:bought|sold)\s+([\d.]+)t\s+(\w+)\s+at", low)
        if not m:
            return False if low else None
        t = _num(action.get("delta_tonnes"))
        return m.group(2) == str(action.get("commodity")).lower() and t is not None and abs(abs(t) - float(m.group(1))) <= 0.006 + 1e-9
    if k == "refuel_assembly":
        return bool(asm) and low.startswith("refuel") and asm.lower() in low
    if k == "bind_flight_software":
        return bool(asm) and low.startswith("bound") and asm.lower() in low and "edge site" not in low
    if k == "bind_site_autonomy":
        pid = str(action.get("program_id") or "").lower()
        return low.startswith("bound") and bool(asm) and asm.lower() in low and (not pid or pid in low)
    if k == "scrap_assembly":
        return bool(asm) and asm.lower() in low
    if k == "launch_transit":
        if asm and asm.lower() in low:
            return True
        return bool(re.search(r"orbit achieved|launch|flt-|scrub|abort|failed", low))
    if k == "deploy_kit":
        kit = str(action.get("kit_id") or "").lower()
        return bool(kit) and kit in low and low.startswith("deployed")
    if k in ("upload_flight_software", "upload_site_autonomy"):
        nm = str(action.get("name") or "").lower()
        return bool(nm) and low.startswith("compiled") and f"'{nm}'" in low
    if k == "build_assembly":
        lab = str(action.get("label") or "").lower()
        return bool(lab) and (low.startswith("built") or low.startswith("packed")) and f"'{lab}'" in low
    if k == "register_blueprint":
        nm = str(action.get("name") or "").lower()
        return bool(nm) and low.startswith("registered") and f"'{nm}'" in low
    if k == "post_market_order":            # receipt text unseen: True on a clear match, else None (tick window)
        com = str(action.get("commodity") or "").lower()
        return True if com and com in low and ("order" in low or "ord-" in low) else None
    if k == "cancel_market_order":
        oid = str(action.get("order_id") or "").lower()
        return True if oid and oid in low else None
    return None


def _claim_receipts(conn, tick):
    epoch, lr, _ = stream_position(conn)
    claimed = 0
    already = {s for (arr,) in conn.execute("SELECT claimed_seqs FROM action_batches WHERE stream_epoch=%s", (epoch,)) for s in arr}
    pkts = conn.execute(
        """SELECT seq, tick, kind, packet->'data' FROM stream_packets
           WHERE stream_epoch=%s AND local_recovery=%s AND kind IN ('action_receipt','command_queued')
             AND tick >= COALESCE((SELECT min(first_send_tick) FROM action_batches WHERE state = ANY(%s)),1<<30)
           ORDER BY seq""", (epoch, lr, list(OPEN))).fetchall()
    for seq, ptick, kind, data in pkts:
        if seq in already:
            continue
        opens = conn.execute(
            """SELECT id, actions, last_send_tick, expect_exec_tick, state, queue_execute_tick, command_id, first_send_tick
               FROM action_batches WHERE stream_epoch=%s AND state = ANY(%s) AND first_send_tick IS NOT NULL
               ORDER BY id""", (epoch, list(OPEN))).fetchall()
        queued = (kind == "command_queued" or data.get("execute_tick") is not None
                  or data.get("queued_for_pass_tick") is not None
                  or str(data.get("summary") or "").startswith("QUEUED FOR PASS"))
        strong, weak = [], []
        for bid, acts, last_send, exp, st, qexec, cmd, first in opens:
            if ptick < first:
                continue
            if data.get("command_id") and cmd and data["command_id"] == cmd:
                strong.append((bid, st)); continue
            m = None if queued else match_receipt(acts[0], data)
            if m is True:
                strong.append((bid, st))
            elif m is None or queued:
                lo, hi = exp - 1, max(last_send or exp, exp) + 1
                if lo <= ptick <= hi and st in ("SENT", "QUEUED", "UNKNOWN", "RECONCILING", "INCIDENT"):
                    weak.append((bid, st))
        cands = strong or weak
        if not cands:
            continue
        note = None
        if len(cands) > 1:
            if strong:
                note = "ordered_among_equal_matches"
            elif queued:
                note = "queued_receipt_assigned_in_submit_order"
            else:
                continue          # ambiguous, leave for reconcile
        bid, st = cands[0]       # lowest batch id first
        entry = {"seq": seq, "tick": ptick, "kind": kind, "data": data}
        if queued:
            conn.execute("""UPDATE action_batches SET state='DEFERRED', command_id=COALESCE(%s,command_id),
                 queue_execute_tick=COALESCE(%s,queue_execute_tick), receipts=receipts||%s::jsonb,
                 claimed_seqs=claimed_seqs||%s::bigint[], note=COALESCE(%s,note), updated_at=now() WHERE id=%s""",
                         (data.get("command_id") or data.get("created_id"), data.get("execute_tick"),
                          json.dumps([entry]), [seq], note, bid))
        elif kind == "action_receipt" and isinstance(data.get("ok"), bool):
            if data["ok"]:
                new_state = "RECEIPT_OK"
            elif re.search(r"unknown assembly", str(data.get("summary") or ""), re.I):
                new_state = "REJECTED"
            else:
                new_state = "RECEIPT_FAIL"
            conn.execute("""UPDATE action_batches SET state=%s, receipts=receipts||%s::jsonb,
                 claimed_seqs=claimed_seqs||%s::bigint[], receipt_epoch=%s, receipt_local_recovery=%s,
                 receipt_seq=%s, receipt_tick=%s, note=COALESCE(%s,note), updated_at=now() WHERE id=%s""",
                         (new_state, json.dumps([entry]), [seq], epoch, lr, seq, data.get("tick", ptick), note, bid))
        else:
            continue
        already.add(seq)
        claimed += 1
    return claimed


def _stream_contiguous_until(conn, epoch, lr, from_tick, to_tick) -> bool:
    last_tick = conn.execute("SELECT max(tick) FROM stream_packets WHERE stream_epoch=%s AND local_recovery=%s",
                             (epoch, lr)).fetchone()[0] or 0
    if last_tick < to_tick:
        return False
    g = conn.execute("SELECT gaps FROM stream_cursor WHERE stream_epoch=%s AND local_recovery=%s ORDER BY updated_at DESC LIMIT 1",
                     (epoch, lr)).fetchone()
    if g and g[0]:
        for gap in g[0]:
            t = gap.get("tick")
            if t is None or from_tick <= t <= to_tick + 1:
                return False
    return True


def tick(conn, tick, client=None, writer="manual"):
    """Call once per tick by the lock holder. Returns a summary dict. Sends nothing without the lock."""
    out = {"claimed": 0, "resent": [], "reconciling": [], "failed_final": []}
    out["claimed"] = _claim_receipts(conn, tick)
    epoch, lr, _ = stream_position(conn)
    j1 = (_meta(conn, "j1_dedup_ticks") or {}).get("ticks")  # None: J1 not run; 0: no dedup -> no resend
    can_send = (_meta(conn, "writer") or {}).get("writer") == writer and _holds_lock(conn)
    rows = conn.execute(
        """SELECT id, idem_key, state, actions, stream_epoch, first_send_tick, expect_exec_tick,
                  queue_execute_tick, last_http FROM action_batches WHERE state = ANY(%s) ORDER BY id""",
        (list(OPEN),)).fetchall()
    for bid, key, state, actions, bep, first, exp, qexec, last_http in rows:
        if first is None:
            continue
        queued_evidence = state in ("QUEUED", "DEFERRED") or (last_http and (last_http.get("body") or {}).get("queued"))
        # epoch changed: freeze, reconcile, never resend
        if bep != epoch and state in ("SENT", "UNKNOWN"):
            conn.execute("UPDATE action_batches SET state='RECONCILING', note='epoch_changed', updated_at=now() WHERE id=%s", (bid,))
            out["reconciling"].append(bid); continue
        if state == "UNKNOWN":
            age = tick - first
            window = MAX_RESEND_TICKS if not j1 else min(MAX_RESEND_TICKS, j1)
            if j1 and age <= window and can_send and not queued_evidence:
                fresh = conn.execute("SELECT state, stream_epoch FROM action_batches WHERE id=%s FOR UPDATE", (bid,)).fetchone()
                if fresh[0] == "UNKNOWN" and fresh[1] == epoch:
                    res = _post(_client(client), key, actions)
                    _apply(conn, bid, tick, res, resend=True)
                    out["resent"].append(bid)
                    continue
            conn.execute("UPDATE action_batches SET state='RECONCILING', note=COALESCE(note,'')||'|no_resend', updated_at=now() WHERE id=%s", (bid,))
            out["reconciling"].append(bid); continue
        deadline_base = qexec if (state == "DEFERRED" and qexec) else exp
        if state in ("QUEUED", "DEFERRED") and tick >= deadline_base + 12:
            conn.execute("UPDATE action_batches SET state='RECONCILING', note='no_receipt_+12', updated_at=now() WHERE id=%s", (bid,))
            out["reconciling"].append(bid); continue
        # never queued, stream continuous to exec+16, no receipt -> server never got it
        if state in ("RECONCILING", "UNKNOWN", "SENT") and not queued_evidence and tick >= exp + 16 \
                and _stream_contiguous_until(conn, epoch, lr, first, exp + 16):
            conn.execute("UPDATE action_batches SET state='RECEIPT_FAIL', note='never_received', updated_at=now() WHERE id=%s", (bid,))
            out["failed_final"].append(bid); continue
        if state == "RECONCILING" and tick >= exp + 32:
            conn.execute("UPDATE action_batches SET state='INCIDENT', note='reconcile_timeout_32', updated_at=now() WHERE id=%s", (bid,))
            conn.execute("INSERT INTO human_requests(kind,title,body,tick) VALUES ('incident',%s,%s::jsonb,%s)",
                         (f"batch {bid} unresolved after 32 ticks", json.dumps({"batch_id": bid, "idem_key": key}), tick))
    conn.commit()
    return out


# ------------------------------------------------------------------ snapshots

def read_snapshot(conn, compact=True, client=None, emergency=False):
    """Reserve a quota row (committed), then one GET, no retries. Compact: 2 per 16 ticks (normal use
    leaves one spare); full: 1 per 32 ticks. Unknown network outcome keeps the slot."""
    _, _, now = stream_position(conn)
    window, limit = (16, 2) if compact else (32, 1)
    used = conn.execute("SELECT count(*) FROM snapshots WHERE compact=%s AND tick > %s",
                        (compact, now - window)).fetchone()[0]
    allowed = limit if emergency else limit - 1 if compact else limit
    if used >= max(allowed, 0) or used >= limit:
        return {"ok": False, "reason": f"quota used={used} window={window} emergency={emergency}"}
    cash = conn.execute("""SELECT (packet->'data'->>'cash')::numeric FROM stream_packets WHERE kind='telemetry_pulse'
                           ORDER BY stream_epoch DESC, local_recovery DESC, seq DESC LIMIT 1""").fetchone()
    sid = conn.execute("INSERT INTO snapshots(tick,compact,cash_before) VALUES (%s,%s,%s) RETURNING id",
                       (now, compact, cash[0] if cash else None)).fetchone()[0]
    conn.commit()
    try:
        data = _client(client).get_telemetry(compact=compact)
    except Exception as e:
        conn.execute("UPDATE snapshots SET status='UNKNOWN', note=%s, finished_at=now() WHERE id=%s",
                     (str(e)[:300], sid))
        conn.commit()
        return {"ok": False, "reason": "request_failed_slot_kept", "snapshot_id": sid}
    conn.execute("UPDATE snapshots SET status='OK', data=%s::jsonb, finished_at=now() WHERE id=%s",
                 (json.dumps(data), sid))
    conn.commit()
    return {"ok": True, "snapshot_id": sid, "tick": now, "data": data}
