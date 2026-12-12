"""Hands-off gates for the playbook executor (daemon/playbook.py), owner decisions 2026-12-12 13:48:
gated auto-launch, $400k total cap per playbook, at most one launch.

All functions are pure reads (safe from plan_next / shadow). Every check fails closed: a missing or stale
input means "not passed", with the reason as a string.

  sustained_risk(node, pct, samples, path)   gates.max_risk_pct_sustained {node, pct, samples=20}: the last
        `samples` lines of logs/risk_history.jsonl ({"ts", "tick", "risk": {node: pct}}) are all <= pct and the
        newest line's ts is < 150 s old.
  macro_price(sector, usd, path)             gates.min_macro_price {sector, usd}: ops/live/macro.json is < 150 s
        old (mtime) and macro_economy.sectors[sector].clearing_price_usd >= usd.
  endgame_start(conn, tick)                  budget.status(...)["endgame_start_tick"]; launches refused from it.
  floor_block(conn, quote)                   newest telemetry_pulse cash - quote must stay >= meta budget floor_usd.
  spend_usd(conn, pb_id, exclude)            the playbook's non-released budget reservations (m2:<pb>:* and
        stand:pb:<pb>:*), actual fee where known else the quote held.
  earth_launches(conn, pb_id, exclude)       the playbook's launch_transit batches (every state but REJECTED; a
        failed launch counts) whose action looks like an Earth surface launch.
"""
from __future__ import annotations

import re

import json
import time
from datetime import datetime
from pathlib import Path

try:
    from . import budget, m1
except ImportError:  # imported as a top-level module from daemon/
    import budget  # type: ignore
    import m1  # type: ignore

REPO = Path(__file__).resolve().parent.parent
RISK_HISTORY = REPO / "logs" / "risk_history.jsonl"
MACRO = REPO / "ops" / "live" / "macro.json"
MAX_AGE_S = 150
DEFAULT_SAMPLES = 20
DEFAULT_MAX_TOTAL_USD = 400_000.0
SCRAP_KINDS = {"scrap_assembly"}
_now = time.time


# ---------------------------------------------------------------- playbook-level settings

def settings(pb: dict | None) -> dict:
    """{auto, cap (None = no cap), max_launches (None = no limit)} from the normalized playbook spec."""
    pb = pb or {}
    auto = pb.get("auto") is True
    cap = pb.get("max_total_usd")
    if cap is None and auto:
        cap = DEFAULT_MAX_TOTAL_USD
    ml = pb.get("max_launches")
    return {"auto": auto, "cap": None if cap is None else float(cap),
            "max_launches": None if ml is None else int(ml)}


# ---------------------------------------------------------------- file gates

