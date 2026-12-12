#!/usr/bin/env python3
"""Minimal Space Race v18.4 handshake & 16-tick ephemeral stream cursor demo.

`--handshake` prints a human-readable connectivity check. `--stream` writes ONLY JSONL stream
packets to stdout (pipe it into your own database); every banner, ticket, reconnect, and epoch
warning goes strictly to stderr. Start streaming right after enrollment: packets older than 16
ticks are evicted.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Dict, Optional

from spacerace_client import SpaceRaceClient

BACKOFF_INITIAL_S = 0.5
BACKOFF_MAX_S = 5.0


def main() -> None:
    parser = argparse.ArgumentParser(description="Space Race v18.4 stream connectivity demo")
    parser.add_argument("--handshake", action="store_true", help="Verify $0 handshake, WS ticket, and stream cursor")
    parser.add_argument("--stream", action="store_true", help="Continuously stream JSONL packets (stdout) from cursor")
    parser.add_argument("--poll-seconds", type=float, default=2.0, help="Cursor poll interval in continuous mode")
    parser.add_argument(
        "--from",
        dest="start_from",
        choices=("retained", "latest"),
        default="retained",
        help="Initial cursor: oldest retained packet (min_available_seq - 1) or only new packets (latest_seq)",
    )
    parser.add_argument("--after-seq", type=int, default=None, help="Resume from an explicit cursor (overrides --from)")
    args = parser.parse_args()

    # In --stream mode stdout is reserved strictly for JSONL packets; all logs/warnings go to stderr.
    log_stream = sys.stderr if args.stream else sys.stdout

    def log(msg: str) -> None:
        print(msg, file=log_stream, flush=True)

    client = SpaceRaceClient()
    backoff_s = BACKOFF_INITIAL_S

    while True:
        try:
            who = client.whoami()
            backoff_s = BACKOFF_INITIAL_S
            break
        except Exception as exc:
            if not args.stream:
                raise
            print(
                f"[reconnect] whoami failed ({exc}); retrying in {backoff_s:.1f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(backoff_s)
            backoff_s = min(BACKOFF_MAX_S, backoff_s * 2.0)

    port = who.get("home_spaceport") or {}
    wx = port.get("weather") or {}
    log(
        f"[whoami] {who.get('name')} ({who.get('company_id')}) | tick={who.get('tick')} "
        f"| cash=${who.get('cash_usd', 0.0):,.0f} | stream_latest_seq={who.get('stream_latest_seq', 0)}"
    )
    log(
        f"[spaceport] {port.get('name', who.get('home_spaceport_id'))} "
        f"(lat={port.get('lat_deg', 0.0):.2f} deg, lon={port.get('lon_deg', 0.0):.2f} deg, "
        f"elev={port.get('elevation_m', 0.0):.0f} m, weather={wx.get('clearance', 'unknown')})"
    )

    # Probe the retention window to pick a safe starting cursor, and immediately drain without
    # burning a round-trip on mint_ws_ticket() beforehand (fixes `--from retained` startup race!).
    while True:
        try:
            probe = client.poll_stream(after_seq=0, limit=1)
            backoff_s = BACKOFF_INITIAL_S
            break
        except Exception as exc:
            if not args.stream:
                raise
            print(
                f"[reconnect] initial stream probe failed ({exc}); retrying in {backoff_s:.1f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(backoff_s)
            backoff_s = min(BACKOFF_MAX_S, backoff_s * 2.0)

    min_seq = int(probe.get("min_available_seq") or 0)
    latest_seq = int(probe.get("latest_seq") or 0)
    known_epoch: Optional[Any] = probe.get("stream_epoch")
    if args.after_seq is not None:
        cursor = max(0, int(args.after_seq))
    elif args.start_from == "latest":
        cursor = latest_seq
    else:
        cursor = max(0, min_seq - 1)
    log(
        f"[cursor] min_available_seq={min_seq} latest_seq={latest_seq} "
        f"retention={probe.get('retention_window_ticks')} ticks -> starting after_seq={cursor}"
    )

    ws_base = client.base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)

    while True:
        try:
            batch: Dict[str, Any] = client.poll_stream(after_seq=cursor, limit=200)
            backoff_s = BACKOFF_INITIAL_S
        except Exception as exc:
            if not args.stream:
                raise
            print(
                f"[reconnect] poll_stream(after_seq={cursor}) failed ({exc}); retrying in {backoff_s:.1f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(backoff_s)
            backoff_s = min(BACKOFF_MAX_S, backoff_s * 2.0)
            continue

        batch_epoch = batch.get("stream_epoch")
        batch_latest_seq = int(batch.get("latest_seq") or 0)
        epoch_changed = (
            batch_epoch is not None
            and known_epoch is not None
            and batch_epoch != known_epoch
        )
        if epoch_changed or batch_latest_seq < cursor:
            print(
                f"[epoch-reset] server stream reset detected (cursor={cursor} -> 0, "
                f"latest_seq={batch_latest_seq}, epoch={known_epoch}->{batch_epoch}); resetting cursor=0",
                file=sys.stderr,
                flush=True,
            )
            known_epoch = batch_epoch
            cursor = 0
            continue
        if batch_epoch is not None:
            known_epoch = batch_epoch

        evicted_seq: Optional[int] = batch.get("buffer_evicted_before_seq")
        if evicted_seq is not None and cursor + 1 < int(evicted_seq):
            log(
                f"[gap] 16-tick buffer evicted seq {cursor + 1}..{int(evicted_seq) - 1} "
                f"(before tick {batch.get('buffer_evicted_before_tick')}); those packets are lost - persist to your own DB!"
            )
            cursor = int(evicted_seq) - 1
        packets = batch.get("packets") or []
        for pkt in packets:
            seq = int(pkt["seq"])
            if seq > cursor + 1:
                log(f"[gap] missing seq {cursor + 1}..{seq - 1}")
            cursor = max(cursor, seq)
            if args.handshake:
                log(f"  seq={pkt['seq']} tick={pkt['tick']} kind={pkt['kind']}")
            else:
                sys.stdout.write(json.dumps(pkt, separators=(",", ":")) + "\n")
                sys.stdout.flush()
        if args.handshake:
            tkt = client.mint_ws_ticket()
            log(
                f"[ws-stream] {ws_base}/ws/company/stream?ticket={tkt.get('ticket')}&after_seq={cursor} "
                "(60s single-use ticket)"
            )
            log(
                f"[handshake-ok] retention={batch.get('retention_window_ticks')} ticks "
                f"| cursor={cursor} ({len(packets)} packets)"
            )
            return
        if not batch.get("has_more"):
            time.sleep(max(0.25, args.poll_seconds))


if __name__ == "__main__":
    main()
