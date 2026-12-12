"""Live-mode safeguards (match day 12-12, daemon line). Local ledger only: stream_packets refreshed by
ops/sync_from_azure.py (daemon/sync.py in live mode). Nothing here reads the game server.

A  money on the server's real balance: before every reserve (m2.submit) the newest telemetry_pulse cash
   goes into meta budget (note_cash), so teammates' spending is in the floor check; charged receipts
   outside our reservation ledger in the rolling hour count toward the hourly cap (extra_hour_usd).
C  stock before buying: on-hand inventory at the spaceport from the newest snapshot + later receipts
   (conservative); M1 buys only the shortfall; refuel amounts capped to the tank (LOX 414.0 / LCH4 90.2 /
   LH2 15.73 = 519.93 t).
D  launch gate additions (KNOWN_ISSUES #8/#9, CONTRACT 12:00): destination collision_risk_pct <= 10 from the
   newest saved catalog (meta catalog_latest from main's single /v1/catalog read, or ops/catalog.json;
   refused when older than max_catalog_age_ticks), no impact alert at the destination since that
   catalog, weather clearance == clear, and launcher_safe already bound to the rocket on the pad.
   Thresholds: meta launch_gate {"max_collision_risk_pct", "max_catalog_age_ticks"}.

B  program-overwrite guard: who is bound to what (newest ok "bound Edge Site Autonomy" receipt per
   assembly, any writer incl. teammates outside our ledger) vs the approved program per asset class
   (meta default_fdir_program: program_id = rockets/launcher_safe, station_program_id = deployed kits).
"""
from __future__ import annotations

import math
import re

try:
    from . import budget
except ImportError:  # imported as a top-level module from daemon/
    import budget  # type: ignore

# ---------------------------------------------------------------- receipts (any writer)

BIND_SITE_RE = re.compile(r"^bound Edge Site Autonomy '(?P<name>[^']*)' \((?P<pid>[^)]+)\) to "
                          r"(?P<asm>[A-Za-z0-9_-]+)")
DEPLOY_RE = re.compile(r"^deployed kit (?P<kit>\S+) as '(?P<label>[^']*)' \((?P<asm>[A-Za-z0-9_-]+)\)")
BUILT_RE = re.compile(r"^built '(?P<label>[^']*)' \((?P<asm>[A-Za-z0-9_-]+)\)")


def receipts(conn, since_tick: int | None = None, until_tick: int | None = None) -> list[dict]:
    """ok/failed action_receipt packets in chronological order (tick, epoch, recovery, seq).
    A packet seen twice under different epochs (overlapping captures) is kept once."""
    rows = conn.execute(
        """SELECT stream_epoch, local_recovery, seq, tick, packet->'data' FROM stream_packets
            WHERE kind = 'action_receipt' AND (%s::int IS NULL OR tick > %s)
              AND (%s::int IS NULL OR tick <= %s)
            ORDER BY tick, stream_epoch, local_recovery, seq""",
        (since_tick, since_tick, until_tick, until_tick)).fetchall()
    out, seen = [], {}
    for ep, lr, seq, tick, d in rows:
        d = d or {}
        k = (tick, d.get("summary"), d.get("created_id"))
        if k in seen and seen[k] != ep:
            continue
        seen[k] = ep
        out.append({"epoch": ep, "lr": lr, "seq": seq, "tick": tick, "ok": d.get("ok", True) is not False,
                    "summary": d.get("summary") or "", "created_id": d.get("created_id")})
    return out


def site_binds(conn, until_tick: int | None = None) -> dict:
    """{assembly_id: {"program_id", "name", "tick", "seq"}} newest ok site-autonomy bind per assembly."""
    out: dict = {}
    for r in receipts(conn, until_tick=until_tick):
        if not r["ok"]:
            continue
        m = BIND_SITE_RE.match(r["summary"])
        if m:
            out[m["asm"]] = {"program_id": m["pid"], "name": m["name"], "tick": r["tick"], "seq": r["seq"]}
    return out


def current_site_program(conn, assembly_id: str, until_tick: int | None = None) -> dict | None:
    return site_binds(conn, until_tick).get(assembly_id)


def asset_classes(conn) -> dict:
    """{assembly_id: 'station' | 'rocket'} from receipts: deployed kit => station, built => rocket."""
    out: dict = {}
    for r in receipts(conn):
        if not r["ok"]:
            continue
        m = DEPLOY_RE.match(r["summary"])
        if m:
            out[m["asm"]] = "station"
            continue
        m = BUILT_RE.match(r["summary"])
        if m:
            out.setdefault(m["asm"], "rocket")
    return out