def _ts(v) -> float | None:
    """epoch seconds from epoch s / epoch ms / ISO-8601 text; None if unparseable."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000.0 if v > 1e12 else float(v)
    if isinstance(v, str) and v.strip():
        s = v.strip()
        try:
            return _ts(float(s))
        except ValueError:
            pass
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            return None                      # naive time: ambiguous zone => fail closed
        return d.timestamp()
    return None


def _tail_lines(p: Path, n: int) -> list[str]:
    """Last n complete non-empty lines (a half-written last line is dropped)."""
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        chunk = 65536
        while True:
            start = max(0, size - chunk)
            f.seek(start)
            data = f.read(size - start)
            lines = data.split(b"\n")
            complete = data.endswith(b"\n")
            if not complete:
                lines = lines[:-1]           # writer mid-append
            if start > 0:
                lines = lines[1:]            # first piece may be cut
            lines = [x for x in lines if x.strip()]
            if len(lines) >= n or start == 0:
                return [x.decode("utf-8", "replace") for x in lines[-n:]]
            chunk *= 4


def sustained_risk(node: str, pct, samples=None, path: Path | None = None) -> str | None:
    """None if passed, else the reason (fail closed)."""
    n = int(samples or DEFAULT_SAMPLES)
    p = Path(path or RISK_HISTORY)
    if not node or pct is None or n < 1:
        return f"bad gate spec node={node!r} pct={pct!r} samples={samples!r}"
    try:
        lines = _tail_lines(p, n)
    except OSError as e:
        return f"risk history unreadable: {e!r}"[:120]
    if len(lines) < n:
        return f"risk history has {len(lines)} of {n} samples"
    rows = []
    for ln in lines:
        try:
            rows.append(json.loads(ln))
        except ValueError:
            return "risk history line unparseable"
    ts = _ts((rows[-1] or {}).get("ts")) if isinstance(rows[-1], dict) else None
    if ts is None:
        return "risk history newest ts unparseable"
    age = _now() - ts
    if age >= MAX_AGE_S:
        return f"risk history newest entry {int(age)} s old (>= {MAX_AGE_S} s)"
    prev = None
    for r in rows:                         # no outage hidden inside the window (refresh runs every ~60 s)
        cur = _ts((r or {}).get("ts")) if isinstance(r, dict) else None
        if cur is None:
            return "risk history sample ts unparseable"
        if prev is not None and cur - prev > MAX_GAP_S:
            return f"risk history gap {int(cur - prev)} s inside the last {n} samples (> {MAX_GAP_S} s)"
        prev = cur
    worst = None
    for r in rows:
        v = ((r or {}).get("risk") or {}).get(node) if isinstance(r, dict) else None
        try:
            v = float(v)
        except (TypeError, ValueError):
            return f"risk history sample at tick {(r or {}).get('tick')} has no risk for {node}"
        worst = v if worst is None else max(worst, v)
    if worst > float(pct):
        return f"risk at {node} {worst:.1f}% > {pct}% within the last {n} samples"
    return None


def macro_price(sector: str, usd, path: Path | None = None) -> str | None:
    """None if macro.json is fresh and the sector's clearing_price_usd >= usd, else the reason."""
    p = Path(path or MACRO)
    if not sector or usd is None:
        return f"bad gate spec sector={sector!r} usd={usd!r}"
    try:
        age = _now() - p.stat().st_mtime
        if age >= MAX_AGE_S:
            return f"macro file {int(age)} s old (>= {MAX_AGE_S} s)"
        d = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        return f"macro file unreadable: {e!r}"[:120]
    secs = ((d or {}).get("macro_economy") or {}).get("sectors") if isinstance(d, dict) else None
    s = None
    if isinstance(secs, dict):
        s = secs.get(sector)
    elif isinstance(secs, list):
        s = next((x for x in secs if isinstance(x, dict) and x.get("sector_id") == sector), None)
    try:
        price = float((s or {}).get("clearing_price_usd"))
    except (TypeError, ValueError):
        return f"no clearing_price_usd for sector {sector}"
    if price < float(usd):
        return f"{sector} clearing price ${price:.2f} < ${usd}"
    return None


# ---------------------------------------------------------------- db gates

def endgame_start(conn, tick: int | None = None) -> int | None:
    try:
        st = budget.status(conn, tick)
    except Exception:  # noqa: BLE001
        return None
    v = st.get("endgame_start_tick") if isinstance(st, dict) else None
    return None if v is None else int(v)


def pulse_cash(conn) -> tuple[int | None, float | None]:
    t, p = m1.latest_packet(conn, "telemetry_pulse")
    try:
        return t, float((p or {}).get("cash"))
    except (TypeError, ValueError):
        return t, None


def floor_block(conn, quote: float, min_floor: float | None = None) -> str | None:
    """None if newest pulse cash - quote >= max(meta budget floor_usd, min_floor), else the reason (fail closed).
    min_floor is the Fable overlay floor (fable_floor); it can only raise the meta floor, never lower it."""
    t, cash = pulse_cash(conn)
    if cash is None:
        return "cash floor: no telemetry_pulse cash"
    row = budget.get_row(conn)
    fl = (row or {}).get("floor_usd")
    if fl is None:
        return "cash floor: no meta budget floor_usd"
    fl = max(float(fl), float(min_floor)) if min_floor is not None else float(fl)
    if cash - float(quote) < fl:
        return f"cash floor: pulse cash {cash:.0f} (tick {t}) - quote {float(quote):.0f} < floor_usd {fl:.0f}"
    return None


