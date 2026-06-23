"""TeamChannel — in-process feed of agent messages (agent->user and agent->agent).

Ports the concept of buddies/staging src/shared/team-channel.ts to a simple
in-memory feed. The frontend polls it via GET :3001/autonomous-messages; the
Reachy voice adapter (3F) and the war-room both read from here. Demo-scoped:
no persistence, bounded to the last N messages.

PER-ENTITY (multi-tenant) — every visitor gets an ISOLATED feed keyed by
`entity_id`. The public API takes `entity_id` as its first argument; each
entity owns its own feed list, its own monotonic `_SEQ`, and its own
`oldest_retained` cursor. There is NO global feed anymore.

Memory is bounded two ways, neither of which is a user cap:
  - lazy idle-eviction: an entity with NO activity for `IDLE_TTL` seconds is
    dropped (its feed is demo-scoped and reconstructible from persistence);
  - a HIGH `MAX_ENTITIES` backstop (RAM safety) evicts only the
    least-recently-active entities once the store grows past it.
An entity that is being actively published to / read from is never evicted by
the backstop (it is the most-recently-used) and idle-eviction only fires after
`IDLE_TTL` of silence.
"""

import time
import threading
import uuid
from collections import OrderedDict

try:  # P1.3 write-ahead persistence; degrade silently if not yet wired
    import pending_log
except Exception:  # pragma: no cover
    pending_log = None  # type: ignore

# Per-entity feed bound (UNCHANGED invariant): keep only the last _MAX msgs.
_MAX = 200

# RAM-safety / idle-eviction knobs. These are NOT a user cap — an ACTIVE
# entity is never rejected or evicted. They only reclaim memory from entities
# that have gone silent (idle) or, as a last resort, cap total RAM footprint.
IDLE_TTL = 1800.0          # seconds of no activity before an entity is dropped
MAX_ENTITIES = 10000       # high backstop on distinct live feeds (RAM safety)

# _FEEDS maps entity_id -> per-entity store dict:
#   {
#     "feed": list[dict],        # bounded to _MAX messages
#     "seq": int,                # monotonic per-entity sequence counter
#     "oldest_retained": int,    # oldest seq still in `feed` (or seq+1 if empty)
#     "last_active": float,      # monotonic-ish wall clock of last touch
#   }
# OrderedDict gives us cheap LRU: move_to_end on every touch, popitem(last=False)
# evicts the least-recently-active.
_FEEDS: "OrderedDict[str, dict]" = OrderedDict()
_LOCK = threading.Lock()


def _now() -> float:
    return time.time()


def _new_store() -> dict:
    return {
        "feed": [],
        "seq": 0,
        "oldest_retained": 0,
        "last_active": _now(),
    }


def _evict_idle_locked(now: float) -> None:
    """Drop entities with no activity for >= IDLE_TTL. Caller holds _LOCK.

    Because _FEEDS is LRU-ordered (least-recently-active first), idle entries
    cluster at the front; we stop at the first still-fresh entry.
    """
    cutoff = now - IDLE_TTL
    stale: list[str] = []
    for ent, store in _FEEDS.items():
        if store["last_active"] < cutoff:
            stale.append(ent)
        else:
            # Everything after this point is more recently active (LRU order).
            break
    for ent in stale:
        _FEEDS.pop(ent, None)


def _enforce_backstop_locked() -> None:
    """RAM backstop: while above MAX_ENTITIES, evict the least-recently-active.

    Caller holds _LOCK. The just-touched entity has been move_to_end'd, so it
    is at the tail and can never be the one popped here — an active entity is
    never evicted by the backstop.
    """
    while len(_FEEDS) > MAX_ENTITIES:
        _FEEDS.popitem(last=False)


