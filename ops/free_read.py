#!/usr/bin/env python3
"""MagicalS free, read-only game reads ($0). Whitelist only; cached 30 s per endpoint; token never printed.

  ./run.sh python3 ops/free_read.py leaderboard          # refresh (if older than 30 s) and print path
  ./run.sh python3 ops/free_read.py orderbook llo_depot  # per-node orderbook
Names: whoami catalog leaderboard rfps p2p_listings p2p_contracts macro event health public_comms schema orderbook
Output: ops/live/<name>[_<node>].json. NO telemetry, NO actions, NO stands, NO POSTs of any kind.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "live")
sys.path.insert(0, os.path.join(HERE, "..", "sdk"))
from spacerace_client import SpaceRaceClient  # noqa: E402

TTL_S = 30


def main(argv):
    if not argv:
        sys.exit(__doc__)
    name, arg = argv[0], (argv[1] if len(argv) > 1 else None)
    c = SpaceRaceClient()
    calls = {"whoami": c.whoami, "catalog": c.get_catalog, "leaderboard": c.get_leaderboard, "rfps": c.get_rfps,
             "p2p_listings": c.get_p2p_listings, "p2p_contracts": c.get_p2p_contracts, "macro": c.get_macro_market,
             "event": c.get_event_info, "health": c.health, "public_comms": lambda: c.get_public_comms(0),
             "schema": c.get_schema, "orderbook": lambda: c.get_orderbook(node_id=arg)}
    if name not in calls:
        sys.exit(f"refused: {name!r} is not a free read-only endpoint")
    if name == "orderbook" and not arg:
        sys.exit("orderbook needs a node_id")
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{name}{'_' + arg if arg else ''}.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < TTL_S:
        print(path, "(cached)")
        return 0
    s = json.dumps(calls[name]())
    if c.token:
        s = s.replace(c.token, "sr-REDACTED")
    with open(path, "w") as f:
        f.write(s)
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