def spend_usd(conn, pb_id: str, exclude: str | None = None) -> float:
    """Quoted + actual spend of one playbook: non-released reservations, fee_charged_usd where known."""
    a, s = f"m2:{pb_id}:", f"stand:pb:{pb_id}:"
    r = conn.execute("""SELECT COALESCE(SUM(COALESCE(fee_charged_usd, usd)), 0) FROM budget_reservations
                         WHERE status <> 'released' AND key IS DISTINCT FROM %s
                           AND (left(key, %s) = %s OR left(key, %s) = %s)""",
                     (exclude, len(a), a, len(s), s)).fetchone()
    return float(r[0] or 0)


def is_earth_launch(action: dict | None) -> bool:
    """Conservative: a launch_transit is from Earth unless it is clearly an orbital transfer
    (tof_hours given and no launch_azimuth_deg)."""
    if not action or action.get("kind") != "launch_transit":
        return False
    return not (action.get("tof_hours") is not None and action.get("launch_azimuth_deg") is None)


# Failures that leave the vehicle safely on the pad and should not use up the one launch: weather scrubs/holds and
# pad-availability refusals (a rival's public pad changed fee/access). Word-bounded, matched on receipt summaries only.
MAX_GAP_S = 180
_SCRUB = re.compile(r"\b(scrub|scrubbed|weather|clearance|hold|held|pad|tariff|lease|fee)\b", re.I)


def _summaries(receipts, note) -> str:
    out = []
    for r in (receipts or []):
        if isinstance(r, dict):
            out.append(str(r.get("summary") or ""))
    if note:
        out.append(str(note))
    return " | ".join(out)


def earth_launches(conn, pb_id: str, exclude: str | None = None) -> int:
    """Earth launch batches that count against max_launches. A batch that failed only because the pad was
    scrubbed/held for weather (the server aborts safely on the pad) does not use up the launch."""
    rows = conn.execute("""SELECT idem_key, actions, state, receipts, note FROM action_batches
                            WHERE task_id = %s AND state <> 'REJECTED' AND idem_key IS DISTINCT FROM %s""",
                        (pb_id, exclude)).fetchall()
    n = 0
    for _, acts, state, receipts, note in rows:
        if not any(is_earth_launch(a) for a in (acts or [])):
            continue
        if state == "RECEIPT_FAIL" and _SCRUB.search(_summaries(receipts, note)):
            continue
        n += 1
    return n


def committed(conn, pb_id: str) -> bool:
    """True once a playbook sent (or may have sent) a build, surface transfer or Earth launch: money is in the
    route, so peers must stay parked even if this playbook later failed."""
    rows = conn.execute("""SELECT actions FROM action_batches WHERE task_id = %s AND state <> 'REJECTED'""",
                        (pb_id,)).fetchall()
    for (acts,) in rows:
        for a in (acts or []):
            if a.get("kind") in ("build_assembly", "earth_surface_transfer") or is_earth_launch(a):
                return True
    return False


def playbook_ids(conn) -> list[str]:
    return [r[0] for r in conn.execute("""SELECT DISTINCT task_id FROM fsm WHERE kind = 'task'
                                           AND payload->>'task_type' = 'playbook'""").fetchall()]


def route_block(conn, pb_id: str, peers: list[str] | None = None) -> str | None:
    """Cross-playbook guard (one route at a time, owner cap: one launch): once any OTHER playbook has spent
    or reserved money, or sent an Earth launch, this playbook may not start costed steps."""
    for other in (peers if peers is not None else playbook_ids(conn)):
        if other == pb_id:
            continue
        s, n = spend_usd(conn, other), earth_launches(conn, other)
        if s > 0 or n > 0:
            return f"route claimed by playbook {other} (spend {s:.0f}, launches {n}); this one stays parked"
    return None


