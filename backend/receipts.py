"""0G receipt trail (Codex-C) — shared so api.py, triggers.py, and autonomous
loops all record into one ledger. Surfaced via GET /api/receipts and the
frontend's '0G LEDGER' panel: proof that every model call is a real 0G inference.

#109 — `health_ping` lets background loops (Radar OSV scans, Bounty Hunter
Devpost sweeps) light the #106 sidebar activity badge WITHOUT pretending a
non-inference HTTP fetch is a 0G model call: it updates `_LAST_BY_AGENT` only,
never appends to `RECEIPTS`, and carries an `activity` label instead of a
`model`. The 0G LEDGER stays exactly what it claims to be — real inferences.
"""

import threading
import time

RECEIPTS: list[dict] = []
_MAX = 200

# #106 — last call per agent, kept SEPARATE from the capped ring so an
# agent's most recent health survives even when 200+ other calls have
# scrolled it out of RECEIPTS. Feeds the sidebar's real status badge.
_LAST_BY_AGENT: dict[str, dict] = {}

# #109 r1-#1 — one RLock guards the append->trim->_LAST_BY_AGENT invariant and
# every read/write of either structure. Background writers run inside
# asyncio.to_thread (Radar scan, Bounty sweep) so record() / health_ping() /
# recent() / last_by_agent() can race; serialize them. RLock (not Lock) so a
# future nested call can't self-deadlock. This lock is a LEAF — never held
# while acquiring any other lock — so it can't participate in a cycle.
_LOCK = threading.RLock()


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
    with _LOCK:
        RECEIPTS.append(entry)
        del RECEIPTS[:-_MAX]
        _LAST_BY_AGENT[agent] = entry


def health_ping(agent: str, kind: str, activity: str, detail: str = "") -> None:
    """#109 — record a successful background activity (NOT a 0G inference).

    Lights the #106 activity badge green via `_LAST_BY_AGENT` and NEVER touches
    `RECEIPTS` (the 0G LEDGER is inference-only). The entry carries `activity`
    and NO `model`, so the frontend renders "background activity", not a model
    call.

    Honesty rule (r2-NEW-MAJOR): a `health_ping` is a NO-OP when the agent's
    current slot is an inference `error`. Background work must never clear a red
    badge — only a real `record(..., "ok", ...)` can. Background failures never
    write "error" (the bounty loop drops the ping on a failed fetch), so an
    "error" slot ALWAYS means a real inference failure. This is the existing
    #106 "ERROR never decays, only a success clears it" doctrine, made precise:
    the clearing success must be a real inference success.
    """
    with _LOCK:
        current = _LAST_BY_AGENT.get(agent)
        if current is not None and current.get("status") == "error":
            return
        entry = {
            "agent": agent, "provider": "0g", "status": "ok",
            "kind": kind, "activity": activity,
            "timestamp": int(time.time() * 1000),
        }
        if detail:
            entry["detail"] = detail[:160]
        _LAST_BY_AGENT[agent] = entry


def recent(n: int = 50) -> list[dict]:
    with _LOCK:
        return RECEIPTS[-n:]


def last_by_agent() -> dict[str, dict]:
    """#106 — copy of each agent's most recent receipt (any kind)."""
    with _LOCK:
        return {name: dict(entry) for name, entry in _LAST_BY_AGENT.items()}
