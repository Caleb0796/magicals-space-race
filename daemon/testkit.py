"""Offline test helpers for the daemon line. Never sends to the game server.

block_live_http()  makes ground.common.make_client and SpaceRaceClient raise, so a missing client=
                   in a test can never POST for real (tests hold a lock and set writer=daemon).
TestDB(prefix)     throwaway schema on local PG (PG_DSN) with ground/schema.sql + daemon/schema_daemon.sql,
                   a random advisory lock number (never 7210212/7210213), dropped on close.
fake_summary()     receipt texts in the live server's exact shapes (see stream_packets, ticks 344-1015).
"""
from __future__ import annotations

import os
import random
import sys
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from daemon import budget, env  # noqa: E402


def block_live_http() -> None:
    def _no(*a, **k):
        raise RuntimeError("live HTTP blocked in offline tests (pass a fake client)")
    import ground.common as gcommon
    import ground.spacerace_client as gsc
    gcommon.make_client = _no
    gsc.SpaceRaceClient.__init__ = _no
    for name in ("common", "spacerace_client"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "make_client"):
            m.make_client = _no


class FakeClient:
    def __init__(self, response=None):
        self.sent = []
        self.response = response or {"ok": True, "queued": 1, "deduplicated": False}

    def submit_actions(self, actions, idempotency_key=None):
        self.sent.append((idempotency_key, actions))
        return dict(self.response)


def fake_summary(a: dict, created_id: str | None = None) -> str:
    k = a.get("kind")
    asm = a.get("assembly_id")
    if k == "spot_trade":
        t = float(a["delta_tonnes"])
        return f"bought {t:.2f}t {a['commodity']} at {a.get('node_id', 'earth_ladakh')} for ${round(t * 160)} ($160/t)"
    if k == "refuel_assembly":
        lox, lh2, lch4 = (float(a.get(x) or 0) for x in ("lox_tonnes", "lh2_tonnes", "lch4_tonnes"))
        return (f"refueled {asm} at earth_ladakh: onboard now {lox + lh2 + lch4:.2f}t total (LOX {lox:.1f}, "
                f"LH2 {lh2:.1f}, LCH4 {lch4:.1f}, RP1 0.0, Xe 0.0) / 520.0t cap")
    if k == "upload_flight_software":
        return f"compiled & uploaded Ascent flight software '{a['name']}' ({created_id or 'gnc-1'})"
    if k == "bind_flight_software":
        return f"bound Ascent GNC 'ascent' ({a['program_id']}) to {asm}"
    if k == "bind_site_autonomy":
        return f"bound Edge Site Autonomy 'prog' ({a['program_id']}) to {asm} (0-lag local control active)"
    if k == "launch_transit":
        return (f"ORBIT ACHIEVED (flt-1): Orbit achieved at T+553.5s: 198.1 x 203.9 km | az="
                f"{a.get('launch_azimuth_deg')}° | {asm}")
    if k == "deploy_kit":
        return f"deployed kit {a['kit_id']} as 'station' ({created_id or 'asm-9'}) at leo_return"
    return f"{k} done"


class TestDB:
    def __init__(self, prefix: str, writer: str = "daemon"):
        self.schema = f"{prefix}_{os.getpid()}_{random.randint(1000, 9999)}"
        self.lock = random.randint(10**9, 2 * 10**9)
        self.seq = 5000
        with psycopg.connect(env.get("PG_DSN"), autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {self.schema}")
        self.c = self.connect()
        self.c.execute((REPO / "ground" / "schema.sql").read_text())
        self.c.execute((HERE / "schema_daemon.sql").read_text())
        self.c.execute("UPDATE meta SET value = %s WHERE key = 'writer_lock'", (Jsonb({"lock_id": self.lock}),))
        self.c.execute("""INSERT INTO meta (key, value) VALUES ('writer', %s), ('allowed_kinds', %s),
                          ('default_fdir_program', %s), ('env', %s)""",
                       (Jsonb({"writer": writer}),
                        Jsonb({"kinds": ["spot_trade", "refuel_assembly", "upload_flight_software",
                                         "bind_flight_software", "launch_transit", "bind_site_autonomy"]}),
                        Jsonb({"program_id": "edge-37273", "station_program_id": "edge-37272"}),
                        Jsonb({"mode": "test", "company_id": "co-test"})))
        self.c.execute("""INSERT INTO stream_cursor (company_id, stream_epoch, local_recovery, last_seq)
                          VALUES ('co-test', 7, 0, 0)""")

    def connect(self, autocommit: bool = True):
        return psycopg.connect(env.get("PG_DSN"), autocommit=autocommit, options=f"-c search_path={self.schema}")

    def take_lock(self, c=None):
        (c or self.c).execute("SELECT pg_advisory_lock(%s)", (self.lock,))

    def budget(self, cash=3_000_000.0, tick=1000, cap=1_300_000):
        budget.ensure_row(self.c, hourly_cap_usd=cap)
        budget.note_cash(self.c, cash, tick, source="test")

    def pkt(self, kind: str, tick: int, data: dict, epoch: int = 7):
        self.seq += 1
        self.c.execute("""INSERT INTO stream_packets (stream_epoch, local_recovery, seq, company_id, tick, kind,
                          packet, source) VALUES (%s, 0, %s, 'co-test', %s, %s, %s, 'test')""",
                       (epoch, self.seq, tick, kind, Jsonb({"seq": self.seq, "tick": tick, "kind": kind,
                                                            "data": data})))
        return self.seq

    def receipt(self, tick: int, summary: str, ok: bool = True, created_id: str | None = None):
        return self.pkt("action_receipt", tick, {"ok": ok, "summary": summary, "created_id": created_id,
                                                 "tick": tick})

    def pulse(self, tick: int, assemblies: list, cash: float = 3_000_000.0, clearance: str = "clear"):
        return self.pkt("telemetry_pulse", tick, {"tick": tick, "cash": cash, "assemblies": assemblies,
                                                  "home_weather": {"clearance": clearance,
                                                                   "next_clear_eta_ticks": 0}})

    def close(self):
        try:
            self.c.close()
        except Exception:  # noqa: BLE001
            pass
        with psycopg.connect(env.get("PG_DSN"), autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")


def asm(aid, label, node, bus=280.0, batt=60.0, fault=False, health=0.97):
    return {"assembly_id": aid, "label": label, "node_id": node, "in_transit": False, "bus_temp_k": bus,
            "battery_kwh": batt, "has_fault": fault, "health": health, "power_ratio": 1.0}


class Checks:
    def __init__(self):
        self.n = 0

    def __call__(self, name, cond, detail=""):
        if not cond:
            raise AssertionError(f"FAIL {name} {detail}")
        self.n += 1
        print(f"ok  {name}", flush=True)
