"""Write flight-stand request bodies (FLIGHT_VM_SPEC 4.1) for an ascent program. Writes files only;
never sends anything (main sends stand requests after the captain approves each one).

Usage: python tools/make_stand_requests.py [--file flight_sw/ascent_v1.py] [--payload 0]
           [--seeds 1212,2026] [--az 132.5] [--out-dir flight_sw]
Writes <out-dir>/stand_request_nominal.json and stand_request_seed1.json / seed2.json.
Refuses (exit 1) unless tools/lint_vm.py and tools/frames.py pass on the file, the azimuth is inside
the earth_ladakh corridor 50-165, and each body's script equals the file text byte for byte.
Body fields are exactly: blueprint_id, phase, script, spaceport_id, launch_azimuth_deg (always explicit),
payload_mass_t, and dispersion_seed for the seed runs. Wind shear is left to the spaceport's live value.
"""
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def arg(argv, name, default):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv):
    path = arg(argv, "--file", os.path.join("flight_sw", "ascent_v1.py"))
    payload = float(arg(argv, "--payload", "0"))
    seeds = [int(x) for x in arg(argv, "--seeds", "1212,2026").split(",")]
    az = float(arg(argv, "--az", "132.5"))
    out_dir = arg(argv, "--out-dir", "flight_sw")
    if len(seeds) != 2 or seeds[0] == seeds[1]:
        print(json.dumps({"ok": False, "error": "need 2 distinct seeds"}))
        return 1
    if not (50.0 <= az <= 165.0):
        print(json.dumps({"ok": False, "error": "azimuth outside earth_ladakh corridor 50-165"}))
        return 1
    for tool in ("lint_vm.py", "frames.py"):
        p = subprocess.run([sys.executable, os.path.join(HERE, tool), path], capture_output=True, text=True)
        if p.returncode != 0:
            print(json.dumps({"ok": False, "error": "%s failed" % tool, "detail": p.stdout[-800:]}))
            return 1
    with open(path, "rb") as f:
        raw = f.read()
    script = raw.decode("utf-8")
    base = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "script": script,
            "spaceport_id": "earth_ladakh", "launch_azimuth_deg": az, "payload_mass_t": payload}
    bodies = {"stand_request_nominal.json": dict(base)}
    for i, s in enumerate(seeds, 1):
        bodies["stand_request_seed%d.json" % i] = dict(base, dispersion_seed=s)
    written = []
    for name, body in bodies.items():
        dst = os.path.join(out_dir, name)
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(body, f, indent=1)
            f.write("\n")
        with open(dst, encoding="utf-8") as f:
            back = json.load(f)
        assert back["script"].encode("utf-8") == raw, name
        written.append(dst)
    print(json.dumps({"ok": True, "file": path, "sha256": hashlib.sha256(raw).hexdigest(), "payload_mass_t": payload,
                      "launch_azimuth_deg": az, "seeds": seeds, "written": written}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
