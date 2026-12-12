"""M1 launch task (plan 「状态机定义」 M1; §5: records only current step, asset ids and evidence).

State lives only in `fsm` (append-only; kind='task', payload.task_type='launch'); latest version = current
step. Step names are the M1 constants. Every server action goes through M2 (daemon/m2.py ->
ground/send_batch.py); qualification reads M11 (stand_requests).

  plan_next(conn, task_id)  -> Proposal (pure read: what the advancer would do next; used by shadow mode)
  advance(conn, task_id, ...) -> executes one proposal (writer lock holder only; send_batch checks it)
  create(conn, task_id, spec) -> PLANNED row

First rocket path: PLANNED -> BUILT (pre-built asm_starter_lifter_1) -> QUALIFIED (M11: nominal + 2
distinct seeds PASSED, same program sha / blueprint / payload / spaceport / azimuth) -> PROPELLANT_READY
(spot_trade buys of the SHORTFALL vs on-hand stock, safeguard C, <=500 t each, one at a time) -> FUELED
(refuel_assembly, tank-capped) -> SOFTWARE_BOUND (upload, then
bind with the upload receipt's created_id) -> WEATHER_GO | WEATHER_HOLD (home_weather.clearance) ->
LAUNCH_SENT (captain approval + autonomy gate + launch_transit) -> ORBITED | LOST (flight_playback)
-> BIND_AUTONOMY (bind_site_autonomy on the rocket + every deployed kit) -> AUTONOMY_VERIFY (healthy
pulse within 4 ticks of the bind receipt) -> ACTIVE.  ORBITED is never DONE (CONTRACT 11:40).
Launch gate (CONTRACT rule 1): an edge-* program id recorded on the task (record_autonomy) AND a PASSED
kessler_debris autonomy stand for that program (program_id or same code sha).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

try:
    from . import config, m2, safeguards, stand
except ImportError:
    import config  # type: ignore
    import m2  # type: ignore
    import safeguards  # type: ignore
    import stand  # type: ignore

STEPS = ("PLANNED", "BUILDING", "BUILT", "QUALIFIED", "PROPELLANT_READY", "FUELED", "SOFTWARE_BOUND",
         "WEATHER_HOLD", "WEATHER_GO", "LAUNCH_SENT", "ORBITED", "BIND_AUTONOMY", "AUTONOMY_VERIFY",
         "ACTIVE", "PAYLOAD_PENDING", "ACTIVE_ASSET", "DONE", "LOST", "CANCELLED")
# CONTRACT 11:40 rule 2: ORBITED is never DONE -> BIND_AUTONOMY -> AUTONOMY_VERIFY -> ACTIVE.
# ACTIVE ends the M1 task; daemon/guard.py keeps watching the asset every tick.
TERMINAL = {"ACTIVE", "ACTIVE_ASSET", "DONE", "LOST", "CANCELLED"}
VERIFY_TICKS = 4
OPEN_BATCH = ("KEYED", "SENT", "QUEUED", "DEFERRED", "UNKNOWN", "RECONCILING", "INCIDENT")


def _buy_quote(catalog, com, delta, node_id):
    """Quote a spot buy the way the sender checks it: never below budget.quote_action (which send_batch
    enforces as a minimum), never below the old config.quote_spot; +2% for catalog drift between plan and send."""
    from daemon import budget as _budget
    act = {"kind": "spot_trade", "node_id": node_id, "commodity": com, "delta_tonnes": delta}
    qs = [q for q in (_budget.quote_action(act, catalog), config.quote_spot(catalog or config.load_catalog(), com,
                                                                             delta, node_id)) if q is not None]
    return round(max(qs) * 1.02, 2) if qs else None


@dataclass
class Proposal:
    kind: str                     # action | transition | wait | approval | problem | done
    why: str
    step: str | None = None       # current step
    next_step: str | None = None  # for transition
    action: dict | None = None    # for action
    m2_step: str | None = None    # idem key step part
    sub: str | None = None
    attempt: int = 1
    quote_usd: float | None = 0.0
    evidence: dict = field(default_factory=dict)

    def brief(self) -> dict:
        a = dict(self.action or {})
        if "source" in a:
            a["source"] = f"<{len(a['source'])} bytes>"
        return {k: v for k, v in {"kind": self.kind, "step": self.step, "next": self.next_step,
                                  "why": self.why, "action": a or None, "quote_usd": self.quote_usd,
                                  "key": m2.idem_key("T", self.m2_step, self.sub, self.attempt)
                                  if self.m2_step else None}.items() if v is not None}


# ---------------------------------------------------------------- fsm rows

def history(conn, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT version, step, evidence_id, tick, payload FROM fsm WHERE task_id = %s ORDER BY version",
        (task_id,)).fetchall()
    return [{"version": v, "step": s, "evidence_id": e, "tick": t, "payload": p or {}} for v, s, e, t, p in rows]


def current(conn, task_id: str) -> dict | None:
    h = history(conn, task_id)
    return h[-1] if h else None


def facts(conn, task_id: str) -> dict:
    """Merged payload of all rows (later rows override): spec + recorded ids/evidence."""
    out: dict = {}
    for r in history(conn, task_id):
        out.update(r["payload"])
    return out


def append(conn, task_id: str, step: str, payload: dict | None = None, *, tick: int | None = None,
           evidence_id: str | None = None, expect_version: int | None = None) -> int:
    """Append one fsm row (version CAS via UNIQUE(task_id, version)). Returns the new version."""
    if step not in STEPS:
        raise ValueError(f"unknown M1 step {step}")
    cur = current(conn, task_id)
    v = (cur["version"] if cur else 0) + 1
    if expect_version is not None and (cur["version"] if cur else 0) != expect_version:
        raise RuntimeError(f"fsm version moved: expected {expect_version}, have {v - 1}")
    conn.execute(
        """INSERT INTO fsm (task_id, version, kind, step, evidence_id, tick, payload)
           VALUES (%s, %s, 'task', %s, %s, %s, %s)""",
        (task_id, v, step, evidence_id, tick, Jsonb(payload or {})))
    if not conn.autocommit:
        conn.commit()
    return v


def create(conn, task_id: str, *, program_name: str, program_source: str, tick: int | None = None,
           **over) -> int:
    """PLANNED row with the locked first-flight manifest (plan §6.8). Defaults from config."""
    spec = {
        "task_type": "launch", "assembly_id": config.ASSEMBLY, "blueprint_id": config.BLUEPRINT,
        "node_id": config.HOME, "destination_node": config.DESTINATION,
        "launch_azimuth_deg": config.AZIMUTH_DEG, "payload_mass_t": 0.0, "prebuilt": True,
        "program": {"name": program_name, "phase": "ascent",
                    "sha256": hashlib.sha256(program_source.encode()).hexdigest()},
        "program_source": program_source,
        "buy_t": dict(config.BUY_T), "refuel_t": dict(config.REFUEL_T),
        "inventory_t0": {"lox": 0.0, "lch4": 0.0, "lh2": 0.0},   # unused since safeguard C (stock from receipts)
        "recovery": "NOT_ATTEMPTED",
    }
    spec.update(over)
    return append(conn, task_id, "PLANNED", spec, tick=tick, evidence_id="manifest")


def create_from_stand(conn, task_id: str, nominal_req_id: str, *, program_name: str,
                      program_id: str | None = None, tick: int | None = None, **over) -> int:
    """PLANNED row whose manifest is copied from a flight stand body (exact script bytes, blueprint,
    payload, spaceport, azimuth), so qualification matches by sha. program_id: an already uploaded
    gnc-* of THE SAME source (then FUELED skips the upload)."""
    r = conn.execute("SELECT body FROM stand_requests WHERE req_id = %s AND stand = 'flight'",
                     (nominal_req_id,)).fetchone()
    if r is None:
        raise ValueError(f"no flight stand row {nominal_req_id}")
    b = r[0]
    src = b.get("script") or b.get("program_source")
    if not src:
        raise ValueError("stand body has no script source")
    fields = {"blueprint_id": b["blueprint_id"], "payload_mass_t": float(b.get("payload_mass_t") or 0),
              "node_id": b.get("spaceport_id", config.HOME), "launch_azimuth_deg": b["launch_azimuth_deg"]}
    if program_id:
        fields["program_id"] = program_id
    fields.update(over)
    return create(conn, task_id, program_name=program_name, program_source=src, tick=tick, **fields)


def record_autonomy(conn, task_id: str, program_id: str, *, source: str | None = None,
                    stand_req_id: str | None = None, tick: int | None = None,
                    kit_ids: list | None = None) -> int:
    """Record the edge-* FDIR program (upload receipt created_id) this task binds on arrival. Link its
    kessler_debris stand by stand_req_id (simplest), or by source (sha of the exact code sent).
    Same step, new version."""
    cur = current(conn, task_id)
    ev = {"autonomy_program_id": program_id}
    if stand_req_id:
        ev["autonomy_stand_req_id"] = stand_req_id
    if source is not None:
        ev["autonomy_sha256"] = hashlib.sha256(source.encode()).hexdigest()
    if kit_ids is not None:
        ev["kit_ids"] = list(kit_ids)
    return append(conn, task_id, cur["step"], ev, tick=tick, evidence_id=f"autonomy:{program_id}",
                  expect_version=cur["version"])


def autonomy_gate(conn, f: dict) -> str | None:
    """None if launch may proceed: edge-* program recorded + PASSED kessler_debris autonomy stand for
    that program (by program_id, or by code sha == recorded autonomy_sha256). Else refusal reason."""
    pid = f.get("autonomy_program_id")
    if not pid or not str(pid).startswith("edge-"):
        return "no edge-* autonomy program recorded for this task (record_autonomy)"
    sha = f.get("autonomy_sha256")
    linked = f.get("autonomy_stand_req_id")
    if linked:
        r = conn.execute("""SELECT 1 FROM stand_requests WHERE req_id = %s AND stand = 'autonomy'
                              AND state = 'PASSED' AND body->>'scenario' = 'kessler_debris'""", (linked,)).fetchone()
        if r:
            return None
    for (b,) in conn.execute(
            """SELECT body FROM stand_requests WHERE stand = 'autonomy' AND state = 'PASSED'
                 AND body->>'scenario' = 'kessler_debris'""").fetchall():
        code = b.get("code") or b.get("script") or b.get("source") or b.get("program_source")
        if b.get("program_id") == pid or (sha and code and hashlib.sha256(code.encode()).hexdigest() == sha):
            return None
    return f"no PASSED kessler_debris autonomy stand for {pid}"


def battery_cap(conn, assembly_id: str) -> float | None:
    """Max battery_kwh ever seen for this assembly (pulses carry no capacity field)."""
    r = conn.execute(
        """SELECT MAX((a->>'battery_kwh')::float)
             FROM stream_packets p, jsonb_array_elements(p.packet->'data'->'assemblies') a
            WHERE p.kind = 'telemetry_pulse' AND a->>'assembly_id' = %s""", (assembly_id,)).fetchone()
    return r[0] if r else None


def pulse_issues(a: dict, cap: float | None) -> list[str]:
    """Health problems in one pulse entry. Tier-1 keys (has_fault, bus_temp_k, battery_kwh) and beacon
    keys (fault_flag, power_ok, alive, health_bucket). Missing values are not read as 0."""
    out = []
    if a.get("has_fault") or a.get("fault_flag"):
        out.append("fault")
    bus = a.get("bus_temp_k")
    if bus is not None and float(bus) > 345:
        out.append(f"bus {bus} K > 345")
    bat = a.get("battery_kwh")
    if bat is not None and cap and float(bat) < 0.2 * float(cap):
        out.append(f"battery {bat} < 20% of {cap}")
    if a.get("power_ok") is False:
        out.append("power_ok false")
    if a.get("alive") is False:
        out.append("not alive")
    hb = a.get("health_bucket")
    if hb is not None and hb != "nominal":
        out.append(f"health_bucket {hb}")
    return out


def default_fdir(conn) -> str | None:
    """meta['default_fdir_program']: "edge-..." or {"program_id": "edge-..."}."""
    r = conn.execute("SELECT value FROM meta WHERE key = 'default_fdir_program'").fetchone()
    v = r[0] if r else None
    if isinstance(v, dict):
        v = v.get("program_id") or v.get("id")
    return v if isinstance(v, str) and v else None


def asm_pulse(conn, assembly_id: str, min_tick: int) -> tuple[int | None, dict | None]:
    """Newest telemetry_pulse entry for one assembly with tick >= min_tick."""
    r = conn.execute(
        """SELECT p.tick, a FROM stream_packets p, jsonb_array_elements(p.packet->'data'->'assemblies') a
            WHERE p.kind = 'telemetry_pulse' AND p.tick >= %s AND a->>'assembly_id' = %s
            ORDER BY p.stream_epoch DESC, p.seq DESC LIMIT 1""", (min_tick, assembly_id)).fetchone()
    return (r[0], r[1]) if r else (None, None)


# ---------------------------------------------------------------- evidence readers

def qualification(conn, f: dict) -> dict:
    """M11 rows matching the locked config. nominal PASSED + >=2 distinct seeds PASSED, no FAILED."""
    rows = conn.execute(
        "SELECT req_id, state, body FROM stand_requests WHERE stand = 'flight'").fetchall()
    sha = f["program"]["sha256"]
    nom, seeds, failed, unknown = [], set(), [], []
    for req_id, state, b in rows:
        src = b.get("script") or b.get("program_source") or ""
        same_prog = (hashlib.sha256(src.encode()).hexdigest() == sha if src
                     else (b.get("program_id") is not None and b.get("program_id") == f.get("program_id")))
        same = (b.get("phase") == "ascent" and b.get("blueprint_id") == f["blueprint_id"]
                and same_prog
                and float(b.get("payload_mass_t") or 0) == float(f["payload_mass_t"])
                and b.get("spaceport_id", f["node_id"]) == f["node_id"]
                and b.get("launch_azimuth_deg") == f["launch_azimuth_deg"])
        if not same:
            continue
        seed = b.get("dispersion_seed", b.get("seed"))
        if state == "PASSED":
            (seeds.add(seed) if seed is not None else nom.append(req_id))
        elif state == "FAILED":
            failed.append(req_id)
        elif state in ("SENT", "UNKNOWN"):
            unknown.append(req_id)
    return {"nominal": nom, "seeds": sorted(seeds), "failed": failed, "unknown": unknown,
            "ok": bool(nom) and len(seeds) >= 2 and not failed}


def bought_t(conn, task_id: str) -> dict:
    """Tonnes bought by this task's confirmed spot_trade batches (RECEIPT_OK)."""
    out = {"lox": 0.0, "lch4": 0.0, "lh2": 0.0}
    for (acts,) in conn.execute(
            """SELECT actions FROM action_batches WHERE task_id = %s AND state = 'RECEIPT_OK'
                 AND actions->0->>'kind' = 'spot_trade'""", (task_id,)).fetchall():
        a = acts[0]
        out[a["commodity"]] = out.get(a["commodity"], 0.0) + float(a["delta_tonnes"])
    return out


