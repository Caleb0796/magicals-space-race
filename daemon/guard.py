"""Orbital asset guard (CONTRACT 11:40 rules 3 + 5). Run every tick by the daemon.

scan(conn)                       read-only: findings for every own assembly at an orbital node
act(conn, findings, live=...)    shadow (live=False): nothing written, returns what it would do
                                 live: human_requests 'problem' row (deduped) + re-bind default FDIR via M2
Triggers per assembly at an orbital node (not earth_*, not in transit):
  no site-autonomy program known, bus_temp_k > 345, battery_kwh < 20% of capacity, has_fault,
  and any `event` packet (category impact/fault or severity warning/alert) naming it.
"Program known" = newest of: snapshot assemblies[id].site_autonomy_program_id, our RECEIPT_OK
bind_site_autonomy batch, or any ok "bound Edge Site Autonomy" receipt in the stream (teammates too).
Safeguard B (daemon/safeguards.py): any own assembly (pad or orbit) whose newest site bind is not its
approved program (meta default_fdir_program: program_id = rockets, station_program_id = deployed kits)
=> finding 'program_overwrite'.
Re-bind policy (live): only when the asset's approved program is known AND it is not the program bound
now (overwrite, nothing bound, or a health finding on an asset running a non-approved program). An
asset already running its approved program gets the human_requests row only (a re-bind may reset the
program's mem, e.g. the isolated coolant loop) -- deviation from CONTRACT 11:40 rule 3, reported.
Unknown asset class => human_requests row only, never a bind.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

try:
    from . import m1, m2, safeguards
except ImportError:
    import m1  # type: ignore
    import m2  # type: ignore
    import safeguards  # type: ignore

BUS_MAX_K = 345.0
BATTERY_MIN_FRAC = 0.20
EVENT_CATEGORIES = {"impact", "fault"}
EVENT_SEVERITIES = {"warning", "alert"}
REBIND_REASONS = {"no_autonomy_program", "program_overwrite", "bus_hot", "battery_low", "has_fault",
                  "beacon_bad", "event"}
REBIND_EVERY_TICKS = 8          # periodic-rule key: guard + assembly + planned tick bucket (plan §9)
DEFAULT_CAP_KWH = 60.0          # Starter Lifter battery (51/60 on the console)
ASM_RE = re.compile(r"\basm[-_][A-Za-z0-9_-]+")


@dataclass
class Finding:
    assembly_id: str | None
    reason: str
    detail: str
    tick: int | None
    evidence: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        ev = self.evidence.get("event_seq") or ""
        return f"guard:{self.assembly_id}:{self.reason}:{ev}"


def orbital(node_id: str | None) -> bool:
    return bool(node_id) and not str(node_id).startswith("earth")


def battery_caps(conn) -> dict:
    """Max battery_kwh ever seen per assembly in pulses (capacity proxy; pulses carry no capacity)."""
    rows = conn.execute(
        """SELECT a->>'assembly_id', MAX((a->>'battery_kwh')::float)
             FROM stream_packets p, jsonb_array_elements(p.packet->'data'->'assemblies') a
            WHERE p.kind = 'telemetry_pulse' GROUP BY 1""").fetchall()
    return {k: v for k, v in rows if k}


def bound_program(conn, assembly_id: str) -> tuple[str | None, int | None, str]:
    """(program_id or None, evidence tick, source)."""
    best = (None, -1, "none")
    r = conn.execute(
        """SELECT tick, data->'assemblies'->%s->>'site_autonomy_program_id'
             FROM snapshots WHERE status = 'OK' AND data->'assemblies' ? %s
            ORDER BY tick DESC, id DESC LIMIT 1""", (assembly_id, assembly_id)).fetchone()
    if r:
        best = (r[1], r[0], "snapshot")
    r = conn.execute(
        """SELECT COALESCE(receipt_tick, last_send_tick), actions->0->>'program_id' FROM action_batches
            WHERE state = 'RECEIPT_OK' AND actions->0->>'kind' = 'bind_site_autonomy'
              AND actions->0->>'assembly_id' = %s
            ORDER BY COALESCE(receipt_tick, last_send_tick) DESC LIMIT 1""", (assembly_id,)).fetchone()
    if r and (r[0] or 0) >= best[1]:
        best = (r[1], r[0], "bind_receipt")
    b = safeguards.current_site_program(conn, assembly_id)
    if b and (b["tick"] or 0) >= best[1]:
        best = (b["program_id"], b["tick"], "stream_receipt")
    return best[0], (best[1] if best[1] >= 0 else None), best[2]


def max_event_seq(conn) -> int:
    r = conn.execute("SELECT MAX(seq) FROM stream_packets WHERE kind = 'event'").fetchone()
    return int(r[0] or 0)


def scan(conn, *, caps: dict | None = None, event_since_tick: int | None = None,
         event_after_seq: int | None = None, at_tick: int | None = None) -> list[Finding]:
    """at_tick: replay the pulse of that tick (history check); default = newest pulse.
    Events: event_after_seq (cursor, preferred in loops) else tick window event_since_tick..pulse tick.
    caps: per-assembly battery capacity proxy; updated in place with every pulse scanned."""
    if at_tick is None:
        tick, pulse = m1.latest_packet(conn, "telemetry_pulse")
    else:
        r = conn.execute("""SELECT tick, packet->'data' FROM stream_packets WHERE kind = 'telemetry_pulse'
                             AND tick <= %s ORDER BY tick DESC, seq DESC LIMIT 1""", (at_tick,)).fetchone()
        tick, pulse = (r[0], r[1]) if r else (None, None)
    out: list[Finding] = []
    if pulse is None:
        return out
    caps = caps if caps is not None else battery_caps(conn)
    names = {}
    for a in pulse.get("assemblies") or []:
        aid = a.get("assembly_id")
        if a.get("battery_kwh") is not None:
            caps[aid] = max(float(caps.get(aid) or 0), float(a["battery_kwh"]))
        names[aid] = a.get("label")
        if not orbital(a.get("node_id")) or a.get("in_transit"):
            continue
        pid, ptick, src = bound_program(conn, aid)
        base = {"node_id": a.get("node_id"), "pulse_tick": tick, "program_id": pid, "program_src": src}
        if not pid:
            out.append(Finding(aid, "no_autonomy_program", f"{aid} at {a.get('node_id')} has no site-autonomy program", tick, base))
        bus = a.get("bus_temp_k")
        if bus is not None and float(bus) > BUS_MAX_K:
            out.append(Finding(aid, "bus_hot", f"bus {bus} K > {BUS_MAX_K}", tick, base))
        bat = a.get("battery_kwh")
        cap = float(caps.get(aid) or DEFAULT_CAP_KWH)
        if bat is not None and float(bat) < BATTERY_MIN_FRAC * cap:
            out.append(Finding(aid, "battery_low", f"battery {bat} kWh < 20% of {cap}", tick, base))
        if a.get("has_fault") or a.get("fault_flag"):
            out.append(Finding(aid, "has_fault", "fault flag set", tick, base))
        if a.get("power_ok") is False or a.get("alive") is False or a.get("health_bucket") not in (None, "nominal"):
            out.append(Finding(aid, "beacon_bad", f"beacon power_ok={a.get('power_ok')} alive={a.get('alive')} "
                               f"health_bucket={a.get('health_bucket')}", tick, base))
    own = [a.get("assembly_id") for a in pulse.get("assemblies") or [] if a.get("assembly_id")]
    nodes = {a.get("assembly_id"): a.get("node_id") for a in pulse.get("assemblies") or []}
    for ow in safeguards.overwrite_findings(conn, own, None if at_tick is None else tick):
        aid = ow["assembly_id"]
        out.append(Finding(aid, "program_overwrite",
                           f"{aid} bound to {ow['bound_name']!r} ({ow['bound']}) at tick {ow['bound_tick']}; "
                           f"approved {ow['approved']} ({ow['class']})", tick,
                           {"node_id": nodes.get(aid), "pulse_tick": tick, "program_id": ow["bound"],
                            "approved": ow["approved"], "class": ow["class"], "bound_tick": ow["bound_tick"],
                            "event_seq": f"b{ow['bound_tick']}"}))
    if event_after_seq is not None:
        evs = conn.execute("""SELECT seq, tick, packet->'data' FROM stream_packets WHERE kind = 'event'
                               AND seq > %s ORDER BY seq""", (event_after_seq,)).fetchall()
    else:
        since = event_since_tick if event_since_tick is not None else (tick or 0) - 16
        evs = conn.execute("""SELECT seq, tick, packet->'data' FROM stream_packets WHERE kind = 'event'
                               AND tick >= %s AND tick <= %s ORDER BY seq""", (since, tick)).fetchall()
    for seq, etick, d in evs:
        d = d or {}
        if d.get("category") not in EVENT_CATEGORIES and d.get("severity") not in EVENT_SEVERITIES:
            continue
        msg = d.get("message") or ""
        by_label = {aid for aid, lab in names.items()
                    if aid and lab and re.search(rf"(?<![\w-]){re.escape(lab)}(?![\w-])", msg)}
        hit = sorted({aid for aid in names if aid and aid in msg} | set(ASM_RE.findall(msg)) | by_label) or [None]
        for aid in hit:
            out.append(Finding(aid, "event", f"{d.get('category')}/{d.get('severity')}: {msg[:160]}", etick,
                               {"event_seq": seq, "category": d.get("category"), "severity": d.get("severity")}))
    return out


def rebind_plan(conn, fnd: Finding, classes: dict, meta: dict) -> dict | str | None:
    """bind action for this finding, a reason string why not, or None (not a re-bind finding)."""
    aid = fnd.assembly_id
    if not aid or fnd.reason not in REBIND_REASONS:
        return None
    if fnd.reason != "program_overwrite" and not orbital(fnd.evidence.get("node_id") or _node_of(conn, aid)):
        return None                       # health/event re-binds: orbital assets only
    appr, cls = safeguards.approved_program(conn, aid, classes, meta)
    if not appr:
        return f"no approved program for {aid} (class {cls}): human request only"
    cur = safeguards.current_site_program(conn, aid)
    if cur and cur["program_id"] == appr:
        return f"approved {appr} already bound (tick {cur['tick']}): human request only"
    return {"kind": "bind_site_autonomy", "assembly_id": aid, "program_id": appr}


def act(conn, findings: list[Finding], *, live: bool, tick: int, writer: str = "daemon", client=None) -> list[dict]:
    """Shadow: returns intended actions, writes nothing. Live: problem row once per finding key,
    then at most one approved-program re-bind per assembly per REBIND_EVERY_TICKS bucket (via M2)."""
    classes, meta = safeguards.asset_classes(conn), safeguards.fdir_meta(conn)
    plans, rebind_done = [], set()
    for fnd in findings:
        p = {"finding": fnd.key, "detail": fnd.detail, "human_request": True, "rebind": None}
        if fnd.assembly_id and fnd.assembly_id not in rebind_done:
            rb = rebind_plan(conn, fnd, classes, meta)
            if rb is not None:
                p["rebind"] = rb
                if isinstance(rb, dict):
                    rebind_done.add(fnd.assembly_id)
        plans.append(p)
        if not live:
            continue
        exists = conn.execute(
            "SELECT 1 FROM human_requests WHERE kind = 'problem' AND body->>'guard_key' = %s", (fnd.key,)).fetchone()
        if not exists:
            conn.execute(
                """INSERT INTO human_requests (kind, title, body, tick) VALUES ('problem', %s, %s, %s)""",
                (f"guard {fnd.reason}: {fnd.assembly_id}", Jsonb({"guard_key": fnd.key, "assembly_id": fnd.assembly_id,
                 "reason": fnd.reason, "detail": fnd.detail, **fnd.evidence}), fnd.tick))
            if not conn.autocommit:
                conn.commit()
        if isinstance(p["rebind"], dict):
            bucket = tick - tick % REBIND_EVERY_TICKS
            p["m2"] = m2.submit(conn, task_id=f"guard-fdir:{fnd.assembly_id}", step="rebind", sub=f"t{bucket}",
                                action=p["rebind"], quote_usd=0.0, writer=writer, client=client, tick=tick)
    return plans


def _node_of(conn, assembly_id: str) -> str | None:
    _, a = m1.asm_pulse(conn, assembly_id, 0)
    return (a or {}).get("node_id")