def kit_assembly(conn, kit_id: str) -> str | None:
    """Deployed assembly id of a kit (from the 'deployed kit ...' receipt), else None."""
    for r in receipts(conn):
        m = DEPLOY_RE.match(r["summary"]) if r["ok"] else None
        if m and m["kit"] == kit_id:
            return m["asm"]
    return None


def fdir_meta(conn) -> dict:
    """meta default_fdir_program as a dict: {"program_id", "station_program_id", "assignments"?}."""
    r = conn.execute("SELECT value FROM meta WHERE key = 'default_fdir_program'").fetchone()
    v = r[0] if r else None
    if isinstance(v, str):
        return {"program_id": v}
    return dict(v) if isinstance(v, dict) else {}


def approved_program(conn, assembly_id: str, classes: dict | None = None, meta: dict | None = None):
    """(approved edge-* id or None, asset class). Override per asset: meta default_fdir_program
    .assignments {asm: edge-id}. Unknown class => (None, 'unknown'): report only, never bind."""
    meta = fdir_meta(conn) if meta is None else meta
    asg = (meta.get("assignments") or {}).get(assembly_id)
    if asg:
        return asg, "assigned"
    cls = (classes if classes is not None else asset_classes(conn)).get(assembly_id, "unknown")
    if cls == "station":
        return meta.get("station_program_id"), cls
    if cls == "rocket":
        return meta.get("program_id"), cls
    return None, cls


def approved_set(meta: dict) -> set:
    s = {meta.get("program_id"), meta.get("station_program_id")} | set((meta.get("assignments") or {}).values())
    return {x for x in s if x}


def overwrite_findings(conn, assembly_ids, tick: int | None = None) -> list[dict]:
    """Safeguard B. For each own assembly whose newest site-autonomy bind is not its approved program:
    {"assembly_id", "bound", "bound_name", "bound_tick", "approved", "class"}."""
    meta, classes, binds = fdir_meta(conn), asset_classes(conn), site_binds(conn, tick)
    out = []
    for aid in assembly_ids:
        b = binds.get(aid)
        if not b:
            continue                      # nothing bound: guard's no_autonomy_program covers orbital assets
        appr, cls = approved_program(conn, aid, classes, meta)
        if appr is None:
            if b["program_id"] not in approved_set(meta):
                out.append({"assembly_id": aid, "bound": b["program_id"], "bound_name": b["name"],
                            "bound_tick": b["tick"], "approved": None, "class": cls})
            continue
        if b["program_id"] != appr:
            out.append({"assembly_id": aid, "bound": b["program_id"], "bound_name": b["name"],
                        "bound_tick": b["tick"], "approved": appr, "class": cls})
    return out


# ---------------------------------------------------------------- A: money on the server's real balance

MONEY_RE = re.compile(r"\bfor \$([\d,]+(?:\.\d+)?)")


def latest_pulse_cash(conn) -> tuple[int | None, float | None]:
    """(tick, cash) of the newest telemetry_pulse that carries cash."""
    r = conn.execute(
        """SELECT tick, (packet->'data'->>'cash')::float FROM stream_packets
            WHERE kind = 'telemetry_pulse' AND packet->'data' ? 'cash'
            ORDER BY tick DESC, stream_epoch DESC, seq DESC LIMIT 1""").fetchone()
    return (r[0], r[1]) if r else (None, None)


def refresh_cash(conn) -> dict:
    """Safeguard A: feed the newest pulse cash (all spending incl. teammates outside our ledger) into
    meta budget before a reserve. note_cash only moves forward in tick. Needs an idle connection."""
    tick, cash = latest_pulse_cash(conn)
    _idle(conn)
    if tick is None or cash is None:
        return {"tick": None, "cash": None, "taken": False}
    return {"tick": tick, "cash": cash, "taken": budget.note_cash(conn, cash, tick, source="telemetry_pulse")}


def _idle(conn) -> None:
    """End a read-only implicit transaction (non-autocommit connections) so budget gets an idle conn."""
    import psycopg
    if not conn.autocommit and conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
        conn.commit()


def _reserved_claims(conn) -> set:
    """(epoch, seq) of receipts claimed by batches that hold an m2 budget reservation (already counted)."""
    rows = conn.execute(
        """SELECT b.stream_epoch, s FROM action_batches b
             JOIN budget_reservations r ON r.key = 'm2:' || b.idem_key, unnest(b.claimed_seqs) s""").fetchall()
    return {(e, s) for e, s in rows}