def all_earth_launches(conn, exclude: str | None = None) -> int:
    """Earth launches sent by ANY playbook (same scrub-safe counting as earth_launches)."""
    ids = {r[0] for r in conn.execute("SELECT DISTINCT task_id FROM action_batches WHERE task_id IS NOT NULL")
           .fetchall()} & set(playbook_ids(conn))
    return sum(earth_launches(conn, p, exclude) for p in sorted(ids))


DEPLOY_RE = re.compile(r"^deployed kit (?P<kit>\S+) as '(?P<label>[^']*)' \((?P<asm>[A-Za-z0-9_-]+)\)")
SECOND_LAUNCH_MIN_HEALTH = 0.5
SECOND_LAUNCH_MIN_TICKS = 100


def second_launch_evidence(conn, tick: int | None) -> str | None:
    """None when code evidence allows a 2nd Earth launch: in the newest telemetry_pulse an own assembly sits at an
    orbital node (not earth_*, not in transit) with health >= 0.5, and its ok 'deployed kit ... (asm)' receipt is
    >= 100 ticks old. Else the reason (fail closed)."""
    if tick is None:
        return "launch evidence: tick unknown"
    try:
        _, p = m1.latest_packet(conn, "telemetry_pulse")
        rows = conn.execute("""SELECT tick, packet->'data'->>'summary' FROM stream_packets
                                WHERE kind = 'action_receipt' AND packet->'data'->>'ok' = 'true'""").fetchall()
    except Exception:  # noqa: BLE001
        return "launch evidence: read failed"
    deployed: dict = {}
    for t, summ in rows:
        m = DEPLOY_RE.match(str(summ or ""))
        if m and isinstance(t, int):
            deployed[m["asm"]] = min(t, deployed.get(m["asm"], t))
    for a in ((p or {}).get("assemblies") or []):
        if not isinstance(a, dict):
            continue
        node, aid = str(a.get("node_id") or ""), a.get("assembly_id")
        try:
            h = float(a.get("health"))
        except (TypeError, ValueError):
            continue
        if node and not node.startswith("earth") and not a.get("in_transit") and h >= SECOND_LAUNCH_MIN_HEALTH \
                and aid in deployed and int(tick) - deployed[aid] >= SECOND_LAUNCH_MIN_TICKS:
            return None
    return (f"launch evidence: no own orbital assembly with health >= {SECOND_LAUNCH_MIN_HEALTH} and "
            f">= {SECOND_LAUNCH_MIN_TICKS} ticks since its deploy receipt")


def human_approved(conn, req_id: str) -> bool:
    """An answered approve for req_id written by a person (not by this module's auto approvals)."""
    rows = conn.execute("""SELECT answer FROM human_requests WHERE kind = 'approval' AND body->>'req_id' = %s
                             AND status IN ('answered', 'closed')""", (req_id,)).fetchall()
    for (ans,) in rows:
        d = ans.get("decision", ans.get("answer", ans.get("choice"))) if isinstance(ans, dict) else ans
        by = str(ans.get("by") or "") if isinstance(ans, dict) else ""
        if isinstance(d, str) and d.strip().lower() in ("approve", "approved", "批准", "同意") \
                and not by.startswith("autogate"):
            return True
    return False


# ---------------------------------------------------------------- Fable soft-decision overlay (owner 2026-12-12 14:09)
# swarm/decider.py writes meta 'fable_policy'. Fable may only: pause costed steps, arm ONE exclusive playbook (others
# parked), and set the soft gate numbers (sustained-risk pct/samples, macro min price) within the bounds below.
# Hard rails (max_total_usd, cash floor, max_launches, endgame/not_after_tick, route lock, allowed kinds, send_batch
# quotes, writer lock) are never read from the policy. Missing / stale / invalid policy => None => playbook gates.
FABLE_DECISIONS = ("hold", "arm", "pause", "resume", "set_gates")
FABLE_SOFT_DECISIONS = ("arm", "set_gates")      # only these carry gate numbers (a hold never relaxes anything)
FABLE_BOUNDS = {"risk_pct": (5.0, 25.0), "samples": (10, 30), "price_usd": (200.0, 450.0)}
FABLE_MAX_VALID_TICKS = 60
# Owner 2026-12-12 14:26 "让fable合理估计风险自行判断": Fable also sets budget_usd (replaces each exclusive playbook's
# max_total_usd), max_launches (global, 1..2; 2 only with code evidence) and enable_playbooks (optional playbooks).
# Outer bounds below are code constants Fable cannot change. Knobs apply while the policy is valid and its decision
# is not 'hold' (a hold, incl. the decider's fallback, means playbook defaults).
OUTER_FLOOR_USD = 3_000_000.0          # cash after any costed step under a Fable policy stays >= this
FABLE_BUDGET_BOUNDS = (0.0, 1_000_000.0)
FABLE_LAUNCH_BOUNDS = (1, 2)
FABLE_RISK_EST_MAX = 200
_PB_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _clamp(v, lo, hi, cast=float):
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = cast(v)
    except (TypeError, ValueError):
        return None
    if x != x:                                   # NaN
        return None
    return max(lo, min(hi, x))