def _touch_locked(entity_id: str, *, create: bool) -> dict | None:
    """Return the entity's store, marking it most-recently-active.

    Runs idle-eviction first (lazy). If `create` is True a missing entity is
    created (publish path); otherwise None is returned (read/clear path) so we
    don't materialize a feed for an entity that was never published to.
    Caller holds _LOCK.
    """
    now = _now()
    _evict_idle_locked(now)
    store = _FEEDS.get(entity_id)
    if store is None:
        if not create:
            return None
        store = _new_store()
        _FEEDS[entity_id] = store
    store["last_active"] = now
    _FEEDS.move_to_end(entity_id)  # mark most-recently-active (LRU tail)
    if create:
        _enforce_backstop_locked()
    return store


def publish(entity_id: str, frm: str, to: str, content: str,
            response: str | None = None, *, id: str | None = None) -> dict:
    """Add a message to `entity_id`'s team feed. `to` == 'User' renders as an
    agent->user bubble; otherwise it's an agent->agent exchange (optional
    `response`).

    When the caller already has a stable id for this message (e.g. the chat
    handler's `resp-<uuid>` rid that gets returned to the client as
    `agentResponse.responseId`), pass it via `id` so the channel feed and the
    HTTP response share one identifier. Without this, the frontend's mutation
    handler dedupes by `resp-<uuid>` while the autonomous-messages poller
    dedupes by `auto-<uuid>`-derived ids — the same Buddy reply ends up
    rendered twice in the chat.
    """
    with _LOCK:
        store = _touch_locked(entity_id, create=True)
        store["seq"] += 1
        seq = store["seq"]
        msg = {
            "id": id or f"auto-{uuid.uuid4().hex[:10]}",
            "seq": seq,
            "from": frm,
            "to": to,
            "content": content,
            "timestamp": int(time.time() * 1000),
        }
        if response is not None:
            msg["response"] = response
        feed = store["feed"]
        feed.append(msg)
        del feed[:-_MAX]
        store["oldest_retained"] = int(feed[0]["seq"]) if feed else seq + 1
    # P1.3 write-ahead: mirror to THIS entity's encrypted pending log (no-op if
    # the entity has no in-progress session). entity_id is passed EXPLICITLY so a
    # publish for entity A can never bleed into entity B's pending log (the
    # process-global "current session" cross-entity bleed Codex flagged). Sync
    # write of a small line; negligible cost. Best-effort.
    if pending_log is not None:
        try:
            pending_log.append_current(entity_id, "channel", msg)
        except Exception:
            pass
    return msg


def recent(entity_id: str, n: int = 100) -> list[dict]:
    with _LOCK:
        store = _touch_locked(entity_id, create=False)
        if store is None:
            return []
        return [dict(item) for item in store["feed"][-n:]]


def feed_window(entity_id: str, since_seq: int) -> tuple[list[dict], int, int, bool]:
    """Return `entity_id`'s User messages while advancing over every observed
    feed message for that entity."""
    with _LOCK:
        store = _touch_locked(entity_id, create=False)
        if store is None:
            # No feed for this entity yet: nothing newer, cursor unmoved, and
            # since the store is empty there is no gap to report.
            return [], since_seq, since_seq, False
        snapshot = [dict(item) for item in store["feed"]]
        oldest = store["oldest_retained"]
        highest = int(snapshot[-1]["seq"]) if snapshot else since_seq
    messages = [
        item for item in snapshot
        if item.get("to") == "User" and int(item.get("seq") or 0) > since_seq
    ]
    gap = bool(snapshot) and since_seq > 0 and since_seq < oldest
    return messages, max(since_seq, highest), oldest, gap


def clear(entity_id: str) -> None:
    """Clear `entity_id`'s feed, preserving its monotonic seq (so cursors held
    by pollers don't collide with re-published messages) exactly as the global
    version did."""
    with _LOCK:
        store = _FEEDS.get(entity_id)
        if store is None:
            # Nothing to clear; don't materialize a feed just to empty it.
            return
        store["feed"].clear()
        store["oldest_retained"] = store["seq"] + 1
        store["last_active"] = _now()
        _FEEDS.move_to_end(entity_id)
