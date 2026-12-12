"""Offline tests: zero-g route kinds in ground/send_batch.py (strict fields, accept/refuse) and
daemon/budget.quote_action. Throwaway schema on local PG; FakeClient only (live HTTP blocked).

Run: .venv/bin/python daemon/test_send_kinds.py
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from psycopg.types.json import Jsonb  # noqa: E402

from daemon import budget, config, stand  # noqa: E402
from daemon.testkit import Checks, FakeClient, TestDB, asm, block_live_http  # noqa: E402
from ground import send_batch as sb  # noqa: E402

block_live_http()
config.HOME = "earth_esrange"
CAT = config.load_catalog_latest()
check = Checks()
SITE_SRC = "def step_site(telem, mem):\n    return {'enabled': True}\n"
FLT_SRC = "def step(telem, mem):\n    return {'throttle': 0.0}\n"


def main() -> None:
    db = TestDB("sendk")
    try:
        db.take_lock()
        db.c.execute("UPDATE meta SET value = %s WHERE key = 'allowed_kinds'",
                     (Jsonb({"kinds": config.ALLOWED_KINDS["zero_g_route"] + ["scrap_assembly", "repair_assembly"]}),))
        cl = FakeClient()
        n = [0]

        def send(a, est=0.0, catalog=None):
            n[0] += 1
            return sb.send_batch(db.c, f"t:{n[0]}", [a], writer="daemon", client=cl, tick=1000,
                                 est_spend_usd=est, catalog=catalog)

        def ok(name, a, est=0.0):
            before = len(cl.sent)
            r = send(a, est)
            check(f"accept {name}", r["state"] == "QUEUED" and len(cl.sent) == before + 1
                  and cl.sent[-1][1] == [{k: v for k, v in a.items() if k != "_approval"}], r)
            return r

        def bad(name, a, reason, est=0.0, catalog=None):
            before = len(cl.sent)
            r = send(a, est, catalog)
            check(f"refuse {name}", r["state"] == "REFUSED" and str(r.get("reason", "")).startswith(reason)
                  and len(cl.sent) == before, r)

        # ---- field tables match spacerace-docs/schema.json exactly
        sch = {x["kind"]: x for x in json.loads((REPO / "spacerace-docs" / "schema.json").read_text())["actions"]}
        check("FIELDS == schema.json fields for every validated kind",
              all(set(sch[k]["fields"]) == sb.FIELDS[k] for k in sb.FIELDS),
              {k: set(sch[k]["fields"]) ^ sb.FIELDS[k] for k in sb.FIELDS if set(sch[k]["fields"]) != sb.FIELDS[k]})
        check("REQUIRED == schema.json required (minus kind)",
              all(set(sch[k]["required"]) - {"kind"} == set(sb.REQUIRED[k]) for k in sb.FIELDS))

        # ---- register_blueprint
        bp = {"kind": "register_blueprint", "name": "magicals_zfab_bp1", "frame": "frame_orbital",
              "modules": ["shipyard_core", "solar_array", "radiator"]}
        ok("register_blueprint", bp)
        bad("register_blueprint unknown field", dict(bp, name="b2", dry_mass_t=9.0), "unknown_fields:register_blueprint")
        bad("register_blueprint module not in catalog", dict(bp, name="b3", modules=["warp_drive"]),
            "register_blueprint_bad_modules")
        bad("register_blueprint frame is not a frame", dict(bp, name="b4", frame="solar_array"),
            "register_blueprint_bad_frame")
        bad("register_blueprint empty modules", dict(bp, name="b5", modules=[]), "register_blueprint_modules")
        bad("register_blueprint no catalog", dict(bp, name="b6"), "register_blueprint_no_catalog_modules", catalog={})

        # ---- uploads / binds (incl. atmospheric_reentry)
        ok("upload_site_autonomy", {"kind": "upload_site_autonomy", "name": "magicals_zfab_v1", "source": SITE_SRC})
        bad("upload_site_autonomy without step_site", {"kind": "upload_site_autonomy", "name": "x", "source": FLT_SRC},
            "upload_source_must_define")
        bad("upload_site_autonomy > 24576 B",
            {"kind": "upload_site_autonomy", "name": "x2", "source": SITE_SRC + "#" * 24576}, "upload_source_must_define")
        ok("bind_site_autonomy", {"kind": "bind_site_autonomy", "assembly_id": "asm-fab", "program_id": "magicals_zfab_v1"})
        bad("bind_site_autonomy unknown field",
            {"kind": "bind_site_autonomy", "assembly_id": "asm-fab2", "program_id": "p", "phase": "ascent"},
            "unknown_fields:bind_site_autonomy")
        ok("upload_flight_software atmospheric_reentry",
           {"kind": "upload_flight_software", "name": "reentry-v1", "phase": "atmospheric_reentry", "source": FLT_SRC})
        bad("upload_flight_software bad phase",
            {"kind": "upload_flight_software", "name": "r2", "phase": "reentry", "source": FLT_SRC}, "bad_flight_phase")
        ok("bind_flight_software atmospheric_reentry",
           {"kind": "bind_flight_software", "assembly_id": "asm-ret", "phase": "atmospheric_reentry",
            "program_id": "reentry-v1"})
        bad("bind_flight_software missing program_id",
            {"kind": "bind_flight_software", "assembly_id": "asm-ret2", "phase": "ascent"}, "missing_fields")

        # ---- build_assembly (quote 101,200 = 110,000 x 0.92)
        build = {"kind": "build_assembly", "blueprint_id": "magicals_zfab_bp1", "node_id": "earth_esrange",
                 "packed": True, "label": "magicals-zfab-1"}
        q_build = budget.quote_action(build, CAT)
        check("build quote = (34k+52k+15k+9k) x 0.92 = 101,200", q_build == 101_200.0, q_build)
        bad("build_assembly est_spend below quote", build, "est_spend_below_quote", est=100_000)
        ok("build_assembly packed at HOME", build, est=q_build)
        bad("build_assembly not at HOME", dict(build, node_id="earth_ladakh", label="k2"),
            "build_assembly_node_must_be_home", est=1e6)
        bad("build_assembly label > 64", dict(build, label="x" * 65), "label_must_be_1_to_64", est=1e6)
        bad("build_assembly packed not bool", dict(build, packed="yes", label="k3"), "field_must_be_bool:packed", est=1e6)
        bad("build_assembly local fabrication", dict(build, use_local_fabrication=True, label="k4"),
            "build_assembly_local_fabrication", est=1e6)
        bad("build_assembly unknown blueprint => no quote (never 0)",
            dict(build, blueprint_id="bp-unknown", label="k5"), "no_quote:build_assembly", est=1e9)
        bad("build_assembly unknown field", dict(build, quantity=2, label="k6"), "unknown_fields:build_assembly", est=1e6)

        # ---- deploy_kit
        ok("deploy_kit", {"kind": "deploy_kit", "kit_id": "magicals-zfab-1"})
        bad("deploy_kit unknown field", {"kind": "deploy_kit", "kit_id": "k9", "node_id": "sso_polar"},
            "unknown_fields:deploy_kit")

        # ---- spot_trade buys / sells
        for com, t in (("refined_rare", 0.86), ("silicon", 0.69), ("water_ice", 2.75), ("lox", 416.0)):
            a = {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": com, "delta_tonnes": t}
            q = budget.quote_action(a, CAT)
            ok(f"spot BUY {com} {t}t (quote {q})", a, est=q)
        bad("spot BUY refined_rare over route max 3 t",
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "refined_rare", "delta_tonnes": 3.5},
            "spot_trade_buy_over_route_max", est=1e9)
        bad("spot BUY pgms not a route input",
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "pgms", "delta_tonnes": 1.0},
            "spot_trade_commodity_not_allowed", est=1e9)
        bad("spot BUY away from HOME",
            {"kind": "spot_trade", "node_id": "earth_ladakh", "commodity": "silicon", "delta_tonnes": 1.0},
            "spot_trade_buy_not_at_home", est=1e9)
        bad("spot BUY with est_spend 0 (quote missing upstream)",
            {"kind": "spot_trade", "node_id": "earth", "commodity": "water_ice", "delta_tonnes": 1.0},
            "est_spend_below_quote")
        bad("spot BUY lox over 500 t",
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": 501.0},
            "spot_trade_over_500t", est=1e9)
        bad("spot delta 0", {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": 0},
            "spot_trade_bad_delta_tonnes")
        for com in config.ROUTE["export_goods"]:   # any earth_* node (earth_kourou: no open buy holds its lock)
            ok(f"spot SELL export {com}",
               {"kind": "spot_trade", "node_id": "earth_kourou", "commodity": com, "delta_tonnes": -1.5})
        bad("spot SELL non-export lox",
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": -5.0},
            "spot_trade_sell_not_export_good")
        bad("spot SELL at orbital node",
            {"kind": "spot_trade", "node_id": "sso_polar", "commodity": "zblan_fiber", "delta_tonnes": -1.0},
            "spot_trade_sell_not_at_earth_node")
        bad("spot SELL at 'earth' alias (earth_* only)",
            {"kind": "spot_trade", "node_id": "earth", "commodity": "pgms", "delta_tonnes": -1.0},
            "spot_trade_sell_not_at_earth_node")
        bad("spot unknown field",
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": 1.0, "price": 1},
            "unknown_fields:spot_trade", est=1e9)

        # ---- launch_transit (surface from HOME; return leg from orbit)
        db.pulse(1000, [asm("asm-lifter", "magicals-lifter", "earth_esrange"),
                        asm("asm-retleg", "magicals-ret", "sso_polar"),
                        asm("asm-elsewhere", "other", "earth_ladakh")])
        up = {"kind": "launch_transit", "assembly_id": "asm-lifter", "destination_node": "sso_polar",
              "launch_azimuth_deg": -14.9, "kits": ["magicals-zfab-1"],
              "cargo": {"refined_rare": 0.86, "silicon": 0.69, "water_ice": 2.75}}
        bad("launch azimuth outside HOME corridor", dict(up, launch_azimuth_deg=100.0), "launch_azimuth_outside_home_corridor")
        bad("launch surface without azimuth", {k: v for k, v in up.items() if k != "launch_azimuth_deg"},
            "launch_azimuth_required_for_surface_launch")
        bad("launch destination + target triple",
            dict(up, target_body="earth", target_lat_deg=67.9, target_lon_deg=21.1), "launch_destination_xor_target")
        bad("launch weather_override true", dict(up, weather_override=True), "launch_weather_override_refused")
        bad("launch cargo over 13.5 t", dict(up, cargo={"water_ice": 14.0}), "launch_cargo_over_max_t")
        bad("launch cargo bad commodity", dict(up, cargo={"unobtainium": 1.0}), "launch_cargo_bad_commodity")
        bad("launch unknown field", dict(up, payload_mass_t=13.0), "unknown_fields:launch_transit")
        bad("launch from a non-HOME spaceport", dict(up, assembly_id="asm-elsewhere", launch_azimuth_deg=60.0),
            "launch_surface_origin_not_home")
        bad("launch unknown origin, no azimuth, orbital destination",
            {"kind": "launch_transit", "assembly_id": "asm-ghost", "destination_node": "sso_polar"},
            "launch_azimuth_required_for_surface_launch")
        ok("launch_transit surface, kits + cargo, az -14.9 in [-15,95]", up)
        ret = {"kind": "launch_transit", "assembly_id": "asm-retleg", "destination_node": "earth_esrange",
               "tof_hours": 0.9, "entry_fpa_deg": -1.5, "cargo": {"zero_g_biopharma": 1.547}}
        bad("return leg without tof_hours", {k: v for k, v in ret.items() if k != "tof_hours"},
            "launch_tof_hours_required_for_orbital_leg")
        bad("return leg with azimuth", dict(ret, launch_azimuth_deg=10.0), "launch_azimuth_only_for_surface_launch")
        bad("return leg bad entry_fpa", dict(ret, entry_fpa_deg=5.0), "launch_bad_entry_fpa_deg")
        bad("return leg bad target lat", {"kind": "launch_transit", "assembly_id": "asm-retleg", "target_body": "earth",
                                          "target_lat_deg": 95.0, "target_lon_deg": 21.0, "tof_hours": 0.9},
            "launch_bad_target_body_lat_lon")
        ok("launch_transit return leg to earth_esrange", ret)
        db.pulse(1001, [asm("asm-ret2", "magicals-ret2", "sso_polar")])
        ok("launch_transit return leg Land Anywhere (target_body + lat + lon)",
           {"kind": "launch_transit", "assembly_id": "asm-ret2", "target_body": "earth", "target_lat_deg": 67.9,
            "target_lon_deg": 21.07, "tof_hours": 0.9, "kits": []})

        # ---- transfer_cargo (gives goods away: recipient must be listed in config.ROUTE)
        tc = {"kind": "transfer_cargo", "node_id": "earth_esrange", "to_company_id": "co-friend",
              "cargo": {"zero_g_biopharma": 0.5}}
        bad("transfer_cargo recipient not in ROUTE list", tc, "transfer_cargo_recipient_not_allowed")
        config.ROUTE["transfer_to_companies"] = ("co-friend",)
        try:
            ok("transfer_cargo to a listed recipient", tc)
            bad("transfer_cargo empty cargo and no kits", dict(tc, node_id="earth_x", cargo={}),
                "transfer_cargo_must_be_nonempty_map")
            bad("transfer_cargo unknown field", dict(tc, node_id="earth_y", price=1.0), "unknown_fields:transfer_cargo")
        finally:
            config.ROUTE["transfer_to_companies"] = ()

        # ---- set_policy (route stage C2)
        ok("set_policy recipe", {"kind": "set_policy", "assembly_id": "asm-fab-pol", "recipe": "zero_g_biopharma",
                                 "duty_cycle": 1.0, "enabled": True, "priority": 1})
        bad("set_policy duty_cycle > 1.5", {"kind": "set_policy", "assembly_id": "asm-fab3", "duty_cycle": 2.0},
            "set_policy_bad_duty_cycle")

        # ---- scrap_assembly: only with an approved marker; marker never reaches the server or the row
        sc = {"kind": "scrap_assembly", "assembly_id": "asm-wreck"}
        bad("scrap without approval marker", sc, "scrap_needs_approval_marker")
        bad("scrap marker for another assembly", dict(sc, _approval={"req_id": "scrap:asm-other"}),
            "scrap_needs_approval_marker")
        bad("scrap marker without approved row", dict(sc, _approval={"req_id": "scrap:asm-wreck"}),
            "scrap_not_approved:no_approval_row")
        bad("approval marker on a non-scrap kind",
            {"kind": "deploy_kit", "kit_id": "k10", "_approval": {"req_id": "scrap:k10"}}, "unknown_fields:deploy_kit")
        stand.record_approval(db.c, "scrap:asm-wreck", tick=1000, by="owner", title="scrap asm-wreck")
        r = ok("scrap with approved marker", dict(sc, _approval={"req_id": "scrap:asm-wreck"}))
        row = db.c.execute("SELECT actions, note FROM action_batches WHERE id=%s", (r["batch_id"],)).fetchone()
        check("scrap marker stripped from stored row and POST; approval kept in note",
              row[0] == [sc] and cl.sent[-1][1] == [sc] and row[1] == "approval:scrap:asm-wreck", row)

        # ---- allow-list and validator coverage
        bad("kind not in meta.allowed_kinds", {"kind": "draw_credit", "amount": 1.0}, "kind_not_allowed:draw_credit")
        bad("allowed kind without a validator", {"kind": "repair_assembly", "assembly_id": "a"},
            "no_validator_for_kind:repair_assembly")

        # ---- quotes
        def qb(com, t, node="earth_esrange"):
            return budget.quote_spot_buy(CAT, com, t, node)
        for com, t, fill in (("lox", 416.0, 132), ("lch4", 91.0, 297), ("lh2", 16.5, 548)):
            check(f"quote {com} {t}t >= real Esrange fill ${fill}/t (t2675)", qb(com, t) >= t * fill, qb(com, t))
        hub = CAT["spot_prices_by_hub"]["earth_esrange"]["refined_rare"]
        mid = max(hub, CAT["spot_prices_earth"]["refined_rare"] * 0.92)
        want = math.ceil(round(0.86 * mid * 1.07 * math.exp(0.0052 * 0.86) * 100, 6)) / 100
        check("refined_rare quote = t x mid x 1.07 x exp(0.0052 t)", qb("refined_rare", 0.86) == want,
              (qb("refined_rare", 0.86), want))
        sil = qb("silicon", 1.0)
        check("silicon mult applied once (hub 1656 already x0.92)",
              abs(sil - max(CAT["spot_prices_by_hub"]["earth_esrange"]["silicon"],
                            CAT["spot_prices_earth"]["silicon"] * 0.92) * 1.07 * math.exp(0.0052)) < 0.02, sil)
        lox_t = 100.0
        check("propellant AMM k = 0.00026", abs(qb("lox", lox_t) / (lox_t * 1.07) / math.exp(0.00026 * lox_t)
                                                - max(CAT["spot_prices_by_hub"]["earth_esrange"]["lox"],
                                                      CAT["spot_prices_earth"]["lox"] * 0.83)) < 0.01)
        check("'earth' alias quotes at HOME", qb("silicon", 1.0, "earth") == sil)
        for k in ("register_blueprint", "upload_site_autonomy", "bind_site_autonomy", "upload_flight_software",
                  "bind_flight_software", "deploy_kit", "transfer_cargo", "launch_transit", "set_policy"):
            check(f"quote {k} = $0", budget.quote_action({"kind": k}, CAT) == 0.0)
        check("quote spot SELL = $0 spend", budget.quote_action(
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "zblan_fiber", "delta_tonnes": -2}, CAT) == 0.0)
        check("quote unknown kind = None", budget.quote_action({"kind": "draw_credit", "amount": 1}, CAT) is None)
        check("quote spot delta 0 = None", budget.quote_action(
            {"kind": "spot_trade", "node_id": "earth_esrange", "commodity": "lox", "delta_tonnes": 0}, CAT) is None)
        check("quote with no catalog = None (never 0)", budget.quote_spot_buy({}, "lox", 10.0) is None
              and budget.quote_build({}, build) is None)
        check("quote unknown commodity = None", qb("unobtainium", 1.0) is None)
        check("build insured x 1.08", budget.quote_action(dict(build, insured=True), CAT) == 109_296.0)
        check("build starter blueprint = 199,100 x 0.92",
              budget.quote_action({"kind": "build_assembly", "blueprint_id": "bp_starter_lifter_mk1",
                                   "node_id": "earth_esrange"}, CAT) == 183_172.0)
        ok("register custom blueprint", {"kind": "register_blueprint", "name": "magicals_relay_bp",
                                         "frame": "frame_orbital", "modules": ["comms_relay", "solar_array"]})
        price = {m["kind"]: m["import_cost"] for m in CAT["modules"]}
        want_b = round((price["frame_orbital"] + price["comms_relay"] + price["solar_array"]) * 0.92, 2)
        got_b = budget.quote_action({"kind": "build_assembly", "blueprint_id": "magicals_relay_bp",
                                     "node_id": "earth_esrange"}, CAT, conn=db.c)
        check("build quote of a blueprint registered in action_batches", got_b == want_b, (got_b, want_b))
        check("build quote of registered blueprint needs conn (else None)",
              budget.quote_action({"kind": "build_assembly", "blueprint_id": "magicals_relay_bp",
                                   "node_id": "earth_esrange"}, CAT) is None)
        # ---- Tenerife beam route: earth_surface_transfer, peering fee caps, build/launch at a ROUTE spaceport
        db.c.execute("UPDATE meta SET value = %s WHERE key = 'allowed_kinds'",
                     (Jsonb({"kinds": config.ALLOWED_KINDS["tenerife_beam"] + config.ALLOWED_KINDS["zero_g_route"]}),))
        db.c.commit()
        st = {"kind": "earth_surface_transfer", "from_spaceport": "earth_esrange", "to_spaceport": "earth_tenerife",
              "assembly_id": "asm_starter_lifter_1", "cargo": {}}
        sp = {s_["id"]: s_ for s_ in CAT["earth_spaceports"]}
        p1, p2 = math.radians(sp["earth_esrange"]["lat_deg"]), math.radians(sp["earth_tenerife"]["lat_deg"])
        dl = math.radians(sp["earth_tenerife"]["lon_deg"] - sp["earth_esrange"]["lon_deg"])
        km = 2 * 6371.0 * math.asin(math.sqrt(math.sin((p2 - p1) / 2) ** 2
                                              + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))
        q_st = budget.quote_action(st, CAT)
        check("great-circle Esrange->Tenerife ~5,051 km", abs(budget.great_circle_km(CAT, "earth_esrange",
                                                                                      "earth_tenerife") - km) < 1e-6
              and 5040 < km < 5060, km)
        check("transfer quote = 563.6 t (fueled) x km x 0.08 (~$227.7k)",
              q_st is not None and abs(q_st - 563.6 * km * 0.08) < 0.02 and 227_000 < q_st < 228_500, q_st)
        check("transfer quote adds cargo tonnes", abs(budget.quote_action(dict(st, cargo={"lox": 10.0}), CAT)
                                                      - 573.6 * km * 0.08) < 0.02)
        check("transfer quote unknown assembly = None (never 0)",
              budget.quote_action(dict(st, assembly_id="asm-other"), CAT) is None)
        check("transfer quote unknown spaceport = None", budget.quote_action(dict(st, to_spaceport="earth_x"), CAT) is None)
        check("transfer quote nothing moved = None",
              budget.quote_action({k: v for k, v in st.items() if k != "assembly_id"}, CAT) is None)
        bad("transfer est_spend below quote", st, "est_spend_below_quote", est=17_624)
        bad("transfer unknown field", dict(st, tonnes=563.6), "unknown_fields:earth_surface_transfer", est=1e9)
        bad("transfer missing to_spaceport", {k: v for k, v in st.items() if k != "to_spaceport"},
            "missing_fields:earth_surface_transfer", est=1e9)
        bad("transfer to a spaceport not in ROUTE", dict(st, to_spaceport="earth_kourou"),
            "surface_transfer_spaceport_not_in_route", est=1e9)
        bad("transfer unknown spaceport", dict(st, to_spaceport="earth_atlantis"),
            "surface_transfer_unknown_spaceport", est=1e9)
        bad("transfer same spaceport", dict(st, to_spaceport="earth_esrange"), "surface_transfer_same_spaceport", est=1e9)
        bad("transfer bad cargo commodity", dict(st, cargo={"unobtainium": 1.0}), "surface_transfer_cargo_bad_commodity",
            est=1e9)
        bad("transfer moves nothing", {k: v for k, v in st.items() if k != "assembly_id"}, "surface_transfer_moves_nothing",
            est=1e9)
        bad("transfer unknown assembly => no quote", dict(st, assembly_id="asm-ghost2"), "no_quote:earth_surface_transfer",
            est=1e9)
        ok("earth_surface_transfer fueled Starter Esrange->Tenerife", st, est=q_st)

        pp = {"kind": "set_peering_policy", "max_auto_relay_fee": 0.0, "max_auto_pad_fee": 3000.0}
        check("ROUTE allows pad 3000 / relay 0", config.ROUTE["peering_max_fees"] == {"max_auto_pad_fee": 3000.0,
                                                                                     "max_auto_relay_fee": 0.0})
        bad("peering pad over ROUTE cap 3000", dict(pp, max_auto_pad_fee=3500.0),
            "set_peering_policy_max_auto_pad_fee_over_cap")
        bad("peering relay non-zero while ROUTE relay cap is 0", dict(pp, max_auto_relay_fee=24.0),
            "set_peering_policy_fees_must_be_0")
        bad("peering negative fee", dict(pp, max_auto_pad_fee=-1.0), "set_peering_policy_bad_max_auto_pad_fee")
        bad("peering bool fee", dict(pp, max_auto_pad_fee=True), "set_peering_policy_bad_max_auto_pad_fee")
        saved = config.ROUTE["peering_max_fees"]
        try:
            config.ROUTE["peering_max_fees"] = {"max_auto_pad_fee": 9000.0, "max_auto_relay_fee": 500.0}
            bad("peering pad over hard max 5000 even if ROUTE says more", dict(pp, max_auto_pad_fee=5000.5),
                "set_peering_policy_max_auto_pad_fee_over_cap")
            bad("peering relay over hard max 100 even if ROUTE says more", dict(pp, max_auto_relay_fee=100.5),
                "set_peering_policy_max_auto_relay_fee_over_cap")
            config.ROUTE["peering_max_fees"] = None
            bad("peering non-zero refused without ROUTE caps", pp, "set_peering_policy_fees_must_be_0")
            ok("peering 0/0 accepted without ROUTE caps", dict(pp, max_auto_pad_fee=0.0))
            config.ROUTE["peering_max_fees"] = {"max_auto_pad_fee": 5000.0, "max_auto_relay_fee": 100.0}
            check("peering pad 5000 / relay 100 valid at the hard max (validator; the 0/0 batch holds the lock)",
                  sb.validate_action(db.c, dict(pp, max_auto_pad_fee=5000.0, max_auto_relay_fee=100.0), CAT) is None)
        finally:
            config.ROUTE["peering_max_fees"] = saved

        btf = {"kind": "build_assembly", "blueprint_id": "magicals_beam_tf1", "node_id": "earth_tenerife",
               "packed": True, "label": "magicals_beam_tf1"}
        q_btf = budget.quote_action(btf, CAT)
        check("beam kit quote at Tenerife = (34k+68k+9k) x 1.02 = 113,220", q_btf == 113_220.0, q_btf)
        ok("build_assembly packed at ROUTE build spaceport earth_tenerife", btf, est=q_btf)
        bad("build_assembly at a spaceport not in ROUTE", dict(btf, node_id="earth_kourou", label="k7"),
            "build_assembly_node_must_be_home", est=1e9)

        db.pulse(1002, [asm("asm-tf", "magicals-tf", "earth_tenerife"), asm("asm-elsewhere", "other", "earth_ladakh"),
                        asm("asm-lifter", "magicals-lifter", "earth_esrange")])
        lt = {"kind": "launch_transit", "assembly_id": "asm-tf", "destination_node": "leo_freeflyer",
              "launch_azimuth_deg": 86.5, "weather_override": False, "kits": ["magicals_beam_tf1"], "cargo": {}}
        bad("launch from Tenerife outside Tenerife corridor 20..195", dict(lt, launch_azimuth_deg=10.0),
            "launch_azimuth_outside_earth_tenerife_corridor")
        saved_ls = config.ROUTE["launch_spaceports"]
        try:
            config.ROUTE["launch_spaceports"] = ()
            bad("launch from Tenerife refused when ROUTE does not list it", lt, "launch_surface_origin_not_home")
        finally:
            config.ROUTE["launch_spaceports"] = saved_ls
        bad("launch to leo_freeflyer with the rocket still at Esrange (pinned to Tenerife)",
            dict(lt, assembly_id="asm-lifter"), "launch_origin_pinned")
        bad("launch to leo_freeflyer with an unknown origin (pinned => refused)",
            dict(lt, assembly_id="asm-nowhere"), "launch_origin_pinned")
        ok("launch_transit from ROUTE spaceport earth_tenerife az 86.5 -> leo_freeflyer", lt)
        check("Tenerife ROUTE does not open Ladakh", sb.validate_action(
            db.c, dict(lt, assembly_id="asm-elsewhere", destination_node="sso_polar", launch_azimuth_deg=60.0),
            CAT).startswith(
            "launch_surface_origin_not_home"))
        db.c.rollback()

        trade_checks(db, send, ok, bad)
        probe_checks(db, send, ok, bad)

        db.budget()
        check("budget.reserve refuses a None quote", budget.reserve(db.c, "q-none", None, "action", tick=1000) == "no_quote")
        print(f"ALL OK ({check.n} checks), schema {db.schema} dropped")
    finally:
        db.close()


def trade_checks(db, send, ok, bad) -> None:
    """Trade route: set_earth_pad_tariff, publish_service_listing, cancel_listing, accept_p2p_contract
    (research/trade/licensing.md). Contract/listing free reads are temp files patched into ROUTE."""
    import os
    import tempfile
    from daemon import playbook

    db.c.execute("UPDATE meta SET value = %s WHERE key = 'allowed_kinds'",
                 (Jsonb({"kinds": sorted(set(config.ALLOWED_KINDS["zero_g_route"] + config.ALLOWED_KINDS["trade"]))}),))
    db.c.commit()
    lic = config.ROUTE["licensing"]
    saved = {k: lic[k] for k in ("contracts_path", "listings_path")}
    tmp = Path(tempfile.mkdtemp(prefix="trade_"))
    lic["contracts_path"], lic["listings_path"] = str(tmp / "c.json"), str(tmp / "l.json")
    me = config.COMPANY_ID
    try:
        for k in ("publish_service_listing", "cancel_listing", "accept_p2p_contract", "set_earth_pad_tariff"):
            check(f"budget quote $0: {k}", budget.quote_action({"kind": k}, CAT) == 0.0)

        # ---- set_earth_pad_tariff (coordinator rules)
        tar = {"kind": "set_earth_pad_tariff", "spaceport_id": "earth_esrange", "public_access": True,
               "launch_fee_usd": 2900, "dish_peering_fee_usd": 22}
        ok("set_earth_pad_tariff Esrange 2900/22", tar)
        bad("tariff not at HOME", dict(tar, spaceport_id="earth_tenerife"), "tariff_spaceport_must_be_home")
        bad("tariff launch fee 999", dict(tar, launch_fee_usd=999), "tariff_launch_fee_usd_out_of_range")
        bad("tariff launch fee 10001", dict(tar, launch_fee_usd=10001), "tariff_launch_fee_usd_out_of_range")
        bad("tariff dish fee 4", dict(tar, dish_peering_fee_usd=4), "tariff_dish_peering_fee_usd_out_of_range")
        bad("tariff dish fee 101", dict(tar, dish_peering_fee_usd=101), "tariff_dish_peering_fee_usd_out_of_range")
        bad("tariff public without launch fee (free pad)", {k: v for k, v in tar.items() if k != "launch_fee_usd"},
            "tariff_launch_fee_usd_required_when_public")
        bad("tariff public_access not bool", dict(tar, public_access="yes"), "field_must_be_bool:public_access")
        bad("tariff unknown field", dict(tar, relay_price_per_cmd=1), "unknown_fields:set_earth_pad_tariff")
        check("tariff private, no fees: valid", sb.validate_action(
            db.c, {"kind": "set_earth_pad_tariff", "spaceport_id": "earth_esrange", "public_access": False}) is None)

        # ---- uploads of the licensed copies, then receipts (program ids come from receipts)
        def receipt(name, pid, summary_only=False):
            data = {"ok": True, "summary": f"compiled program '{name}' ({pid})"}
            if not summary_only:
                data["created_id"] = pid
            db.c.execute("""UPDATE action_batches SET state = 'RECEIPT_OK', receipts = %s
                            WHERE actions->0->>'name' = %s""", (Jsonb([{"kind": "action_receipt", "data": data}]), name))
            db.c.commit()

        ok("upload licensed esrange ascent", {"kind": "upload_flight_software", "name": "mgs_lic_es_ascent",
                                               "phase": "ascent", "source": FLT_SRC})
        ok("upload licensed FDIR", {"kind": "upload_site_autonomy", "name": "mgs_lic_fdir", "source": SITE_SRC})
        check("no receipt yet => no program ids", sb.license_program_ids(db.c, config) == {})
        receipt("mgs_lic_es_ascent", "gnc-900001")
        receipt("mgs_lic_fdir", "edge-900002", summary_only=True)
        ids = sb.license_program_ids(db.c, config)
        check("program ids from receipts (created_id and summary)",
              ids == {"gnc-900001": "mgs_lic_es_ascent", "edge-900002": "mgs_lic_fdir"}, ids)

        # ---- publish_service_listing
        lst = {"kind": "publish_service_listing", "service_kind": "software_license", "node_id": "earth",
               "unit_price": 4000, "capacity": 20,
               "description": "gnc-900001 mgs_lic_es_ascent: Starter Mk-I ascent, lab-validated. Propose software_license."}
        ok("listing software_license (name + id)", lst)
        ok("listing by resolved id only", dict(lst, description="edge-900002 site FDIR, lab-validated. Propose software_license."))
        bad("listing below floor", dict(lst, unit_price=3999, description=lst["description"] + " "),
            "listing_license_price_below_floor")
        bad("listing names no program of ours", dict(lst, description="gnc-123 someone else's ascent"),
            "listing_license_must_name_one_of_our_programs")
        bad("listing names two programs", dict(lst, description="mgs_lic_es_ascent + mgs_lic_tf_ascent bundle"),
            "listing_license_must_name_one_of_our_programs")
        bad("listing claims qualified", dict(lst, description="gnc-900001 server qualified ascent"),
            "listing_license_claim_not_allowed")
        bad("listing claims flight-proven", dict(lst, description="gnc-900001 flight-proven ascent"),
            "listing_license_claim_not_allowed")
        bad("listing description > 160", dict(lst, description="gnc-900001 " + "x" * 160),
            "listing_description_must_be_1_to_160")
        bad("listing unfilled placeholder", dict(lst, description="{{up_es.created_id}} mgs_lic_es_ascent"),
            "listing_description_unfilled_placeholder")
        bad("listing haulage kind", dict(lst, service_kind="haulage"), "listing_kind_not_allowed")
        bad("listing power_supply kind", dict(lst, service_kind="power_supply"), "listing_kind_not_allowed")
        bad("listing destination_node", dict(lst, destination_node="leo_return"), "listing_destination_node_not_used")
        bad("listing capacity 0", dict(lst, capacity=0), "listing_bad_capacity")
        bad("listing license at an orbital node", dict(lst, node_id="leo_return"), "listing_license_node_must_be_earth")
        ad = {"kind": "publish_service_listing", "service_kind": "launch_rideshare", "node_id": "earth_esrange",
              "unit_price": 2900, "capacity": 4, "description": "Polar Earth pad at earth_esrange"}
        ok("listing launch_rideshare at HOME", ad)
        bad("listing rideshare not at HOME", dict(ad, node_id="earth_tenerife"), "listing_rideshare_node_must_be_home")
        bad("listing rideshare price 500", dict(ad, unit_price=500, description="x"), "listing_rideshare_price_out")
        check("lock keys: two listings at one node do not collide",
              sb.lock_key_of(lst) != sb.lock_key_of(dict(lst, description="other")))

        # ---- the two trade playbooks: every action (placeholders filled) validates, $0
        for fn in ("trade_licensing_v1.json", "trade_tariffs_v1.json"):
            pb = playbook.normalize(json.loads((REPO / "ops" / "playbooks" / fn).read_text()))
            vars_ = {"up_es": {"created_id": "gnc-900001"}, "up_tf": {"created_id": "gnc-900003"},
                     "up_fdir": {"created_id": "edge-900002"}}
            for st in pb["steps"]:
                for a in st["actions"]:
                    filled, miss = playbook.fill(a, vars_)
                    why = sb.validate_action(db.c, filled, CAT)
                    check(f"{fn} {st['id']} {a['kind']} validates, $0",
                          not miss and why is None and budget.quote_action(filled, CAT) == 0.0, (why, miss))
            db.c.rollback()
            if fn == "trade_licensing_v1.json":
                check("licensing playbook: auto, cap 0, not exclusive, 0 launches",
                      pb.get("auto") is True and pb.get("max_total_usd") == 0 and not pb.get("exclusive")
                      and pb.get("max_launches") == 0, {k: pb.get(k) for k in ("auto", "max_total_usd", "exclusive")})

        # ---- cancel_listing: only ours per the listings free read
        (tmp / "l.json").write_text(json.dumps({"tick": 4100, "listings": [
            {"id": "lst-1", "company_id": me}, {"id": "lst-2", "company_id": "co-36923"}]}))
        ok("cancel our listing", {"kind": "cancel_listing", "listing_id": "lst-1"})
        bad("cancel a rival listing", {"kind": "cancel_listing", "listing_id": "lst-2"}, "cancel_listing_not_ours")
        bad("cancel unknown listing", {"kind": "cancel_listing", "listing_id": "lst-3"}, "cancel_listing_not_in_listings")
        bad("cancel bad id", {"kind": "cancel_listing", "listing_id": "p2p-1"}, "cancel_listing_bad_id")

        # ---- accept_p2p_contract
        def contract(cid, terms, payment=5000.0, status="proposed", proposer="co-36923", cp=None, deadline=4400,
                     cargo=0.0):
            return {"id": cid, "counterparty_id": cp or me, "proposer_id": proposer, "status": status,
                    "terms": terms, "payment": payment, "created_tick": 4090, "deadline_tick": deadline,
                    "escrowed_cargo_t": cargo, "escrowed_provenance_t": 0.0, "progress_ticks": 0}
        es = {"kind": "software_license", "program_id": "gnc-900001"}
        fd = {"kind": "software_license", "program_id": "edge-900002"}
        cs = [
            # the four $1 probes co-36926 sent us at tick 3985 (ops/live/p2p_contracts.json), made "proposed"
            contract("p2p-41223", {"kind": "commodity_delivery", "node_id": "leo_return", "commodity": "lox", "quantity": 1.0}, 1.0, proposer="co-36926"),
            contract("p2p-41224", {"kind": "haulage", "from_node": "leo_return", "to_node": "leo_freeflyer", "commodity": "lox", "quantity": 1.0}, 1.0, proposer="co-36926"),
            contract("p2p-41225", {"kind": "power_sla", "node_id": "leo_return", "min_kw": 1.0, "sustain_ticks": 10}, 1.0, proposer="co-36926"),
            contract("p2p-41226", {"kind": "survey_data_transfer", "node_id": "shackleton_crater"}, 1.0, proposer="co-36926"),
            contract("p2p-5", {"kind": "commodity_delivery", "node_id": "earth", "commodity": "lox", "quantity": 1.0}, 1e6),
            contract("p2p-6", {"kind": "blueprint_license", "blueprint_id": "bp-1"}, 1e6),
            contract("p2p-7", {"kind": "software_license", "program_id": "gnc-36995"}, 1e6),      # not ours
            contract("p2p-8", es, 3999.0),                                                          # below floor
            contract("p2p-9", es, status="active"),
            contract("p2p-10", es, cp="co-36923", proposer=me),                                     # outgoing
            contract("p2p-11", es, deadline=4102),                                                  # too soon
            contract("p2p-12", es, deadline=99999),                                                 # past match end
            contract("p2p-15", es, deadline=4701),                                                  # > now + 600
            contract("p2p-13", es, cargo=1.0),
            contract("p2p-14", dict(es, node_id="earth")),
            contract("p2p-20", es, 4000.0),                                                         # good
            contract("p2p-21", fd, 4000.0),                                                         # good (2nd)
        ]
        cfile = tmp / "c.json"
        cfile.write_text(json.dumps({"tick": 4100, "contracts": cs}))
        acc = lambda cid: {"kind": "accept_p2p_contract", "contract_id": cid}
        for cid, why in (("p2p-41223", "accept_terms_kind_refused:commodity_delivery"),
                         ("p2p-41224", "accept_terms_kind_refused:haulage"),
                         ("p2p-41225", "accept_terms_kind_refused:power_sla"),
                         ("p2p-41226", "accept_terms_kind_refused:survey_data_transfer"),
                         ("p2p-5", "accept_terms_kind_refused:commodity_delivery"),
                         ("p2p-6", "accept_terms_kind_refused:blueprint_license"),
                         ("p2p-7", "accept_program_not_ours"), ("p2p-8", "accept_payment_below_floor"),
                         ("p2p-9", "accept_status_not_open"), ("p2p-10", "accept_not_incoming_to_us"),
                         ("p2p-11", "accept_deadline_not_sane"), ("p2p-12", "accept_deadline_not_sane"),
                         ("p2p-15", "accept_deadline_not_sane"),
                         ("p2p-13", "accept_contract_carries_cargo"), ("p2p-14", "accept_terms_extra_fields"),
                         ("p2p-99", "accept_contract_not_in_free_read"), ("x-1", "accept_bad_contract_id")):
            bad(f"accept {cid} ({why.split(':')[0]})", acc(cid), why)
        old = cfile.stat().st_mtime - 10_000
        os.utime(cfile, (old, old))
        bad("accept against a stale contracts free read", acc("p2p-20"), "accept_contracts_stale")
        cfile.write_text(json.dumps({"tick": 4100, "contracts": cs}))
        bad("accept with unknown field", dict(acc("p2p-20"), payment=1), "unknown_fields:accept_p2p_contract")
        ok("accept p2p-20: software_license for our gnc-900001 at $4,000", acc("p2p-20"))
        bad("canary: second accept waits for p2p-20 to complete", acc("p2p-21"), "accept_canary_pending:p2p-20")
        cs2 = [dict(x, status="completed") if x["id"] == "p2p-20" else x for x in cs]
        cfile.write_text(json.dumps({"tick": 4100, "contracts": cs2}))
        ok("accept p2p-21 after p2p-20 completed", acc("p2p-21"))
        cs2b = [dict(x, status="active") if x["id"] == "p2p-21" else x for x in cs2] + [contract("p2p-24", es, 4000.0)]
        cfile.write_text(json.dumps({"tick": 4100, "contracts": cs2b}))
        bad("canary: p2p-21 still active blocks p2p-24", acc("p2p-24"), "accept_canary_pending:p2p-21")
        cs2c = [dict(x, status="expired") if x["id"] == "p2p-21" else x for x in cs2b]
        cfile.write_text(json.dumps({"tick": 4100, "contracts": cs2c}))
        check("canary: an expired earlier accept no longer blocks",
              sb.validate_action(db.c, acc("p2p-24")) is None, sb.validate_action(db.c, acc("p2p-24")))
        db.c.rollback()
        cs3 = [dict(x, status="completed") if x["id"] == "p2p-21" else x for x in cs2] + [
            contract("p2p-22", fd, 9000.0), contract("p2p-23", es, 1.0, status="defaulted")]
        cfile.write_text(json.dumps({"tick": 4100, "contracts": cs3}))
        bad("any defaulted contract of ours stops all accepts", acc("p2p-22"),
            "accept_stopped_we_have_a_defaulted_contract")
    finally:
        lic.update(saved)



def probe_checks(db, send, ok, bad) -> None:
    """Metals probe (ops/playbooks/probe_metals_v1.json): post_market_order / cancel_market_order validation,
    allow-list gating and budget.quote_action. Catalog hub mids are patched in (no dependence on live drift)."""
    cat = {"tick": 1, "spot_prices_by_hub": {"leo_return": {"metals": 2362.5, "structural_parts": 5670.0},
                                             "sso_polar": {"metals": 2345.0}}}
    buy = {"kind": "post_market_order", "node_id": "leo_return", "commodity": "metals", "side": "buy",
           "limit_price": 990.0, "quantity": 1.0, "ttl_ticks": 30}
    cxl = {"kind": "cancel_market_order", "order_id": "ord-43133"}
    v = lambda a: sb.validate_action(db.c, a, cat)          # noqa: E731
    check("probe buy 1 t metals @990 leo_return valid", v(buy) is None, v(buy))
    check("probe buy without ttl_ticks valid", v({k: x for k, x in buy.items() if k != "ttl_ticks"}) is None)
    check("probe structural_parts at sso_polar refused without hub mid",
          str(v(dict(buy, node_id="sso_polar", commodity="structural_parts"))).startswith("market_order_no_hub_mid"))
    check("probe limit == 1.0x hub mid ok", v(dict(buy, limit_price=2362.5)) is None)
    for name, a, why in (
            ("sell side", dict(buy, side="sell"), "market_order_side_must_be_buy"),
            ("commodity lox", dict(buy, commodity="lox"), "market_order_commodity_not_allowed"),
            ("node earth_esrange", dict(buy, node_id="earth_esrange"), "market_order_node_not_allowed"),
            ("quantity 5.01 t", dict(buy, quantity=5.01), "market_order_quantity_over_max"),
            ("quantity 0", dict(buy, quantity=0), "market_order_bad_quantity"),
            ("limit above hub mid", dict(buy, limit_price=2362.6), "market_order_limit_over_hub_mid"),
            ("limit bool", dict(buy, limit_price=True), "market_order_bad_limit_price"),
            ("ttl 0", dict(buy, ttl_ticks=0), "market_order_bad_ttl_ticks"),
            ("ttl 1001", dict(buy, ttl_ticks=1001), "market_order_bad_ttl_ticks"),
            ("unknown field", dict(buy, price=990.0), "unknown_fields:post_market_order"),
            ("missing quantity", {k: x for k, x in buy.items() if k != "quantity"}, "missing_fields:post_market_order"),
            ("cancel empty order_id", dict(cxl, order_id=""), "cancel_market_order_bad_order_id"),
            ("cancel unknown field", dict(cxl, node_id="leo_return"), "unknown_fields:cancel_market_order")):
        check(f"probe refuse {name}", str(v(a)).startswith(why), v(a))
    check("probe no catalog => refused", str(sb.validate_action(db.c, buy, {})).startswith("market_order_no_hub_mid"))
    check("cancel_market_order valid", v(cxl) is None, v(cxl))
    # budget: quantity x limit x 1.005; cancel is free; sells/bad numbers unquoted (never 0)
    check("quote post_market_order 1 t @990 = 994.95", budget.quote_action(buy) == 994.95, budget.quote_action(buy))
    check("quote 5 t @1,100 = 5,527.50", budget.quote_action(dict(buy, quantity=5, limit_price=1100)) == 5527.5)
    check("quote sell = None", budget.quote_action(dict(buy, side="sell")) is None)
    check("quote cancel_market_order = 0", budget.quote_action(cxl) == 0.0)
    check("post_market_order is costed", "post_market_order" in budget.COSTED_KINDS)
    check("probe kinds listed", config.ALLOWED_KINDS["probe"] == ["post_market_order", "cancel_market_order"])
    check("DEFAULT_ALLOWED not widened",
          not {"post_market_order", "cancel_market_order"} & sb.DEFAULT_ALLOWED)
    check("lock keys", sb.lock_key_of(buy) == "mkt:leo_return:metals:buy"
          and sb.lock_key_of(cxl) == "mkt_cancel:ord-43133")
    # sender: refused unless meta allowed_kinds lists the kinds
    import unittest.mock as um
    with um.patch.object(sb, "_catalog", lambda: cat):
        bad("post_market_order not in allowed_kinds", buy, "kind_not_allowed:post_market_order", est=995.0)
        bad("cancel_market_order not in allowed_kinds", cxl, "kind_not_allowed:cancel_market_order")
        db.c.execute("UPDATE meta SET value = %s WHERE key = 'allowed_kinds'",
                     (Jsonb({"kinds": sorted(set(config.ALLOWED_KINDS["zero_g_route"] + config.ALLOWED_KINDS["probe"]))}),))
        db.c.commit()
        bad("post_market_order est below quote", buy, "est_spend_below_quote", est=900.0)
        bad("post_market_order sell even when allowed", dict(buy, side="sell"), "market_order_side_must_be_buy",
            est=995.0)
        db.budget()
        ok("post_market_order 1 t metals @990", buy, est=995.0)
        ok("cancel_market_order", cxl)
    # receipt matcher (text unseen: loose)
    check("match post receipt", sb.match_receipt(buy, {"ok": True, "summary": "posted buy order ord-5 1t metals"}))
    check("match cancel receipt", sb.match_receipt(cxl, {"ok": True, "summary": "cancelled order ord-43133"}))
    check("unknown receipt text => None (never False)",
          sb.match_receipt(buy, {"ok": False, "summary": "custody required at node"}) is None
          and sb.match_receipt(cxl, {"ok": True, "summary": "cancelled listing lst-1"}) is None)
    # playbook file
    pb = json.loads((REPO / "ops" / "playbooks" / "probe_metals_v1.json").read_text())
    act = pb["steps"][0]["actions"][0]
    check("probe playbook: optional, auto, not exclusive, cap 6000, summary <= 300",
          pb["optional"] is True and pb["auto"] is True and not pb.get("exclusive") and pb["max_total_usd"] == 6000
          and 0 < len(pb["fable_summary"]) <= 300, len(pb["fable_summary"]))
    check("probe playbook: only post_market_order steps, buy valid vs catalog",
          [a["kind"] for s in pb["steps"] for a in s["actions"]] == ["post_market_order"] and v(act) is None, v(act))
    check("probe playbook: quote_usd >= budget quote", pb["steps"][0]["quote_usd"] >= budget.quote_action(act))


if __name__ == "__main__":
    main()
