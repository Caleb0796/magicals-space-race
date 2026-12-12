"""swarm/common.py: shared helpers for the thinking layer. Read-only on the game; writes only decisions/human_requests."""
from __future__ import annotations
import json, os, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from daemon import env  # noqa: E402

LOGS = ROOT / "logs"
LIVE = ROOT / "ops" / "live"
STATE = Path(__file__).resolve().parent / "state.json"
# Competition swarm runs on Claude Fable 5.2 (owner 2026-12-12). Thinking is always on: no `thinking`,
# no temperature; depth via output_config.effort; thinking tokens count toward max_tokens.
MODEL_STRATEGY = "claude-fable-5-2"
MODEL_NARRATE = "claude-fable-5-2"
EFFORT = {MODEL_STRATEGY: "high"}


def jload(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def jsonl(path, offset=0):
    """Return (records, new_offset) for lines after byte offset."""
    recs = []
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
            for line in data.splitlines():
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
            return recs, offset + len(data)
    except OSError:
        return recs, offset


def state_load():
    return jload(STATE, {}) or {}


def state_save(s):
    STATE.write_text(json.dumps(s))


def llm(model: str, system: str, user: str, max_tokens: int = 400, effort: str | None = None):
    """Return text, or None when no key / refusal / any failure (caller degrades to rules).
    Fable 5.2: thinking always on (counts toward max_tokens, so floor it), server-side refusal fallbacks on."""
    key = env.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    try:
        import anthropic
        c = anthropic.Anthropic(api_key=key, timeout=180, max_retries=1)
        r = c.beta.messages.create(
            model=model, max_tokens=max(max_tokens, 8000), system=system,
            output_config={"effort": effort or EFFORT.get(model, "low")},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content": user}])
        if r.stop_reason == "refusal":
            print("[swarm] llm refused; using rules", file=sys.stderr)
            return None
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip() or None
    except Exception as e:  # never crash on LLM trouble, never print secrets
        print(f"[swarm] llm unavailable: {type(e).__name__}", file=sys.stderr)
        return None