def validate_policy(raw) -> dict | None:
    """Whitelisted, clamped copy of a fable_policy value, or None if anything is off (fail closed)."""
    if not isinstance(raw, dict):
        return None
    d = raw.get("decision")
    if d not in FABLE_DECISIONS:
        return None
    try:
        pt, vu = int(raw.get("tick")), int(raw.get("valid_until_tick"))
    except (TypeError, ValueError):
        return None
    if isinstance(raw.get("tick"), bool) or vu < pt or vu - pt > FABLE_MAX_VALID_TICKS:
        return None
    pb = raw.get("playbook_id")
    if d == "arm" and (not isinstance(pb, str) or not pb):
        return None
    out = {"decision": d, "playbook_id": pb if d == "arm" else None, "tick": pt, "valid_until_tick": vu,
           "risk_pct": None, "samples": None, "price_usd": None}
    if d in FABLE_SOFT_DECISIONS:
        r = _clamp(raw.get("risk_pct"), *FABLE_BOUNDS["risk_pct"])
        s = _clamp(raw.get("samples"), *FABLE_BOUNDS["samples"], cast=int)
        p = _clamp(raw.get("price_usd"), *FABLE_BOUNDS["price_usd"])
        if r is None or s is None or p is None:
            return None
        out.update(risk_pct=r, samples=s, price_usd=p)
    # ---- owner 14:26 knobs (absent => default; present but malformed => whole policy invalid, fail closed)
    out.update(budget_usd=None, cash_at_policy=None, max_launches=None, enable_playbooks=[], risk_estimate=None)
    if raw.get("budget_usd") is not None:
        b = _clamp(raw.get("budget_usd"), *FABLE_BUDGET_BOUNDS)
        c = _clamp(raw.get("cash_at_policy"), 0.0, 1e12)
        if b is None:
            return None
        if c is not None and c > 0:                    # no trusted cash at policy time => budget ignored (defaults)
            out.update(budget_usd=b, cash_at_policy=c)
    if raw.get("max_launches") is not None:
        ml = raw.get("max_launches")
        if isinstance(ml, float) and ml % 1:
            return None
        ml = _clamp(ml, *FABLE_LAUNCH_BOUNDS, cast=int)
        if ml is None:
            return None
        out["max_launches"] = ml
    ep = raw.get("enable_playbooks")
    if ep is not None:
        if not isinstance(ep, list) or not all(isinstance(x, str) and _PB_ID_RE.match(x) for x in ep):
            return None
        out["enable_playbooks"] = sorted(set(ep))
    re_ = raw.get("risk_estimate")
    if isinstance(re_, str):
        out["risk_estimate"] = re_.replace("\n", " ")[:FABLE_RISK_EST_MAX]
    return out


def _knobs(pol: dict | None) -> dict | None:
    return pol if pol and pol["decision"] != "hold" else None


def fable_cap(pol: dict | None, pb: dict | None, default_cap: float | None) -> float | None:
    """Exclusive playbook's max_total_usd under the policy: budget_usd replaces it; else the playbook's own."""
    k = _knobs(pol)
    if k and k.get("budget_usd") is not None and (pb or {}).get("exclusive"):
        return float(k["budget_usd"])
    return default_cap


