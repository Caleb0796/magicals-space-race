"""Credentials (team MagicalS): process env first, else KEY=value lines of <team folder>/.env. Never prints values.
Never falls back to SZX's ~/.hackathon-credentials/match.env."""
from __future__ import annotations

import os
from pathlib import Path

_TEAM_ONLY = {"SPACERACE_API_TOKEN", "SPACERACE_API_URL", "PG_DSN"}
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def _file_env() -> dict:
    out: dict = {}
    try:
        text = ENV_FILE.read_text()
    except OSError:
        return out
    for line in text.splitlines():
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
    return out


def get(name: str, default: str | None = None) -> str | None:
    """Team .env FIRST (MagicalS isolation: an exported SZX token/PG_DSN in the shell must never win), then env."""
    v = _file_env().get(name)
    if v:
        return v
    if name in _TEAM_ONLY:                 # fail closed: never take these from the shell
        return default
    return os.environ.get(name) or default


def connect(autocommit: bool = True, read_only: bool = False):
    """Autocommit connection to PG_DSN. read_only=True makes the session refuse writes."""
    import psycopg

    dsn = get("PG_DSN")
    if not dsn:
        raise RuntimeError("PG_DSN not set (env or team .env)")
    conn = psycopg.connect(dsn, autocommit=autocommit, connect_timeout=5)
    if read_only:
        conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    return conn
