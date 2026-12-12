"""swarm/sentinel.py: BLACK-SWAN SENTINEL. Reads local files + the DB only; never calls the game server.

Usage: .venv/bin/python swarm/sentinel.py [--once] [--dry] [--every 5]

THREATS (deterministic reflex, no LLM) -> meta 'emergency_pause', logs/alerts.jsonl, human_requests 'incident':
  cash_drop      unexplained cash drop > $5k between pulses (no receipt / batch in that tick span)
  feed_stale     newest stream packet older than 90 s;  epoch  stream_epoch change
  health         our assembly at an orbital node loses >= 5% health in one pulse
  event          event packet with category impact / fault / collision
  collisions     >= 3 orbital collisions within 20 ticks at a node with an armed playbook or our asset
  fail_burst     >= 3 RECEIPT_FAIL batches within 10 ticks
OPPORTUNITIES (wake Fable, no reflex): risk_drop / risk_low / debris_halved at target nodes, macro price
  move +-25% vs 30-sample median, NEV threshold at rank 6/10 moves >= 20%, our rank moves >= 5, new RFP,
  collision burst at a node where we hold nothing (rivals hit).

Meta contract (written by this file, read by decider/autogate):
  emergency_pause = {"active": bool, "reason", "key", "scope": "global"|"nodes", "nodes": [node ids],
                     "since_tick", "until_tick", "by": "sentinel"}
                    global = integrity threats (cash drop, feed stale/epoch, receipt-fail burst, unplaced event);
                    nodes  = place-bound threats (collision burst / our asset damaged at that node) -> block only
                    playbooks headed there. Refreshed (until_tick = tick+40) while a threat persists; active
                    false when clear. A pause set by any other writer is never touched.
  black_swan_last = {"key", "kind": threat|opportunity, "severity": severe|high|medium|info, "tick",
                     "numbers": {str: number}, ["opportunity_check": true, "node"] (threats only)}
                    numbers only; a threat also carries rivals' off-Earth assets before/now, prices vs median,
                    risk/debris at the other target nodes. No text from other teams.
On any event: `decider.py --once --event <key>` (timeout 180 s); opportunities at most once per 10 ticks,
every new threat key wakes immediately (opportunity assessment of the shock).
Also: post_shock opportunity when a burst node's debris falls >= 50% from its post-burst peak and 30 ticks
pass with no new collision there.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm.common import LIVE, LOGS, ROOT, env, jload  # noqa: E402

PY = ROOT / ".venv" / "bin" / "python"
TARGET_NODES = ("leo_freeflyer", "sso_polar", "geo_ring", "lunar_gateway", "leo_return")
MACRO_SECTORS = ("beamed_energy", "orbital_compute")
SEV_RANK = {"severe": 3, "high": 2, "medium": 1, "info": 0}
LOOKBACK = 40          # ticks a one-shot threat keeps the pause condition true (= pause length)
PAUSE_TICKS = 40
WAKE_GAP = 10
STALE_S = 90
_KEY_RE = re.compile(r"[^a-z0-9_:.\-]")


def _paths(**over) -> dict:
    p = {"risk": LOGS / "risk_history.jsonl", "catalog": LIVE / "catalog.json", "macro": LIVE / "macro.json",
         "leaderboard": LIVE / "leaderboard.json", "alerts": LOGS / "alerts.jsonl",
         "macro_hist": LOGS / "macro_history.jsonl", "narration": LOGS / "narration.log",
         "state": LOGS / "sentinel_state.json", "status": LOGS / "status.json"}
    p.update({k: Path(v) for k, v in over.items() if v is not None})
    return p


def _key(s: str) -> str:
    return _KEY_RE.sub("", str(s).lower())[:40]


def _f(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def _nums(d: dict) -> dict:
    """Numbers only: drop anything that is not int/float (bool excluded)."""
    out = {}
    for k, v in (d or {}).items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        out[_key(k)[:40]] = round(float(v), 4) if isinstance(v, float) else v
    return out


def _tail_jsonl(path: Path, n: int) -> list[dict]:
    try:
        lines = path.read_text().splitlines()[-n:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
            if isinstance(r, dict):
                out.append(r)
        except ValueError:
            pass
    return out


def _ev(key, kind, severity, tick, numbers, reason, node=None) -> dict:
    """node None => integrity threat (global pause); node set => place-bound (pause scoped to that node)."""
    return {"key": _key(key), "kind": kind, "severity": severity, "tick": tick, "numbers": _nums(numbers),
            "reason": reason, "node": node}


class Sentinel:
    def __init__(self, conn, *, dry: bool = False, spawn=None, paths: dict | None = None, now=time.time):
        self.conn, self.dry, self.now = conn, dry, now
        self.p = paths or _paths()
        self.spawn = spawn or self._spawn
        self.state = jload(self.p["state"], None) or {}
        self.first_run = not self.state
        for k, d in (("fired", {}), ("latched", {}), ("health", {}), ("last_wake_tick", None),
                     ("alerts_off", None), ("baseline", {}), ("epoch", None), ("epoch_seen", None),
                     ("pending_severe", None)):
            self.state.setdefault(k, d)
        self.proc = None
        self.proc_t0 = 0.0
        self.log: list[str] = []

    # ---------------- inputs ----------------
    def _q(self, sql, args=()):
        try:
            return self.conn.execute(sql, args).fetchall()
        except Exception as e:  # noqa: BLE001
            self.log.append(f"db error {type(e).__name__}")
            return []

    def pulses(self, n=60) -> list[tuple[int, dict]]:
        rows = self._q("""SELECT tick, packet->'data' FROM stream_packets WHERE kind='telemetry_pulse'
                          AND tick IS NOT NULL ORDER BY tick DESC, seq DESC LIMIT %s""", (n,))
        seen, out = set(), []
        for t, d in rows:
            if t not in seen and isinstance(d, dict):
                seen.add(t)
                out.append((t, d))
        return sorted(out, key=lambda x: x[0])

    def current_tick(self, pulses) -> int | None:
        st = jload(self.p["status"], {}) or {}
        c = [x for x in ((pulses[-1][0] if pulses else None), st.get("tick")) if isinstance(x, int)]
        return max(c) if c else None

    def known_nodes(self) -> set:
        h = _tail_jsonl(self.p["risk"], 1)
        return set(TARGET_NODES) | set(((h[-1] if h else {}).get("risk") or {}).keys())

    def armed_nodes(self) -> set:
        nodes, known = set(), self.known_nodes()
        try:
            from daemon import playbook as pbk
            for pid in pbk.playbook_ids(self.conn, open_only=True):
                def walk(o):
                    if isinstance(o, dict):
                        for k, v in o.items():
                            if k in known:
                                nodes.add(k)
                            walk(v)
                    elif isinstance(o, list):
                        for x in o:
                            walk(x)
                    elif isinstance(o, str) and o in known:
                        nodes.add(o)
                walk(pbk.spec(self.conn, pid) or {})
        except Exception as e:  # noqa: BLE001
            self.log.append(f"playbook read error {type(e).__name__}")
        return {n for n in nodes if not n.startswith("earth")}

    # ---------------- helpers ----------------
    def _once(self, key: str, tick) -> bool:
        if key in self.state["fired"]:
            return False
        self.state["fired"][key] = tick
        return True

    def _edge(self, name: str, cond: bool, tick) -> str | None:
        """Edge-triggered latch: returns a new key when cond turns true; re-arms when it turns false."""
        lat = self.state["latched"]
        if not cond:
            lat.pop(name, None)
            return None
        if name in lat:
            return None
        lat[name] = f"{name}:{tick}"
        return lat[name]

    # ---------------- threat detectors ----------------
    def detect_threats(self, tick, pulses, armed, ours) -> tuple[list, list]:
        """Returns (new_events, active_threat_events). Active = condition true now (keeps the pause)."""
        new, active = [], []

        def hit(ev, live):
            if live:
                active.append(ev)
            if self._once(ev["key"], tick):
                new.append(ev)

        # cash drop with no receipt / batch in the span
        for (t0, d0), (t1, d1) in zip(pulses, pulses[1:]):
            c0, c1 = _f(d0.get("cash")), _f(d1.get("cash"))
            if c0 is None or c1 is None or c0 - c1 <= 5000:
                continue
            rc = self._q("""SELECT count(*) FROM stream_packets WHERE kind='action_receipt' AND tick > %s
                            AND tick <= %s""", (t0, t1))
            bt = self._q("""SELECT count(*) FROM action_batches WHERE coalesce(receipt_tick, last_send_tick,
                            first_send_tick) BETWEEN %s AND %s""", (t0, t1))
            if (rc and rc[0][0]) or (bt and bt[0][0]):
                continue
            hit(_ev(f"cash_drop:{t1}", "threat", "high", t1, {"drop_usd": c0 - c1, "cash_usd": c1, "tick": t1},
                    f"cash fell ${c0 - c1:,.0f} at tick {t1} with no receipt"), tick is not None and t1 >= tick - LOOKBACK)

        # our assemblies at orbital nodes losing >= 5% health in one pulse
        for (t0, d0), (t1, d1) in zip(pulses, pulses[1:]):
            prev = {a.get("assembly_id"): a for a in d0.get("assemblies") or [] if isinstance(a, dict)}
            for a in d1.get("assemblies") or []:
                if not isinstance(a, dict):
                    continue
                node, aid = str(a.get("node_id") or ""), a.get("assembly_id")
                h0, h1 = _f((prev.get(aid) or {}).get("health")), _f(a.get("health"))
                if not node or node.startswith("earth") or a.get("in_transit") or h0 is None or h1 is None:
                    continue
                if h0 - h1 >= 0.05:
                    hit(_ev(f"health:{_key(aid)}:{t1}", "threat", "severe", t1,
                            {"health_before": h0, "health_after": h1, "tick": t1},
                            f"an orbital assembly lost {100 * (h0 - h1):.1f}% health at tick {t1}", node=node),
                        tick is not None and t1 >= tick - LOOKBACK)

        # event packets: impact / fault / collision
        lo = (tick or 0) - 200
        known = self.known_nodes()
        for seq, t, cat, nid, msg in self._q("""SELECT seq, tick, coalesce(packet->'data'->>'category', ''),
                packet->'data'->>'node_id', coalesce(packet->'data'->>'message', '') FROM stream_packets
                WHERE kind = 'event' AND coalesce(tick, 0) >= %s ORDER BY seq DESC LIMIT 200""", (lo,)):
            if any(w in cat.lower() for w in ("impact", "fault", "collision", "rud", "thermal_runaway")):
                node = nid if nid in known else next((n for n in sorted(known) if n in msg), None)
                hit(_ev(f"event:{seq}", "threat", "high", t, {"seq": seq, "tick": t or 0},
                        f"impact/fault event seq {seq} at tick {t}", node=node),
                    tick is not None and (t or 0) >= tick - LOOKBACK)

        # RECEIPT_FAIL burst: >= 3 within 10 ticks
        fails = sorted(r[0] for r in self._q("""SELECT coalesce(receipt_tick, last_send_tick, first_send_tick)
                FROM action_batches WHERE state='RECEIPT_FAIL' AND coalesce(receipt_tick, last_send_tick,
                first_send_tick) >= %s""", ((tick or 0) - 200,)) if r[0] is not None)
        for i in range(len(fails) - 2):
            if fails[i + 2] - fails[i] <= 10:
                j = i
                while j + 1 < len(fails) and fails[j + 1] - fails[i] <= 10:
                    j += 1
                hit(_ev(f"fail_burst:{fails[i]}", "threat", "high", fails[j],
                        {"fails": j - i + 1, "first_tick": fails[i], "last_tick": fails[j]},
                        f"{j - i + 1} failed batches between ticks {fails[i]} and {fails[j]}"),
                    tick is not None and fails[j] >= tick - LOOKBACK)
                break

        # feed stale / epoch change
        r = self._q("SELECT extract(epoch FROM now() - max(received_at)), max(stream_epoch) FROM stream_packets")
        age, epoch = (r[0] if r else (None, None))
        age = _f(age)
        k = self._edge("feed_stale", age is not None and age > STALE_S, tick)
        if age is not None and age > STALE_S:
            ev = _ev(self.state["latched"]["feed_stale"], "threat", "high", tick, {"age_s": age},
                     f"ingest feed silent for {age:.0f} s")
            active.append(ev)
            if k and self._once(ev["key"], tick):
                new.append(ev)
        if epoch is not None:
            old = self.state.get("epoch")
            if old is not None and epoch != old:
                self.state["epoch_seen"] = {"key": f"epoch:{old}-{epoch}", "tick": tick, "old": old, "new": epoch}
            self.state["epoch"] = epoch
        es = self.state.get("epoch_seen")
        if es:
            ev = _ev(es["key"], "threat", "severe", es["tick"], {"old_epoch": es["old"], "new_epoch": es["new"]},
                     f"stream epoch changed {es['old']} to {es['new']}")
            hit(ev, tick is not None and es["tick"] is not None and es["tick"] >= tick - LOOKBACK)

        # orbital collision bursts (threat only where we are exposed)
        cat = jload(self.p["catalog"], {}) or {}
        by_node: dict = {}
        for imp in cat.get("recent_impacts") or []:
            if isinstance(imp, dict) and "collision" in str(imp.get("kind", "")) and isinstance(imp.get("tick"), int):
                by_node.setdefault(str(imp.get("node_id")), []).append(imp)
        lc = self.state.setdefault("last_collision", {})
        for node, imps in by_node.items():
            imps.sort(key=lambda x: x["tick"])
            ts = [x["tick"] for x in imps]
            lc[node] = max(ts[-1], lc.get(node) or 0)
            i = -1
            while i + 1 < len(ts) - 2:
                i += 1
                if ts[i + 2] - ts[i] > 20:
                    continue
                j = i
                while j + 1 < len(ts) and ts[j + 1] - ts[j] <= 20:
                    j += 1
                debris = sum(_f(x.get("debris_added_t", x.get("debris_t"))) or 0.0 for x in imps[i:j + 1])
                exposed = node in armed or node in ours
                bl = self.state.setdefault("burst_last", {})
                if isinstance(bl.get(node), list) and ts[i] <= bl[node][1]:   # same burst, older rows rolled off
                    first = bl[node][0]
                else:
                    first = ts[i]
                bl[node] = [first, ts[j]]
                nums = {"collisions": j - i + 1, "first_tick": ts[i], "last_tick": ts[j], "debris_t": debris,
                        "exposed": 1 if exposed else 0}
                if exposed:
                    ev = _ev(f"collisions:{node}:{first}", "threat", "severe", ts[j], nums,
                             f"{j - i + 1} orbital collisions at {_key(node)} ticks {ts[i]}-{ts[j]} where we are exposed",
                             node=node)
                    hit(ev, tick is not None and ts[j] >= tick - LOOKBACK)
                else:
                    ev = _ev(f"collisions:{node}:{first}", "opportunity", "high", ts[j], nums,
                             f"{j - i + 1} orbital collisions at {_key(node)} ticks {ts[i]}-{ts[j]}, "
                             f"{debris:.1f}t debris; we hold nothing there")
                    if self._once(ev["key"], tick):
                        new.append(ev)
                i = j
        return new, active

    # ---------------- opportunity detectors ----------------
    def detect_opps(self, tick) -> list:
        new = []
        hist = _tail_jsonl(self.p["risk"], 30)
        for node in TARGET_NODES:
            rs = [_f((h.get("risk") or {}).get(node)) for h in hist[-5:]]
            rs = [x for x in rs if x is not None]
            if len(rs) >= 2:
                drop = max(rs) - rs[-1]
                k = self._edge(f"risk_drop:{node}", rs[0] - rs[-1] >= 30, tick)
                if k:
                    new.append(_ev(k, "opportunity", "medium", tick, {"risk_from": rs[0], "risk_now": rs[-1]},
                                   f"risk at {node} fell {rs[0] - rs[-1]:.0f} pts to {rs[-1]:.0f}%"))
                k = self._edge(f"risk_low:{node}", rs[-1] < 25, tick)
                if k:
                    new.append(_ev(k, "opportunity", "medium", tick, {"risk_now": rs[-1], "drop_5": drop},
                                   f"risk at {node} is {rs[-1]:.1f}%, under 25%"))
            ds = [_f((h.get("debris_t") or {}).get(node)) for h in hist[-10:]]
            ds = [x for x in ds if x is not None]
            if len(ds) >= 2:
                peak = max(ds)
                k = self._edge(f"debris_halved:{node}", peak > 0.01 and ds[-1] <= peak / 2, tick)
                if k:
                    new.append(_ev(k, "opportunity", "medium", tick, {"debris_peak_t": peak, "debris_now_t": ds[-1]},
                                   f"debris at {node} fell from {peak:.2f}t to {ds[-1]:.2f}t"))

        # macro prices vs 30-sample median (we log our own samples)
        m = jload(self.p["macro"], {}) or {}
        sec = ((m.get("macro_economy") or {}).get("sectors")) or m.get("sectors") or {}
        cur = {s: _f((sec.get(s) or {}).get("clearing_price_usd")) for s in MACRO_SECTORS}
        mh = _tail_jsonl(self.p["macro_hist"], 30)
        if any(v is not None for v in cur.values()) and not self.dry:
            last_ts = _f(mh[-1].get("epoch_s")) if mh else None
            if last_ts is None or self.now() - last_ts >= 55:
                rec = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "epoch_s": int(self.now()),
                       "tick": tick, "price": cur,
                       "saturation": {s: _f((sec.get(s) or {}).get("saturation_ratio")) for s in MACRO_SECTORS}}
                with open(self.p["macro_hist"], "a") as f:
                    f.write(json.dumps(rec) + "\n")
        for s in MACRO_SECTORS:
            past = [_f((r.get("price") or {}).get(s)) for r in mh]
            past = [x for x in past if x]
            if len(past) < 5 or cur[s] is None:
                continue
            med = statistics.median(past)
            ch = (cur[s] - med) / med
            for d, cond in (("up", ch >= 0.25), ("down", ch <= -0.25)):
                k = self._edge(f"macro:{s}:{d}", cond, tick)
                if k:
                    new.append(_ev(k, "opportunity", "medium", tick, {"price_usd": cur[s], "median_usd": med,
                                                                      "change_pct": 100 * ch},
                                   f"{s} price {cur[s]:.0f} vs median {med:.0f} ({100 * ch:+.0f}%)"))

        # post-shock window: debris down >= 50% from the post-burst peak and no collision for 30 ticks
        hist_long = _tail_jsonl(self.p["risk"], 240)
        for node, (first, _last) in (self.state.get("burst_last") or {}).items():
            lastc = (self.state.get("last_collision") or {}).get(node) or _last
            ds = [(h.get("tick"), _f((h.get("debris_t") or {}).get(node))) for h in hist_long
                  if isinstance(h.get("tick"), int) and h["tick"] >= first]
            ds = [d for _t, d in ds if d is not None]
            if len(ds) < 2 or tick is None:
                continue
            peak = max(ds)
            cond = peak > 0.01 and ds[-1] <= peak / 2 and tick - lastc >= 30
            k = f"post_shock:{node}:{first}"
            if cond and self._once(_key(k), tick):
                new.append(_ev(k, "opportunity", "high", tick,
                               {"debris_peak_t": peak, "debris_now_t": ds[-1], "ticks_since_collision": tick - lastc,
                                "burst_first_tick": first}, f"post-shock window at {_key(node)}: debris "
                               f"{peak:.1f}t to {ds[-1]:.1f}t, {tick - lastc} ticks without a collision", node=node))

        # leaderboard thresholds and our rank (numbers only; names never read)
        lb = jload(self.p["leaderboard"], {}) or {}
        rows = lb.get("leaderboard") if isinstance(lb, dict) else lb
        cid = None
        try:
            r = self.conn.execute("SELECT value->>'company_id' FROM meta WHERE key='env'").fetchone()
            cid = r[0] if r else None
        except Exception:  # noqa: BLE001
            pass
        nev_at, our_rank = {}, None
        riv_val, riv_asm = 0.0, 0
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict):
                continue
            sc = r.get("score") or {}
            if not (cid and sc.get("company_id") == cid):
                riv_val += _f(sc.get("physical_off_earth_assets_value")) or 0.0
                riv_asm += int(_f(sc.get("assembly_count")) or 0)
            if isinstance(r.get("rank"), int):
                nev_at[r["rank"]] = _f(sc.get("net_economic_value", r.get("net_economic_value")))
                if cid and (sc.get("company_id") or r.get("company_id")) == cid:
                    our_rank = r["rank"]
        if rows and tick is not None:
            snaps = self.state.setdefault("rivals", [])
            if not snaps or snaps[-1][1] != round(riv_val, 2) or tick - snaps[-1][0] >= 20:
                snaps.append([tick, round(riv_val, 2), riv_asm])
                del snaps[:-60]
        base = self.state["baseline"]
        for rk in (6, 10):
            v = nev_at.get(rk)
            b = _f(base.get(f"nev{rk}"))
            if v is None:
                continue
            if b and abs(v - b) / abs(b) >= 0.20:
                k = f"nev_rank{rk}:{tick}"
                if self._once(k, tick):
                    new.append(_ev(k, "opportunity", "medium", tick, {"nev_before": b, "nev_now": v, "rank": rk},
                                   f"NEV at rank {rk} moved {100 * (v - b) / abs(b):+.0f}% to ${v:,.0f}"))
                base[f"nev{rk}"] = v
            elif not b:
                base[f"nev{rk}"] = v
        if our_rank is not None:
            b = base.get("our_rank")
            if isinstance(b, int) and abs(our_rank - b) >= 5:
                k = f"our_rank:{b}-{our_rank}:{tick}"
                if self._once(k, tick):
                    new.append(_ev(k, "opportunity", "medium", tick, {"rank_before": b, "rank_now": our_rank},
                                   f"our rank moved {b} to {our_rank}"))
                base["our_rank"] = our_rank
            elif not isinstance(b, int):
                base["our_rank"] = our_rank

        # new RFP alert lines (primed at end-of-file on first run)
        try:
            size = self.p["alerts"].stat().st_size
        except OSError:
            size = 0
        off = self.state.get("alerts_off")
        if off is None or off > size:
            self.state["alerts_off"] = size
        else:
            with open(self.p["alerts"], "rb") as f:
                f.seek(off)
                data = f.read()
            self.state["alerts_off"] = off + len(data)
            for ln in data.splitlines():
                try:
                    a = json.loads(ln)
                except ValueError:
                    continue
                if not isinstance(a, dict) or a.get("kind") != "RFP":
                    continue
                h = hashlib.sha1(str(a.get("id")).encode()).hexdigest()[:10]
                k = f"rfp:{h}"
                if self._once(k, tick):
                    req = a.get("requirements") or {}
                    new.append(_ev(k, "opportunity", "medium", tick,
                                   {"payout_usd": _f(a.get("payout")), "bid_deadline_tick": a.get("bid_deadline_tick"),
                                    "quantity": _f(req.get("quantity")), "deadline_tick": req.get("deadline_tick")},
                                   f"new RFP, payout ${_f(a.get('payout')) or 0:,.0f}"))
        return new

    def shock_numbers(self, ev) -> dict:
        """What the shock removed/changed: rivals' off-Earth assets before vs now, prices vs median, other nodes."""
        out = dict(ev["numbers"])
        snaps = self.state.get("rivals") or []
        t0 = (ev["tick"] or 0) - LOOKBACK
        before = [x for x in snaps if x[0] <= t0] or snaps[:1]
        if snaps:
            out.update({"rivals_offearth_usd_before": before[-1][1], "rivals_offearth_usd_now": snaps[-1][1],
                        "rivals_assemblies_before": before[-1][2], "rivals_assemblies_now": snaps[-1][2]})
        mh = _tail_jsonl(self.p["macro_hist"], 30)
        for s in MACRO_SECTORS:
            ps = [_f((r.get("price") or {}).get(s)) for r in mh]
            ps = [x for x in ps if x]
            if ps:
                med = statistics.median(ps)
                out[f"{s}_usd"] = ps[-1]
                out[f"{s}_vs_median_pct"] = 100 * (ps[-1] - med) / med
        h = _tail_jsonl(self.p["risk"], 1)
        h = h[-1] if h else {}
        for n in TARGET_NODES:
            if n != ev.get("node"):
                r, d = _f((h.get("risk") or {}).get(n)), _f((h.get("debris_t") or {}).get(n))
                if r is not None:
                    out[f"risk_{n}"] = r
                if d is not None:
                    out[f"debris_t_{n}"] = d
        return _nums(out)

    # ---------------- outputs ----------------
    def _meta_get(self, key):
        r = self._q("SELECT value FROM meta WHERE key=%s", (key,))
        return r[0][0] if r else None

    def _meta_put(self, key, val):
        from psycopg.types.json import Jsonb
        self.conn.execute("""INSERT INTO meta (key, value, updated_at) VALUES (%s, %s, now())
                             ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                          (key, Jsonb(val)))

    def pause(self, tick, active: list) -> str:
        cur = self._meta_get("emergency_pause") or {}
        if cur.get("active") and cur.get("by") != "sentinel":
            return "foreign pause kept"
        if active:
            top = max(active, key=lambda e: (e.get("node") is None, SEV_RANK[e["severity"]], e["tick"] or 0))
            glob = any(e.get("node") is None for e in active)
            val = {"active": True, "reason": top["reason"], "key": top["key"],
                   "scope": "global" if glob else "nodes",
                   "nodes": [] if glob else sorted({e["node"] for e in active}),
                   "since_tick": cur.get("since_tick") if cur.get("active") else tick,
                   "until_tick": (tick or 0) + PAUSE_TICKS, "by": "sentinel"}
            if not self.dry:
                self._meta_put("emergency_pause", val)
            return f"pause {'refreshed' if cur.get('active') else 'set'} until {val['until_tick']}"
        if cur.get("active") and cur.get("by") == "sentinel":
            val = dict(cur, active=False, cleared_tick=tick)
            if not self.dry:
                self._meta_put("emergency_pause", val)
            return "pause cleared"
        return "no pause"

    def _alert(self, ev):
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "type": "SENTINEL",
               "tick": ev["tick"], "key": ev["key"], "severity": ev["severity"], "message": ev["reason"],
               "numbers": ev["numbers"]}
        with open(self.p["alerts"], "a") as f:
            f.write(json.dumps(rec) + "\n")
        # keep our own lines out of the RFP reader's next read window
        try:
            self.state["alerts_off"] = max(self.state.get("alerts_off") or 0, self.p["alerts"].stat().st_size)
        except OSError:
            pass

    def _incident(self, ev):
        from psycopg.types.json import Jsonb
        self.conn.execute("""INSERT INTO human_requests (kind, title, body, tick)
                             SELECT 'incident', %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM human_requests
                             WHERE kind='incident' AND body->>'key' = %s)""",
                          (f"Sentinel: {ev['reason']}"[:200],
                           Jsonb({"key": ev["key"], "severity": ev["severity"], "numbers": ev["numbers"],
                                  "by": "sentinel"}), ev["tick"], ev["key"]))

    def _narrate(self, tick, ev):
        line = f"{time.strftime('%H:%M:%S')} t{tick} Sentinel: {ev['kind']} {ev['severity']} {ev['reason']}\n"
        with open(self.p["narration"], "a") as f:
            f.write(line)

    def _spawn(self, key: str):
        cmd = [str(PY), str(ROOT / "swarm" / "decider.py"), "--once", "--event", key]
        return subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def reap(self):
        if self.proc is None:
            return
        rc = self.proc.poll()
        if rc is None and self.now() - self.proc_t0 > 180:
            self.proc.kill()
            self.log.append("decider wake killed after 180 s")
            self.proc = None
        elif rc is not None:
            if rc != 0:
                self.log.append(f"decider wake exited {rc}")
            self.proc = None

    def wake(self, tick, ev) -> str:
        urgent = ev["severity"] == "severe" or ev.get("kind") == "threat"
        self.reap()
        if self.proc is not None:
            if urgent:
                self.state["pending_severe"] = ev["key"]
            return "decider busy"
        last = self.state.get("last_wake_tick")
        if not urgent and last is not None and tick is not None and tick - last < WAKE_GAP:
            return f"wake held (last t{last})"
        if self.dry:
            return f"would wake decider --event {ev['key']}"
        self.proc = self.spawn(ev["key"])
        self.proc_t0 = self.now()
        self.state["last_wake_tick"] = tick
        self.state["pending_severe"] = None
        return f"woke decider --event {ev['key']}"

    # ---------------- cycle ----------------
    def cycle(self) -> dict:
        self.log = []
        self.reap()
        pulses = self.pulses()
        tick = self.current_tick(pulses)
        ours = {str(a.get("node_id")) for a in ((pulses[-1][1].get("assemblies") if pulses else None) or [])
                if isinstance(a, dict) and not a.get("in_transit")}
        armed = self.armed_nodes()
        new_t, active = self.detect_threats(tick, pulses, armed, ours)
        new_o = self.detect_opps(tick)
        events = new_t + new_o
        out = {"tick": tick, "events": events, "active_threats": [e["key"] for e in active],
               "armed_nodes": sorted(armed), "our_nodes": sorted(ours)}
        out["pause"] = self.pause(tick, active)
        if not self.dry:
            for ev in events:
                if ev["kind"] == "threat":
                    self._alert(ev)
                    self._incident(ev)
                self._narrate(tick, ev)
        if events or self.state.get("pending_severe"):
            top = max(events, key=lambda e: (SEV_RANK[e["severity"]], e["kind"] == "threat", e["tick"] or 0)) \
                if events else {"key": self.state["pending_severe"], "severity": "severe", "kind": "threat"}
            if events:
                bsl = {"key": top["key"], "kind": top["kind"], "severity": top["severity"], "tick": top["tick"],
                       "numbers": top["numbers"]}
                if top["kind"] == "threat":
                    bsl["opportunity_check"] = True
                    bsl["numbers"] = self.shock_numbers(top)
                    if top.get("node"):
                        bsl["node"] = _key(top["node"])
                if not self.dry:
                    self._meta_put("black_swan_last", bsl)
                out["black_swan_last"] = bsl
            out["wake"] = self.wake(tick, top)
        if not self.dry:
            self.p["state"].write_text(json.dumps(self.state))
        out["log"] = self.log
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--every", type=float, default=5.0)
    a = ap.parse_args(argv)
    conn = env.connect(read_only=a.dry)
    s = Sentinel(conn, dry=a.dry)
    while True:
        try:
            out = s.cycle()
        except Exception as e:  # noqa: BLE001
            out = {"error": f"{type(e).__name__}: {e}"[:300]}
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            conn = env.connect(read_only=a.dry)
            s.conn = conn
        if a.once:
            if not a.dry and s.proc is not None:
                try:
                    s.proc.wait(timeout=180)
                except subprocess.TimeoutExpired:
                    s.proc.kill()
            print(json.dumps(out, indent=1, default=str))
            return 0
        if out.get("events") or out.get("error"):
            print(json.dumps({k: out.get(k) for k in ("tick", "pause", "wake", "error")}
                             | {"keys": [e["key"] for e in out.get("events") or []]}, default=str), flush=True)
        time.sleep(a.every)


if __name__ == "__main__":
    raise SystemExit(main())