def external_spend(conn, since_tick: int, until_tick: int | None = None) -> tuple[float, list]:
    """Charged amounts ("... for $N") in ok receipts in (since_tick, until_tick] that no reserved batch of
    ours claimed: main's sends, teammates' orders, anything outside the daemon's budget ledger."""
    mine = _reserved_claims(conn)
    total, items = 0.0, []
    for r in receipts(conn, since_tick, until_tick):
        if not r["ok"] or (r["epoch"], r["seq"]) in mine:
            continue
        m = MONEY_RE.search(r["summary"])
        if m:
            usd = float(m.group(1).replace(",", ""))
            total += usd
            items.append((r["tick"], usd, r["summary"][:80]))
    return total, items


def hour_external(conn, tick: int, tick_ms: float | None = None) -> float:
    """External spend inside the rolling hour ending at `tick` (window from tick_ms, never a constant)."""
    if tick_ms is None:
        row = budget.get_row(conn) or {}
        tick_ms = row.get("tick_ms") or 2500
    return external_spend(conn, int(tick) - budget.hour_ticks(tick_ms), int(tick))[0]


# ---------------------------------------------------------------- C: stock before buying

BUY_RE = re.compile(r"^(?P<side>bought|sold) (?P<t>[\d.]+)t (?P<com>\w+) at (?P<node>[A-Za-z0-9_-]+)")
REFUEL_RE = re.compile(r"^refueled (?P<asm>[A-Za-z0-9_-]+) at (?P<node>[A-Za-z0-9_-]+): onboard now")
LOAD_RE = re.compile(r"\b(LOX|LH2|LCH4|RP1|Xe) ([\d.]+)")
LOAD_KEYS = {"LOX": "lox", "LH2": "lh2", "LCH4": "lch4", "RP1": "rp1", "Xe": "xenon"}
REFUEL_ROUND_T = 0.1          # receipts print loads to 0.1 t: subtract printed + 0.1 (never overstate stock)
# Main's figure. Evidence: snapshots 537 / 790 match receipts with NO depot loss (lh2 0.27 -> 1.54 =
# 0.27 + 17 - 15.73), so this is a safe haircut (buys a little more LH2), not an observed loss.
BOILOFF_PER_TICK = {"lh2": 0.0022}
TANK_CAP_T = 520.0            # Starter Lifter active tank capacity (server: "exceeds ... (520.0t)")
LH2_CAP_T = 15.73             # dedicated LH2 compartment (server: "... capacity (15.73t)")
PROPELLANTS = ("lox", "lch4", "lh2")


def anchor_snapshot(conn, node: str, at_tick: int | None = None) -> tuple[int | None, dict]:
    """Newest OK snapshot (tick <= at_tick) that carries inventories; (tick, {commodity: t} at node)."""
    for tick, data in conn.execute(
            """SELECT COALESCE((data->>'tick')::int, tick), data FROM snapshots
                WHERE status = 'OK' AND data IS NOT NULL
                  AND (data ? 'inventories' OR data->'company' ? 'inventories')
                  AND (%s::int IS NULL OR COALESCE((data->>'tick')::int, tick) <= %s)
                ORDER BY 1 DESC, id DESC LIMIT 1""", (at_tick, at_tick)).fetchall():
        inv = data.get("inventories") or (data.get("company") or {}).get("inventories") or {}
        return tick, {k: float(v) for k, v in (inv.get(node) or {}).items()}
    return None, {}


def _decay(inv: dict, dt: int, boiloff: dict) -> None:
    if dt > 0:
        for com, rate in boiloff.items():
            if com in inv:
                inv[com] *= (1.0 - rate) ** dt


