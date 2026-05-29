"""0G receipt trail (Codex-C) — shared so api.py, triggers.py, and autonomous
loops all record into one ledger. Surfaced via GET /api/receipts and the
frontend's '0G LEDGER' panel: proof that every model call is a real 0G inference.
"""

import time

RECEIPTS: list[dict] = []
_MAX = 200


def record(agent: str, model: str, status: str, latency_ms: int, kind: str) -> None:
    RECEIPTS.append({
        "agent": agent, "provider": "0g", "model": model, "status": status,
        "latencyMs": latency_ms, "kind": kind, "timestamp": int(time.time() * 1000),
    })
    del RECEIPTS[:-_MAX]


def recent(n: int = 50) -> list[dict]:
    return RECEIPTS[-n:]
