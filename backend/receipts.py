"""0G receipt trail (Codex-C) — PER-ENTITY so api.py, triggers.py, and autonomous
loops record into the ledger of the visitor they are serving. Surfaced via
GET /api/receipts and the frontend's '0G LEDGER' panel: proof that every model
call is a real 0G inference.

Per-user separation (#93 hosted demo): the demo moved from ONE shared "ent-demo"
to a UNIQUE entity per visitor, so each visitor's ledger + per-agent status must
be ISOLATED. Every public function now takes `entity_id` as its FIRST argument
and reads/writes only that tenant's slice. Two visitors never see each other's
receipts or each other's agent badges.

#109 — `health_ping` lets background loops (Radar OSV scans, Bounty Hunter
Devpost sweeps) light the #106 sidebar activity badge WITHOUT pretending a
non-inference HTTP fetch is a 0G model call: it updates `_LAST_BY_AGENT[entity]`
only, never appends to that entity's `_RECEIPTS`, and carries an `activity`
label instead of a `model`. The 0G LEDGER stays exactly what it claims to be —
real inferences.

Bounding (mirrors channel/demo_limits: NO user cap, bound only by idle-eviction
+ a high RAM backstop). The demo has no hard cap on simultaneous visitors, so we
must not reject or evict an ACTIVE entity. Instead:
  - every read/write touches the entity's last-seen clock;
  - when the number of tracked entities exceeds a soft target, the most-IDLE
    entities (untouched for at least `_IDLE_EVICT_SEC`) are dropped first;
  - a high hard cap (`_MAX_ENTITIES`) is the RAM backstop — if idle eviction
    can't get under the soft target (a genuine flood of simultaneously-active
    visitors), the oldest-touched entities are dropped to stay under the
    backstop. An entity touched in THIS request is never the one evicted (it is
    the most-recently-touched), so an active visitor's ledger is never pulled
    out from under them.
Eviction drops a whole entity's slice at once (its ledger + its per-agent map),
which is correct: losing a long-idle visitor's in-memory receipts only costs
them the "this session" badge history, never any persisted/encrypted data.
"""

import threading
import time

# Per-entity 0G LEDGER: entity_id -> capped list of inference receipts.
_RECEIPTS: dict[str, list[dict]] = {}
_MAX = 200  # per-entity ledger cap (the ring length, unchanged from global v1)

# Per-entity, then per-agent, last-call map — kept SEPARATE from each entity's
# capped ring so an agent's most recent health survives even when 200+ other
# calls have scrolled it out of that entity's _RECEIPTS. Feeds the sidebar's
# real status badge. Shape: entity_id -> {agent_name -> entry}.
_LAST_BY_AGENT: dict[str, dict[str, dict]] = {}

# Idle-eviction bookkeeping: entity_id -> monotonic time it was last touched
# (any record/health_ping/recent/last_by_agent for that entity). Eviction reads
# this to drop the most-idle entities first.
_LAST_TOUCH: dict[str, float] = {}

# Bounding knobs (NO per-user cap — see module docstring).
#   _SOFT_ENTITIES   — above this, try idle-only eviction on each write.
#   _IDLE_EVICT_SEC  — an entity untouched this long is fair game for the soft
#                      sweep (an actively-polled demo visitor touches their
#                      slice every few seconds via the states/receipts polls).
#   _MAX_ENTITIES    — hard RAM backstop; never exceeded after a write.
_SOFT_ENTITIES = 2000
_IDLE_EVICT_SEC = 1800.0  # 30 min idle
_MAX_ENTITIES = 20000

# One RLock guards the append->trim->_LAST_BY_AGENT invariant, the idle clocks,
# eviction, and every read/write of any structure. Background writers run inside
# asyncio.to_thread (Radar scan, Bounty sweep) so record() / health_ping() /
# recent() / last_by_agent() can race; serialize them. RLock (not Lock) so a
# future nested call can't self-deadlock. This lock is a LEAF — never held while
# acquiring any other lock — so it can't participate in a cycle.
_LOCK = threading.RLock()