def fable_floor(pol: dict | None) -> float | None:
    """Overlay cash floor: None without a valid policy; else max(cash_at_policy - budget_usd, OUTER_FLOOR_USD)
    (just OUTER_FLOOR_USD when no budget). Applied on top of meta budget floor_usd, never written to it."""
    if not pol:
        return None
    k = _knobs(pol)
    if k and k.get("budget_usd") is not None and k.get("cash_at_policy") is not None:
        return max(float(k["cash_at_policy"]) - float(k["budget_usd"]), OUTER_FLOOR_USD)
    return OUTER_FLOOR_USD


def fable_launch_limit(conn, pol: dict | None, tick: int | None) -> tuple[int | None, str]:
    """(global Earth-launch limit across all playbooks, why). None without a valid policy (playbook max_launches
    apply). 2 only if Fable set 2 AND second_launch_evidence holds; otherwise 1."""
    if not pol:
        return None, "no policy"
    k = _knobs(pol)
    if k and k.get("max_launches") == 2:
        why = second_launch_evidence(conn, tick)
        return (2, "fable 2 + evidence") if why is None else (1, f"fable asked 2; {why}")
    return 1, "fable 1" if k else "hold => 1"


def optional_block(pol: dict | None, pb_id: str, pb: dict | None) -> str | None:
    """An "optional": true playbook runs (free or costed) only while a valid, non-hold policy enables it."""
    if not (pb or {}).get("optional"):
        return None
    k = _knobs(pol)
    if k and pb_id in (k.get("enable_playbooks") or []):
        return None
    return f"optional playbook {pb_id} parked (not in a valid fable enable_playbooks)"


def fable_policy(conn, tick: int | None) -> dict | None:
    """The live, validated Fable policy for `tick`, else None (never raises)."""
    if tick is None:
        return None
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'fable_policy'").fetchone()
    except Exception:  # noqa: BLE001
        return None
    pol = validate_policy(row[0] if row else None)
    if pol is None or not (pol["tick"] <= int(tick) <= pol["valid_until_tick"]):
        return None
    return pol


def fable_block(pol: dict | None, pb_id: str, pb: dict | None) -> str | None:
    """Reason a costed step (or Earth launch) of pb_id is held by the policy, else None."""
    if not pol:
        return None
    if pol["decision"] == "pause":
        return f"fable pause (policy tick {pol['tick']}, valid to {pol['valid_until_tick']})"
    if pol["decision"] == "arm":
        if (pb or {}).get("optional") and pb_id in (pol.get("enable_playbooks") or []):
            return None                          # an optional playbook Fable enabled runs beside the armed route
        if pol["playbook_id"] != pb_id:
            return f"fable armed playbook {pol['playbook_id']}; {pb_id} parked"
        if not (pb or {}).get("exclusive"):
            return f"fable arm of {pb_id} ignored: not an exclusive playbook"
    return None


def fable_gates(pol: dict | None, ms: dict | None, mp: dict | None) -> tuple[dict | None, dict | None]:
    """Soft gates with Fable's numbers substituted (node / sector stay the playbook's; absent gates stay absent)."""
    if not pol or pol["decision"] not in FABLE_SOFT_DECISIONS:
        return ms, mp
    if isinstance(ms, dict):
        ms = dict(ms, pct=pol["risk_pct"], samples=pol["samples"])
    if isinstance(mp, dict):
        mp = dict(mp, usd=pol["price_usd"])
    return ms, mp


# ---------------------------------------------------------------- emergency pause (HARD rail, owner 2026-12-12 14:40)
# swarm/sentinel.py writes meta 'emergency_pause' = {"active", "reason", "key", "since_tick", "until_tick", "by"}.
# While active and tick <= until_tick, every costed step and every Earth launch of every playbook waits. Read in
# playbook.gate_block BEFORE any Fable knob: no fable_policy (arm/set_gates/budget/launches) can lift it. Free steps
# (quote 0, not an Earth launch) still run. Parsing: only a literal true 'active' pauses; anything unreadable about
# the window (until_tick missing/bad, tick unknown) keeps the pause on (fail closed); an unparseable value pauses only
# if its 'active' key is literally true, otherwise it is ignored.
_ACTIVE_TRUE_RE = re.compile(r'"active"\s*:\s*true\b')
_PAUSE_TXT_RE = re.compile(r"[^A-Za-z0-9 ._:\-]")


