"""Shared helpers for ground/: env loading (never prints secrets), DB connect, client factory."""
from __future__ import annotations

import os
from pathlib import Path

_TEAM_ONLY = {"SPACERACE_API_TOKEN", "SPACERACE_API_URL", "PG_DSN"}
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # team MagicalS; never SZX match.env
GROUND = Path(__file__).resolve().parent
DATA = GROUND / "data"
_KEYS = ("SPACERACE_API_URL", "SPACERACE_API_TOKEN", "PG_DSN")


def _file_env() -> dict:
    out = {}
    try:
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[7:].strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            out[k] = v
    except OSError:
        pass
    return out


def get_env(name: str, default: str | None = None) -> str | None:
    """Process env first, else KEY=value line of the team .env."""
    v = _file_env().get(name)          # team .env first (MagicalS isolation), then process env
    if v:
        return v
    if name in _TEAM_ONLY:                 # fail closed: never take these from the shell
        return default
    return os.environ.get(name) or default


def pg_dsn() -> str:
    dsn = get_env("PG_DSN")
    if not dsn:
        raise RuntimeError("PG_DSN not set (env or team .env)")
    return dsn


def connect(autocommit: bool = False):
    import psycopg

    return psycopg.connect(pg_dsn(), autocommit=autocommit, connect_timeout=5)


def make_client(source: str = "daemon"):
    try:
        from .spacerace_client import SpaceRaceClient
    except ImportError:
        from spacerace_client import SpaceRaceClient
    if not get_env("SPACERACE_API_TOKEN") or not get_env("SPACERACE_API_URL"):
        raise RuntimeError("team .env lacks SPACERACE_API_URL/TOKEN (no shell fallback)")
    return SpaceRaceClient(
        base_url=get_env("SPACERACE_API_URL"),
        token=get_env("SPACERACE_API_TOKEN"),
        timeout=10.0,
        source=source,
    )
