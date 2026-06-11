"""0G receipt trail (Codex-C) — shared so api.py, triggers.py, and autonomous
loops all record into one ledger. Surfaced via GET /api/receipts and the
frontend's '0G LEDGER' panel: proof that every model call is a real 0G inference.
"""

import time

RECEIPTS: list[dict] = []
_MAX = 200

# #106 — last call per agent, kept SEPARATE from the capped ring so an
# agent's most recent health survives even when 200+ other calls have
# scrolled it out of RECEIPTS. Feeds the sidebar's real status badge.
_LAST_BY_AGENT: dict[str, dict] = {}


def record(agent: str, model: str, status: str, latency_ms: int, kind: str,
           reason: str = "") -> None:
    entry = {
        "agent": agent, "provider": "0g", "model": model, "status": status,
        "latencyMs": latency_ms, "kind": kind, "timestamp": int(time.time() * 1000),
    }
    # #106 — short failure reason for the sidebar tooltip. Only stored when
    # provided; truncated so an exception repr can't bloat the ledger.
    if reason:
        entry["reason"] = reason[:120]
    RECEIPTS.append(entry)
    del RECEIPTS[:-_MAX]
    _LAST_BY_AGENT[agent] = entry


def recent(n: int = 50) -> list[dict]:
    return RECEIPTS[-n:]


def last_by_agent() -> dict[str, dict]:
    """#106 — copy of each agent's most recent receipt (any kind)."""
    return {name: dict(entry) for name, entry in _LAST_BY_AGENT.items()}