def _touch_and_evict(entity_id: str, now: float) -> None:
    """Mark `entity_id` as just-used and bound the tracked-entity count.

    MUST be called under `_LOCK`. `entity_id` has just been read or written, so
    it is the most-recently-touched and can NEVER be the one evicted here — an
    active visitor's slice is never pulled out from under them (no-reject /
    no-evict-active invariant).
    """
    _LAST_TOUCH[entity_id] = now
    if len(_LAST_TOUCH) <= _SOFT_ENTITIES:
        return
    # Soft sweep: drop entities idle for at least _IDLE_EVICT_SEC. The just-
    # touched entity has now == its timestamp, so (now - ts) == 0 < cutoff and
    # it is never selected.
    idle = [eid for eid, ts in _LAST_TOUCH.items()
            if now - ts >= _IDLE_EVICT_SEC]
    for eid in idle:
        _RECEIPTS.pop(eid, None)
        _LAST_BY_AGENT.pop(eid, None)
        _LAST_TOUCH.pop(eid, None)
    # Hard RAM backstop: if a genuine flood of simultaneously-active visitors
    # still leaves us over the high cap, drop the OLDEST-touched until under it.
    # The just-touched entity is the newest, so it is dropped last (and only if
    # the cap is smaller than the active set — not a real configuration).
    if len(_LAST_TOUCH) > _MAX_ENTITIES:
        oldest = sorted(_LAST_TOUCH, key=lambda e: _LAST_TOUCH[e])
        for eid in oldest[:len(_LAST_TOUCH) - _MAX_ENTITIES]:
            _RECEIPTS.pop(eid, None)
            _LAST_BY_AGENT.pop(eid, None)
            _LAST_TOUCH.pop(eid, None)


def record(entity_id: str, agent: str, model: str, status: str,
           latency_ms: int, kind: str, reason: str | None = None) -> None:
    entry = {
        "agent": agent, "provider": "0g", "model": model, "status": status,
        "latencyMs": latency_ms, "kind": kind, "timestamp": int(time.time() * 1000),
    }
    # #106 — short failure reason for the sidebar tooltip. Only stored when
    # provided; truncated so an exception repr can't bloat the ledger.
    if reason:
        entry["reason"] = reason[:120]
    now = time.monotonic()
    with _LOCK:
        receipts = _RECEIPTS.get(entity_id)
        if receipts is None:
            receipts = []
            _RECEIPTS[entity_id] = receipts
        receipts.append(entry)
        del receipts[:-_MAX]
        _LAST_BY_AGENT.setdefault(entity_id, {})[agent] = entry
        _touch_and_evict(entity_id, now)


def health_ping(entity_id: str, agent: str, kind: str, activity: str,
                detail: str = "") -> None:
    """#109 — record a successful background activity (NOT a 0G inference) for
    `entity_id`.

    Lights the #106 activity badge green via `_LAST_BY_AGENT[entity_id]` and
    NEVER touches that entity's `_RECEIPTS` (the 0G LEDGER is inference-only).
    The entry carries `activity` and NO `model`, so the frontend renders
    "background activity", not a model call.

    Honesty rule (r2-NEW-MAJOR): a `health_ping` is a NO-OP when the agent's
    current slot is an inference `error`. Background work must never clear a red
    badge — only a real `record(..., "ok", ...)` can. Background failures never
    write "error" (the bounty loop drops the ping on a failed fetch), so an
    "error" slot ALWAYS means a real inference failure. This is the existing
    #106 "ERROR never decays, only a success clears it" doctrine, made precise:
    the clearing success must be a real inference success.
    """
    now = time.monotonic()
    with _LOCK:
        agents = _LAST_BY_AGENT.get(entity_id)
        current = agents.get(agent) if agents is not None else None
        if current is not None and current.get("status") == "error":
            # Still a live tenant — keep its idle clock fresh even though the
            # ping is a no-op, so the badge it is protecting isn't evicted.
            _touch_and_evict(entity_id, now)
            return
        entry = {
            "agent": agent, "provider": "0g", "status": "ok",
            "kind": kind, "activity": activity,
            "timestamp": int(time.time() * 1000),
        }
        if detail:
            entry["detail"] = detail[:160]
        _LAST_BY_AGENT.setdefault(entity_id, {})[agent] = entry
        _touch_and_evict(entity_id, now)


def recent(entity_id: str, n: int = 50) -> list[dict]:
    now = time.monotonic()
    with _LOCK:
        receipts = _RECEIPTS.get(entity_id)
        if receipts is None:
            return []
        # Touch so an actively-polled visitor's slice isn't idle-evicted. Only
        # touch a tenant that exists — a read for an unknown entity must not
        # create tracking state for it.
        _LAST_TOUCH[entity_id] = now
        return receipts[-n:]


def last_by_agent(entity_id: str) -> dict[str, dict]:
    """#106 — COPY of `entity_id`'s per-agent most-recent receipt map (any
    kind). The copy keeps callers from mutating the live entries."""
    now = time.monotonic()
    with _LOCK:
        agents = _LAST_BY_AGENT.get(entity_id)
        if agents is None:
            return {}
        # Touch so an actively-polled visitor's slice isn't idle-evicted (only
        # for an entity we already track).
        _LAST_TOUCH[entity_id] = now
        return {name: dict(entry) for name, entry in agents.items()}
