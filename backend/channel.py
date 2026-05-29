"""TeamChannel — in-process feed of agent messages (agent->user and agent->agent).

Ports the concept of buddies/staging src/shared/team-channel.ts to a simple
in-memory feed. The frontend polls it via GET :3001/autonomous-messages; the
Reachy voice adapter (3F) and the war-room both read from here. Demo-scoped:
no persistence, bounded to the last N messages.
"""

import time
import uuid

try:  # P1.3 write-ahead persistence; degrade silently if not yet wired
    import pending_log
except Exception:  # pragma: no cover
    pending_log = None  # type: ignore

_FEED: list[dict] = []
_MAX = 200


def publish(frm: str, to: str, content: str, response: str | None = None) -> dict:
    """Add a message to the team feed. `to` == 'User' renders as an agent->user
    bubble; otherwise it's an agent->agent exchange (optional `response`)."""
    msg = {
        "id": f"auto-{uuid.uuid4().hex[:10]}",
        "from": frm,
        "to": to,
        "content": content,
        "timestamp": int(time.time() * 1000),
    }
    if response is not None:
        msg["response"] = response
    _FEED.append(msg)
    del _FEED[:-_MAX]
    # P1.3 write-ahead: mirror to the encrypted pending log for the active
    # session (no-op if none). Sync write of a small line; negligible cost.
    if pending_log is not None:
        try:
            pending_log.append_current("channel", msg)
        except Exception:
            pass
    return msg


def recent(n: int = 100) -> list[dict]:
    return _FEED[-n:]


def clear() -> None:
    _FEED.clear()
