"""TeamChannel — in-process feed of agent messages (agent->user and agent->agent).

Ports the concept of buddies/staging src/shared/team-channel.ts to a simple
in-memory feed. The frontend polls it via GET :3001/autonomous-messages; the
Reachy voice adapter (3F) and the war-room both read from here. Demo-scoped:
no persistence, bounded to the last N messages.
"""

import time
import threading
import uuid

try:  # P1.3 write-ahead persistence; degrade silently if not yet wired
    import pending_log
except Exception:  # pragma: no cover
    pending_log = None  # type: ignore

_FEED: list[dict] = []
_MAX = 200
_SEQ = 0
_OLDEST_RETAINED_SEQ = 0
_LOCK = threading.Lock()


def publish(frm: str, to: str, content: str, response: str | None = None,
            *, id: str | None = None) -> dict:
    """Add a message to the team feed. `to` == 'User' renders as an agent->user
    bubble; otherwise it's an agent->agent exchange (optional `response`).

    When the caller already has a stable id for this message (e.g. the chat
    handler's `resp-<uuid>` rid that gets returned to the client as
    `agentResponse.responseId`), pass it via `id` so the channel feed and the
    HTTP response share one identifier. Without this, the frontend's mutation
    handler dedupes by `resp-<uuid>` while the autonomous-messages poller
    dedupes by `auto-<uuid>`-derived ids — the same Buddy reply ends up
    rendered twice in the chat.
    """
    global _SEQ, _OLDEST_RETAINED_SEQ
    with _LOCK:
        _SEQ += 1
        msg = {
            "id": id or f"auto-{uuid.uuid4().hex[:10]}",
            "seq": _SEQ,
            "from": frm,
            "to": to,
            "content": content,
            "timestamp": int(time.time() * 1000),
        }
        if response is not None:
            msg["response"] = response
        _FEED.append(msg)
        del _FEED[:-_MAX]
        _OLDEST_RETAINED_SEQ = int(_FEED[0]["seq"]) if _FEED else _SEQ + 1
    # P1.3 write-ahead: mirror to the encrypted pending log for the active
    # session (no-op if none). Sync write of a small line; negligible cost.
    if pending_log is not None:
        try:
            pending_log.append_current("channel", msg)
        except Exception:
            pass
    return msg


def recent(n: int = 100) -> list[dict]:
    with _LOCK:
        return [dict(item) for item in _FEED[-n:]]


def feed_window(since_seq: int) -> tuple[list[dict], int, int, bool]:
    """Return User messages while advancing over every observed feed message."""
    with _LOCK:
        snapshot = [dict(item) for item in _FEED]
        oldest = _OLDEST_RETAINED_SEQ
        highest = int(snapshot[-1]["seq"]) if snapshot else since_seq
    messages = [
        item for item in snapshot
        if item.get("to") == "User" and int(item.get("seq") or 0) > since_seq
    ]
    gap = bool(snapshot) and since_seq > 0 and since_seq < oldest
    return messages, max(since_seq, highest), oldest, gap


def clear() -> None:
    global _OLDEST_RETAINED_SEQ
    with _LOCK:
        _FEED.clear()
        _OLDEST_RETAINED_SEQ = _SEQ + 1