def inventory(conn, node: str = "earth_esrange", at_tick: int | None = None,
              boiloff: dict | None = None) -> dict:
    """Safeguard C: on-hand stock at `node`, conservative. Anchor = newest OK snapshot inventory, then
    ok receipts after it: + bought / - sold, - refuel loads (printed onboard minus that assembly's
    previous printed onboard, + 0.1 t). Failed receipts change nothing. Boil-off applied per tick."""
    boiloff = BOILOFF_PER_TICK if boiloff is None else boiloff
    if at_tick is None:
        at_tick = conn.execute("SELECT max(tick) FROM stream_packets").fetchone()[0] or 0
    a_tick, inv = anchor_snapshot(conn, node, at_tick)
    inv = dict(inv)
    last = a_tick
    prev_onboard: dict = {}
    for r in receipts(conn, until_tick=at_tick):
        if not r["ok"]:
            continue
        s = r["summary"]
        m = REFUEL_RE.match(s)
        if m:
            now = {LOAD_KEYS[k]: float(v) for k, v in LOAD_RE.findall(s)}
            before = prev_onboard.get(m["asm"], {})
            prev_onboard[m["asm"]] = now
            if m["node"] != node or (a_tick is not None and r["tick"] <= a_tick):
                continue
            if last is not None:
                _decay(inv, r["tick"] - last, boiloff)
            last = r["tick"]
            for com, t in now.items():
                if t > 0:
                    inv[com] = inv.get(com, 0.0) - (max(0.0, t - before.get(com, 0.0)) + REFUEL_ROUND_T)
            continue
        m = BUY_RE.match(s)
        if m and m["node"] == node and (a_tick is None or r["tick"] > a_tick):
            if last is not None:
                _decay(inv, r["tick"] - last, boiloff)
            last = r["tick"]
            t = float(m["t"]) * (1 if m["side"] == "bought" else -1)
            inv[m["com"]] = inv.get(m["com"], 0.0) + t
    if last is not None:
        _decay(inv, int(at_tick) - last, boiloff)
    return {k: round(max(0.0, v), 3) for k, v in inv.items()}


def cap_refuel(r: dict) -> dict:
    """Refuel amounts within the tank caps: LH2 <= 15.73 t, total <= 519.95 t (LOX gives way)."""
    lox, lch4, lh2 = (float(r.get(k) or 0) for k in PROPELLANTS)
    lh2 = min(lh2, LH2_CAP_T)
    over = lox + lch4 + lh2 - (TANK_CAP_T - 0.05)       # 50 kg under the cap (520.10 was refused)
    if over > 0:
        lox -= over
    return {"lox": round(lox - 1e-9, 2), "lch4": round(lch4, 2), "lh2": round(lh2, 2)}


def shortfall(conn, node: str, want: dict, *, at_tick: int | None = None, margin_t: float = 0.3,
              wait_ticks: int = 20, boiloff: dict | None = None,
              reserved: dict | None = None) -> tuple[dict, dict]:
    """(tonnes to buy per commodity, free on-hand estimate). Buys cover want + margin + boil-off over the
    expected wait to refuel, minus conservative stock not `reserved` for other tasks; rounded UP to
    0.1 t (receipts print 2 decimals)."""
    boiloff = BOILOFF_PER_TICK if boiloff is None else boiloff
    inv = inventory(conn, node, at_tick, boiloff)
    for com, t in (reserved or {}).items():
        inv[com] = round(max(0.0, inv.get(com, 0.0) - float(t)), 3)
    out = {}
    for com, w in want.items():
        keep = float(w) / ((1.0 - boiloff.get(com, 0.0)) ** wait_ticks)
        need = keep + margin_t - inv.get(com, 0.0)
        out[com] = math.ceil(need * 10 - 1e-9) / 10 if need > 0 else 0.0
    return out, inv


# ---------------------------------------------------------------- D: launch gate additions

CATALOG_META = "catalog_latest"
GATE_DEFAULTS = {"max_collision_risk_pct": 10.0,    # KNOWN_ISSUES #8
                 "max_catalog_age_ticks": 240}       # risk moved 5.4% -> 100% in ~90 ticks at leo_return
IMPACT_ALERT_RE = re.compile(r"KESSLER|COLLISION|debris strike", re.I)


def _norm_catalog(cat: dict | None, source: str) -> dict | None:
    if not cat:
        return None
    if isinstance(cat.get("nodes"), dict):            # already normalized (meta form)
        return {"tick": cat.get("tick"), "source": cat.get("source", source), "nodes": cat["nodes"]}
    nodes = {n["id"]: {"collision_risk_pct": n.get("collision_risk_pct"), "orbital_debris_t": n.get("orbital_debris_t")}
             for n in cat.get("nodes") or [] if isinstance(n, dict) and n.get("id")}
    return {"tick": cat.get("tick"), "source": source, "nodes": nodes}


