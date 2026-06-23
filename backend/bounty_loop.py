"""#109 Part B — Bounty Hunter background loop (interval Devpost opportunity scan).

Lights the #106 activity badge for Bounty Hunter by doing REAL background work
on a timer: fetch live hackathon listings from Devpost, diff against what we've
already announced, and post a war-room note when genuinely new OPEN openings
appear. No 0G inference runs on the timer (the optional ranking step stays on
the on-demand chat path at api.py), so this loop NEVER writes to the 0G LEDGER —
it `receipts.health_ping`s `_LAST_BY_AGENT` only.

Honesty contract (#109):
  - A SUCCESSFUL fetch lights the badge (`health_ping`, never `record`).
  - A FAILED fetch does NOT light the badge. After BOUNTY_FAIL_THRESHOLD
    consecutive failures we post ONE throttled war-room note, then cool down.
  - The first SUCCESSFUL tick primes silently (seeds the seen-set, pings, posts
    nothing) so a restart doesn't replay the whole board as "new". A first-tick
    FAILURE still counts toward the failure counter — "silent" suppresses the
    success announcement only.
  - `health_ping` can never clear a real inference ERROR (enforced in
    receipts.py); background work only ever lights green, never clears red.

Gating: BUDDIES_AUTONOMOUS=1 turns it on; BUDDIES_BOUNTY=0 turns it back off
(it defaults on under autonomous mode — the Devpost endpoint is public and
carries no user data, unlike the OSV watch loop which is opt-in per privacy).

v1 assumes a SINGLE uvicorn worker (the demo runs one process). Multi-worker
de-dup and multi-tenant namespacing of the badge / channel / seen-set are
called out as #93 blockers, not built here.
"""

import asyncio
import os
import time
from collections import deque

import auth
import channel
import receipts
import summarizer
from tools import bounties

_DEFAULT_INTERVAL_SEC = 21600  # 6h; demo override via BUDDIES_BOUNTY_INTERVAL_SEC
_MIN_INTERVAL_SEC = 60
_FAIL_THRESHOLD = 3
_FAIL_WARN_COOLDOWN_SEC = 3600  # 1h between repeat "feed is down" notes
_SEEN_MAX = 500
_MAX_NAMED = 5

_task: "asyncio.Task | None" = None


def enabled() -> bool:
    if os.environ.get("BUDDIES_AUTONOMOUS", "0") != "1":
        return False
    return os.environ.get("BUDDIES_BOUNTY", "1") == "1"


def _interval() -> int:
    try:
        v = int(os.environ.get("BUDDIES_BOUNTY_INTERVAL_SEC", str(_DEFAULT_INTERVAL_SEC)))
    except ValueError:
        v = _DEFAULT_INTERVAL_SEC
    return max(_MIN_INTERVAL_SEC, v)


def _clean(s: object) -> str:
    """Neutralize fence markers + strip control chars before the title/URL
    reaches the agent-readable war-room feed (it's untrusted external text)."""
    text = summarizer.neutralize_fence_markers(str(s or ""))
    text = "".join(ch for ch in text if ch == " " or ord(ch) >= 32)
    return text.replace("\n", " ").replace("\t", " ").strip()


def _open_with_url(items: list) -> list:
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if str(it.get("open_state", "")).lower() != "open":
            continue
        if not str(it.get("url", "")).strip():
            continue
        out.append(it)
    return out


def _format_note(new_items: list) -> str:
    shown = new_items[:_MAX_NAMED]
    parts = []
    for it in shown:
        title = _clean(it.get("title") or "untitled")[:80] or "untitled"
        url = _clean(it.get("url") or "")
        parts.append(f"{title} ({url})" if url else title)
    extra = len(new_items) - len(shown)
    tail = f" +{extra} more" if extra > 0 else ""
    return ("New hackathon openings on Devpost: "
            + "; ".join(parts) + tail
            + ". Ask me to rank these for your stack.")


class _State:
    def __init__(self) -> None:
        self.seen: "deque[str]" = deque(maxlen=_SEEN_MAX)
        self.seen_set: set[str] = set()
        self.primed = False
        self.consecutive_failures = 0
        self.last_warn_monotonic: "float | None" = None


def _mark_seen(state: _State, url: str) -> None:
    if url in state.seen_set:
        return
    evicted = state.seen[0] if len(state.seen) == _SEEN_MAX else None
    state.seen.append(url)  # maxlen deque drops `evicted` from the left
    state.seen_set.add(url)
    if evicted is not None and evicted not in state.seen:
        state.seen_set.discard(evicted)


def _maybe_warn(entity_id: str, state: _State) -> None:
    if state.consecutive_failures < _FAIL_THRESHOLD:
        return
    now = time.monotonic()
    if (state.last_warn_monotonic is not None
            and now - state.last_warn_monotonic < _FAIL_WARN_COOLDOWN_SEC):
        return
    # Copy: no "paused" (the loop keeps retrying every interval), no em-dash.
    channel.publish(
        entity_id, "Bounty Hunter", "Team",
        f"Devpost watch could not refresh on the last "
        f"{state.consecutive_failures} checks.")
    state.last_warn_monotonic = now


async def _tick(state: _State) -> None:
    # Per-entity: the process-global loop serves the single OWNER (it is OFF in
    # the multi-tenant demo). Target their slice; no owner -> nothing to do.
    entity_id = auth.owner_entity()
    if not entity_id:
        return
    result = await asyncio.to_thread(bounties.fetch_devpost_result)
    if not result.get("ok"):
        state.consecutive_failures += 1
        _maybe_warn(entity_id, state)
        return
    state.consecutive_failures = 0
    state.last_warn_monotonic = None

    items = _open_with_url(result.get("items", []))
    new_items = [it for it in items if str(it.get("url")) not in state.seen_set]
    for it in items:
        _mark_seen(state, str(it.get("url")))

    # A successful fetch IS background activity — light the badge even when
    # nothing is new (proof the loop is alive). No model: this made no 0G call.
    receipts.health_ping(
        entity_id, "Bounty Hunter", kind="bounty-scan", activity="devpost",
        detail=f"{len(items)} open, {len(new_items)} new")

    if not state.primed:
        state.primed = True  # silent prime: seen-set seeded + ping, no announce
        return
    if new_items:
        channel.publish(entity_id, "Bounty Hunter", "Team", _format_note(new_items))


async def _run(stop: asyncio.Event) -> None:
    interval = _interval()
    state = _State()
    # WORK-FIRST (r2-#7): the first tick fires immediately at startup so the
    # badge lights within seconds, then we wait the interval between ticks.
    while not stop.is_set():
        try:
            await _tick(state)
        except Exception as e:  # a single bad tick must not kill the loop
            print(f"[bounty_loop] tick error: {e}")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            break  # stop set
        except asyncio.TimeoutError:
            continue  # next tick


def start(stop: asyncio.Event) -> "asyncio.Task | None":
    """Spawn the background loop once. Returns the task, or None when disabled.
    Singleton-guarded: a second call while the first is live returns the same
    task (no double-spawn). No resolve_model needed — the timer never ranks."""
    global _task
    if not enabled():
        return None
    if _task is not None and not _task.done():
        return _task
    _task = asyncio.create_task(_run(stop))
    return _task