def earmarked(conn, task_id: str, node: str) -> dict:
    """Stock held for OTHER open launch tasks at `node`: their full tank-capped load once they started
    buying (QUALIFIED with a buy batch) or wait to refuel (PROPELLANT_READY). Conservative: a second
    task buys its own propellant instead of counting the first task's."""
    out = {c: 0.0 for c in safeguards.PROPELLANTS}
    for (tid,) in conn.execute("SELECT DISTINCT task_id FROM fsm WHERE kind = 'task' AND task_id <> %s",
                               (task_id,)).fetchall():
        cur = current(conn, tid)
        if not cur or cur["step"] not in ("QUALIFIED", "PROPELLANT_READY"):
            continue
        f2 = facts(conn, tid)
        if f2.get("task_type") != "launch" or f2.get("node_id") != node or not f2.get("refuel_t"):
            continue
        if cur["step"] == "QUALIFIED" and not any(b["step"] == "buy" for b in task_batches(conn, tid)):
            continue
        for c, t in safeguards.cap_refuel(f2["refuel_t"]).items():
            out[c] = round(out[c] + t, 3)
    return out


def task_batches(conn, task_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT idem_key, step, state, actions, receipts, receipt_tick FROM action_batches
            WHERE task_id = %s ORDER BY id""", (task_id,)).fetchall()
    return [{"idem_key": k, "step": s, "state": st, "action": (a or [{}])[0], "receipts": r,
             "receipt_tick": rt} for k, s, st, a, r, rt in rows]


def latest_packet(conn, kind: str) -> tuple[int | None, dict | None]:
    r = conn.execute(
        """SELECT tick, packet->'data' FROM stream_packets WHERE kind = %s
            ORDER BY stream_epoch DESC, local_recovery DESC, seq DESC LIMIT 1""", (kind,)).fetchone()
    return (r[0], r[1]) if r else (None, None)


def flight_result(conn, assembly_id: str, after_tick: int) -> dict | None:
    r = conn.execute(
        """SELECT tick, packet->'data' FROM stream_packets
            WHERE kind = 'flight_playback' AND packet->'data'->>'assembly_id' = %s
              AND packet->'data'->>'phase' = 'ascent' AND tick >= %s
            ORDER BY stream_epoch DESC, seq DESC LIMIT 1""", (assembly_id, after_tick)).fetchone()
    return None if r is None else {"tick": r[0], **(r[1] or {})}


# ---------------------------------------------------------------- planner

def _step_batches(bs, step):
    return [b for b in bs if b["step"] == step]


def _attempt(bs, step, sub=None):
    """Next attempt number: only explicit REJECTED / RECEIPT_FAIL earns a new attempt."""
    mine = [b for b in _step_batches(bs, step) if sub is None or f":{sub}:" in b["idem_key"]]
    return 1 + sum(1 for b in mine if b["state"] in ("REJECTED", "RECEIPT_FAIL"))


def plan_next(conn, task_id: str, tick: int | None = None, catalog: dict | None = None) -> Proposal:
    cur = current(conn, task_id)
    if cur is None:
        return Proposal("problem", "no such task", None)
    step, f = cur["step"], facts(conn, task_id)
    if step in TERMINAL:
        return Proposal("done", f"terminal {step}", step)
    bs = task_batches(conn, task_id)
    open_bs = [b for b in bs if b["state"] in OPEN_BATCH]
    if open_bs:
        b = open_bs[0]
        kind = "problem" if b["state"] == "INCIDENT" else "wait"
        return Proposal(kind, f"batch {b['idem_key']} is {b['state']} (M2 owns it)", step)
    asm = f["assembly_id"]

    if step == "PLANNED":
        if f.get("prebuilt"):
            return Proposal("transition", "first rocket already built", step, "BUILT",
                            evidence={"assembly_id": asm})
        return Proposal("problem", "build path not enabled today (needs captain approval)", step)

    if step == "BUILT":
        q = qualification(conn, f)
        if q["ok"]:
            return Proposal("transition", "M11 nominal + 2 seeds PASSED", step, "QUALIFIED",
                            evidence={"qualification": q})
        why = "M11 has FAILED rows for this config" if q["failed"] else "waiting M11 nominal + 2 seeds"
        return Proposal("problem" if q["failed"] else "wait", why, step, evidence={"qualification": q})

    if step == "QUALIFIED":
        # Safeguard C: buy only the shortfall against on-hand stock at the spaceport (any buyer's
        # receipts count, teammates included), for the tank-capped refuel this task will load.
        want = safeguards.cap_refuel(f["refuel_t"])
        held = earmarked(conn, task_id, f["node_id"])
        short, inv = safeguards.shortfall(conn, f["node_id"], want, at_tick=tick, reserved=held)
        for com in safeguards.PROPELLANTS:
            need = short.get(com, 0.0)
            if need > 0:
                delta = min(need, config.SPOT_MAX_T)
                n = sum(1 for b in bs if b["action"].get("kind") == "spot_trade"
                        and b["action"].get("commodity") == com and b["state"] == "RECEIPT_OK")
                sub = f"{com}{n + 1}"
                return Proposal("action", f"buy {delta} t {com} (want {want[com]}, on hand {inv.get(com, 0.0)})",
                                step, action={"kind": "spot_trade", "node_id": f["node_id"],
                                              "commodity": com, "delta_tonnes": delta},
                                m2_step="buy", sub=sub, attempt=_attempt(bs, "buy", sub),
                                quote_usd=_buy_quote(catalog, com, delta, f["node_id"]))
        return Proposal("transition", "on-hand stock covers the refuel", step, "PROPELLANT_READY",
                        evidence={"on_hand_t": inv, "want_t": want, "earmarked_t": held,
                                  "bought_t": bought_t(conn, task_id)})

    if step == "PROPELLANT_READY":
        done = [b for b in _step_batches(bs, "refuel") if b["state"] == "RECEIPT_OK"]
        if done:
            return Proposal("transition", "refuel receipt ok", step, "FUELED",
                            evidence={"refuel_receipt": m2.last_receipt(done[-1]) or {},
                                      "fueled_tick": done[-1]["receipt_tick"]})
        if _step_batches(bs, "refuel") and _step_batches(bs, "refuel")[-1]["state"] == "RECEIPT_FAIL":
            return Proposal("problem", "refuel failed: check actual load/inventory before retry", step)
        r = safeguards.cap_refuel(f["refuel_t"])           # Safeguard C: within tank caps
        return Proposal("action", "refuel_assembly", step,
                        action={"kind": "refuel_assembly", "assembly_id": asm,
                                "lox_tonnes": r["lox"], "lch4_tonnes": r["lch4"], "lh2_tonnes": r["lh2"]},
                        m2_step="refuel", attempt=_attempt(bs, "refuel"), quote_usd=0.0)

    if step == "FUELED":
        up = [b for b in _step_batches(bs, "upload") if b["state"] == "RECEIPT_OK"]
        if not up and not f.get("program_id"):
            return Proposal("action", "upload ascent program", step,
                            action={"kind": "upload_flight_software", "name": f["program"]["name"],
                                    "phase": "ascent", "source": f["program_source"]},
                            m2_step="upload", attempt=_attempt(bs, "upload"), quote_usd=0.0)
        pid = f.get("program_id") or ((m2.last_receipt(up[-1]) or {}).get("created_id") if up else None)
        if not pid:
            return Proposal("problem", "upload receipt ok but no created_id", step)
        if not f.get("program_id"):
            return Proposal("transition", "record upload created_id", step, "FUELED",
                            evidence={"program_id": pid, "program_version": f["program"]["sha256"]})
        bound = [b for b in _step_batches(bs, "bind") if b["state"] == "RECEIPT_OK"]
        if bound:
            return Proposal("transition", "bind receipt ok", step, "SOFTWARE_BOUND",
                            evidence={"bound_program_id": pid})
        return Proposal("action", "bind ascent program", step,
                        action={"kind": "bind_flight_software", "assembly_id": asm, "phase": "ascent",
                                "program_id": pid},
                        m2_step="bind", attempt=_attempt(bs, "bind"), quote_usd=0.0)

    if step in ("SOFTWARE_BOUND", "WEATHER_HOLD"):
        wt, pulse = latest_packet(conn, "telemetry_pulse")
        w = (pulse or {}).get("home_weather") or {}
        fueled = f.get("fueled_tick")
        if tick is not None and fueled is not None and tick - fueled > config.FUELED_MAX_WAIT_TICKS:
            return Proposal("problem", f"fueled {tick - fueled} ticks ago without launch: cryo boil-off, "
                            "re-check actual load", step, evidence={"weather": w})
        if w.get("clearance") == "clear":
            return Proposal("transition", f"weather clear at tick {wt}", step, "WEATHER_GO",
                            evidence={"weather": w, "weather_tick": wt})
        if step == "SOFTWARE_BOUND":
            return Proposal("transition", f"weather {w.get('clearance')} (eta {w.get('next_clear_eta_ticks')})",
                            step, "WEATHER_HOLD", evidence={"weather": w, "weather_tick": wt})
        return Proposal("wait", f"weather {w.get('clearance')} eta {w.get('next_clear_eta_ticks')}", step)

    if step == "WEATHER_GO":
        ls = _step_batches(bs, "launch")
        ok = [b for b in ls if b["state"] == "RECEIPT_OK"]
        if ok:
            rc = m2.last_receipt(ok[-1]) or {}
            return Proposal("transition", "launch receipt ok", step, "LAUNCH_SENT",
                            evidence={"launch_tick": ok[-1]["receipt_tick"], "transit_id": rc.get("created_id")})
        if ls and ls[-1]["state"] == "RECEIPT_FAIL":
            summ = ((m2.last_receipt(ls[-1]) or {}).get("summary") or "").lower()
            if "weather" in summ or "scrub" in summ:
                return Proposal("transition", "launch held by weather", step, "WEATHER_HOLD")
            return Proposal("problem", f"launch failed: {summ[:120]}", step)
        gate = autonomy_gate(conn, f)
        if gate:
            return Proposal("problem", f"launch refused: {gate} (CONTRACT 11:40 rule 1)", step)
        why = stand.check_approval(conn, f"{task_id}:launch")
        if why:
            return Proposal("approval", f"captain must approve this real launch ({why})", step,
                            evidence={"approval_req_id": f"{task_id}:launch"})
        wt, pulse = latest_packet(conn, "telemetry_pulse")
        if ((pulse or {}).get("home_weather") or {}).get("clearance") != "clear":
            return Proposal("transition", "weather no longer clear", step, "WEATHER_HOLD")
        return Proposal("action", "launch_transit", step,
                        action={"kind": "launch_transit", "assembly_id": asm,
                                "destination_node": f["destination_node"],
                                "launch_azimuth_deg": f["launch_azimuth_deg"]},
                        m2_step="launch", attempt=_attempt(bs, "launch"), quote_usd=0.0)

    if step == "LAUNCH_SENT":
        fr = flight_result(conn, asm, int(f.get("launch_tick") or 0))
        if fr is None:
            return Proposal("wait", "no flight_playback yet (not a failure)", step)
        nxt = "ORBITED" if fr.get("outcome") == "success" else "LOST"
        return Proposal("transition", f"flight_playback outcome {fr.get('outcome')}", step, nxt,
                        evidence={"flight": {k: fr.get(k) for k in ("id", "tick", "outcome", "diagnostic",
                                                                    "achieved_apoapsis_m", "achieved_periapsis_m")}})

    if step == "ORBITED":
        return Proposal("transition", "in orbit: bind FDIR now (never DONE)", step, "BIND_AUTONOMY")

    if step == "BIND_AUTONOMY":
        # Per-target approved program (safeguards B): rocket -> launcher program, deployed kit -> station
        # program. kit_ids are kit-* ids: bind the assembly the kit was deployed as (M1 does not deploy kits).
        targets = [asm]
        for k in f.get("kit_ids") or []:
            ka = k if not str(k).startswith("kit") else safeguards.kit_assembly(conn, k)
            if not ka:
                return Proposal("problem", f"kit {k} not deployed yet (M1 does not deploy kits)", step)
            targets.append(ka)
        classes, meta = safeguards.asset_classes(conn), safeguards.fdir_meta(conn)
        bound_ticks = []
        for t in targets:
            pid, cls = safeguards.approved_program(conn, t, classes, meta)
            if t == asm and f.get("autonomy_program_id") and cls in ("rocket", "unknown"):
                pid = pid or f["autonomy_program_id"]
            if not pid:
                return Proposal("problem", f"in orbit: no approved autonomy program for {t} (class {cls}); "
                                "set meta default_fdir_program", step)
            cur = safeguards.current_site_program(conn, t)
            if cur and cur["program_id"] == pid:
                bound_ticks.append(cur["tick"] or 0)
                continue
            sub = t.replace(":", "_")
            mine = [b for b in _step_batches(bs, "bind_fdir") if f":{sub}:" in b["idem_key"]]
            ok = [b for b in mine if b["state"] == "RECEIPT_OK" and b["action"].get("program_id") == pid]
            if ok:
                bound_ticks.append(ok[-1]["receipt_tick"] or 0)
                continue
            return Proposal("action", f"bind_site_autonomy {pid} on {t}", step,
                            action={"kind": "bind_site_autonomy", "assembly_id": t, "program_id": pid},
                            m2_step="bind_fdir", sub=sub, attempt=_attempt(bs, "bind_fdir", sub),
                            quote_usd=0.0)
        return Proposal("transition", f"FDIR bound on {len(targets)} asset(s)", step, "AUTONOMY_VERIFY",
                        evidence={"fdir_bound_tick": max(bound_ticks or [0]), "fdir_targets": targets})

    if step == "AUTONOMY_VERIFY":
        bound_tick = int(f.get("fdir_bound_tick") or 0)
        bad = []
        for t in f.get("fdir_targets") or [asm]:
            pt, a = asm_pulse(conn, t, bound_tick + 1)
            if a is None:
                bad.append(f"{t}: no pulse after bind")
                continue
            issues = pulse_issues(a, battery_cap(conn, t))
            if issues:
                bad.append(f"{t}@{pt}: {issues}")
        if not bad:
            return Proposal("transition", "pulse healthy after FDIR bind", step, "ACTIVE")
        if tick is not None and tick > bound_tick + VERIFY_TICKS:
            return Proposal("problem", f"no healthy pulse within {VERIFY_TICKS} ticks of bind: {bad}", step)
        return Proposal("wait", f"verifying pulse: {bad}", step)

    return Proposal("problem", f"step {step} not automated today", step)


# ---------------------------------------------------------------- advancer (lock holder only)

def advance(conn, task_id: str, *, tick: int, writer: str = "daemon", client=None,
            catalog: dict | None = None) -> dict:
    """Execute one proposal. Transitions append fsm; actions go through m2.submit (send_batch checks
    writer mode and the advisory lock; budget checks money). Problems/approvals are only reported."""
    p = plan_next(conn, task_id, tick, catalog)
    out = {"proposal": p.brief()}
    if p.kind == "transition":
        cur = current(conn, task_id)
        out["version"] = append(conn, task_id, p.next_step, p.evidence, tick=tick,
                                evidence_id=json.dumps(p.evidence, default=str)[:200] if p.evidence else None,
                                expect_version=cur["version"])
    elif p.kind == "action":
        out["m2"] = m2.submit(conn, task_id=task_id, step=p.m2_step, action=p.action, quote_usd=p.quote_usd,
                              sub=p.sub, attempt=p.attempt, writer=writer, client=client, tick=tick)
    return out