def save_catalog(conn, catalog: dict, *, tick: int | None = None, source: str = "main") -> dict:
    """Main passes its single public /v1/catalog read here (the daemon never polls it). Stores only
    tick + per-node collision_risk_pct / orbital_debris_t in meta 'catalog_latest'."""
    from psycopg.types.json import Jsonb
    val = _norm_catalog(catalog, source)
    if tick is not None:
        val["tick"] = int(tick)
    if val.get("tick") is None:
        raise ValueError("catalog has no tick; pass tick=")
    conn.execute("""INSERT INTO meta (key, value) VALUES (%s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                 (CATALOG_META, Jsonb(val)))
    if not conn.autocommit:
        conn.commit()
    return val


def latest_catalog(conn, file_catalog: dict | None = None) -> dict | None:
    """Newest (by tick) of meta catalog_latest and the saved file catalog (ops/catalog.json)."""
    r = conn.execute("SELECT value FROM meta WHERE key = %s", (CATALOG_META,)).fetchone()
    cands = [c for c in (_norm_catalog(r[0] if r else None, "meta"), _norm_catalog(file_catalog, "file"))
             if c and c.get("tick") is not None]
    return max(cands, key=lambda c: int(c["tick"])) if cands else None


def gate_params(conn) -> dict:
    r = conn.execute("SELECT value FROM meta WHERE key = 'launch_gate'").fetchone()
    return {**GATE_DEFAULTS, **((r[0] if r else None) or {})}


def launcher_program(conn) -> str | None:
    return fdir_meta(conn).get("program_id")


def destination_check(conn, node: str, tick: int, file_catalog: dict | None = None) -> list[tuple[str, str]]:
    """Catalog part of the gate (also used before buying propellant)."""
    p = gate_params(conn)
    cat = latest_catalog(conn, file_catalog)
    if cat is None:
        return [("catalog", "no catalog saved (main: daemon/handover.py catalog <file>)")]
    age = int(tick) - int(cat["tick"])
    out = []
    if age > int(p["max_catalog_age_ticks"]):
        out.append(("catalog", f"catalog from tick {cat['tick']} is {age} ticks old (> {p['max_catalog_age_ticks']})"))
    n = (cat.get("nodes") or {}).get(node)
    if n is None or n.get("collision_risk_pct") is None:
        out.append(("catalog", f"{node} not in catalog (tick {cat['tick']})"))
    elif float(n["collision_risk_pct"]) > float(p["max_collision_risk_pct"]):
        out.append(("collision_risk", f"{node} collision_risk_pct {float(n['collision_risk_pct']):.1f} > "
                                      f"{p['max_collision_risk_pct']} (catalog tick {cat['tick']})"))
    for t, d in conn.execute(
            """SELECT tick, packet->'data' FROM stream_packets WHERE kind = 'event' AND tick > %s AND tick <= %s
                ORDER BY tick""", (int(cat["tick"]), int(tick))).fetchall():
        msg = (d or {}).get("message") or ""
        if (d or {}).get("category") == "impact" and (d or {}).get("severity") == "alert" \
                and node in msg and IMPACT_ALERT_RE.search(msg):
            out.append(("impact_alert", f"impact alert at {node} tick {t} after catalog tick {cat['tick']}: {msg[:80]}"))
            break
    return out


def launch_gate(conn, f: dict, tick: int, file_catalog: dict | None = None) -> list[tuple[str, str]]:
    """Safeguard D. [] = go. Else (code, reason) list; codes: catalog, collision_risk, impact_alert,
    weather, pad_fdir, not_on_pad."""
    out = destination_check(conn, f["destination_node"], tick, file_catalog)
    r = conn.execute(
        """SELECT tick, packet->'data' FROM stream_packets WHERE kind = 'telemetry_pulse'
            ORDER BY tick DESC, stream_epoch DESC, seq DESC LIMIT 1""").fetchone()
    pulse = (r[1] if r else None) or {}
    w = (pulse.get("home_weather") or {}).get("clearance")
    if w != "clear":
        out.append(("weather", f"weather {w!r} at tick {r[0] if r else None} (need 'clear')"))
    asm = f["assembly_id"]
    here = next((a for a in pulse.get("assemblies") or [] if a.get("assembly_id") == asm), None)
    if here is not None and not str(here.get("node_id") or "").startswith("earth"):
        out.append(("not_on_pad", f"{asm} is at {here.get('node_id')}, not on the pad"))
    lp = launcher_program(conn)
    cur = current_site_program(conn, asm, tick)
    if not lp:
        out.append(("pad_fdir", "no launcher program in meta default_fdir_program.program_id"))
    elif not cur or cur["program_id"] != lp:
        out.append(("pad_fdir", f"{asm} has {cur['program_id'] if cur else 'no'} site program on the pad, "
                                f"need {lp}"))
    return out