def emergency_state(conn, tick: int | None) -> dict | None:
    """{"why", "scope": "global"|"nodes", "nodes": set} while the sentinel's pause holds at `tick`, else None.
    Scope (owner 14:44): "nodes" with a non-empty list of node ids pauses only playbooks targeting them; a missing,
    unknown or malformed scope/nodes means "global" (fail closed). Never raises."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'emergency_pause'").fetchone()
    except Exception:  # noqa: BLE001  meta unreadable: nothing to read 'active' from => no pause
        return None
    raw = row[0] if row else None
    if raw is None:
        return None
    if isinstance(raw, (str, bytes)):
        s = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        try:
            raw = json.loads(s)
        except ValueError:
            return ({"why": "EMERGENCY PAUSE (unparseable value, active true)", "scope": "global", "nodes": set()}
                    if _ACTIVE_TRUE_RE.search(s) else None)
    if not isinstance(raw, dict) or raw.get("active") is not True:
        return None
    ut = raw.get("until_tick")
    if tick is not None and ut is not None and not isinstance(ut, bool):
        try:
            if int(tick) > int(ut):
                return None                      # expired
        except (TypeError, ValueError):
            pass                                 # unreadable window => still paused (fail closed)
    nodes = raw.get("nodes")
    scoped = (raw.get("scope") == "nodes" and isinstance(nodes, list) and nodes
              and all(isinstance(n, str) and n for n in nodes))
    why = _PAUSE_TXT_RE.sub("", str(raw.get("reason") or raw.get("key") or "black swan"))[:120]
    by = _PAUSE_TXT_RE.sub("", str(raw.get("by")))[:24]
    sc = f"nodes {','.join(_PAUSE_TXT_RE.sub('', n)[:32] for n in nodes[:8])}" if scoped else "global"
    return {"why": f"EMERGENCY PAUSE ({why}; {sc}; since {raw.get('since_tick')}, until {ut}, by {by})",
            "scope": "nodes" if scoped else "global", "nodes": set(nodes) if scoped else set()}


def pause_targets(pb: dict | None, action: dict | None = None) -> tuple[set, bool]:
    """(target nodes, known). Spec "target_node" (str or list of str) overrides; else every launch_transit
    destination_node in the playbook, plus the filled action's. A missing/placeholder destination => known False."""
    pb, known, out = pb or {}, True, set()
    tn = pb.get("target_node")
    if isinstance(tn, str) and tn:
        return {tn}, True
    if isinstance(tn, list) and tn and all(isinstance(x, str) and x for x in tn):
        return set(tn), True
    acts = [a for s in pb.get("steps") or [] for a in (s.get("actions") or [])] + ([action] if action else [])
    for a in acts:
        if isinstance(a, dict) and a.get("kind") == "launch_transit":
            d = a.get("destination_node")
            if isinstance(d, str) and d and "{{" not in d:
                out.add(d)
            else:
                known = False
    return out, known


def emergency_pause(conn, tick: int | None, pb: dict | None = None, action: dict | None = None) -> str | None:
    """Reason while the sentinel's pause holds for this playbook at `tick`, else None (never raises).
    Global scope: every playbook. Nodes scope: playbooks whose target node is paused, or whose target is unknown."""
    st = emergency_state(conn, tick)
    if st is None:
        return None
    if st["scope"] == "global":
        return st["why"]
    tg, known = pause_targets(pb, action)
    hit = sorted(tg & st["nodes"])
    if hit:
        return f"{st['why']}: target {_PAUSE_TXT_RE.sub('', hit[0])[:32]} paused"
    if not known:
        return f"{st['why']}: target node unknown (fail closed)"
    return None
