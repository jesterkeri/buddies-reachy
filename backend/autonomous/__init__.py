"""Small honest ambient loops for the demo.

Radar security notices and Hawk CRITICAL findings are produced only by the
real P2.3 OSV watch pipeline. No canned security messages live here.
"""

import asyncio
import os
import time

import auth
import channel

_SESSION_START = time.time()

# #109 r1-#8 — the canned "Bounty Hunter" ambient post is removed; the real
# bounty_loop (interval Devpost sweep) now owns Bounty Hunter's background
# activity. Chief's standup-check stub is out of #109 scope, left as-is.
_CANNED = {
    "Chief": [
        "Standup check: reviewing priorities and waiting on the next team signal.",
    ],
}

_INTERVALS = {"Chief": 130}


async def _ambient_loop(agent: str, items: list[str], interval: float,
                        stop: asyncio.Event):
    i = 0
    while not stop.is_set():
        await asyncio.sleep(interval)
        if stop.is_set():
            break
        # Per-entity: this process-global ambient loop serves the single OWNER
        # (it is OFF in the multi-tenant demo). No owner -> skip this tick.
        entity_id = auth.owner_entity()
        if entity_id:
            channel.publish(entity_id, agent, "Team", items[i % len(items)])
            i += 1


async def _buddy_loop(stop: asyncio.Event):
    nudged = False
    while not stop.is_set():
        await asyncio.sleep(30)
        if stop.is_set():
            break
        elapsed_min = (time.time() - _SESSION_START) / 60
        if not nudged and elapsed_min >= 90:
            entity_id = auth.owner_entity()
            if entity_id:
                channel.publish(
                    entity_id, "Buddy", "User",
                    "You've been at it 90 minutes straight. Grab water and a quick stretch; I'll hold the timer.")
                nudged = True


def enabled() -> bool:
    return os.environ.get("BUDDIES_AUTONOMOUS", "0") == "1"


async def start(stop: asyncio.Event, resolve_model) -> list[asyncio.Task]:
    if not enabled():
        return []
    tasks = [
        asyncio.create_task(_ambient_loop(agent, items, _INTERVALS[agent], stop))
        for agent, items in _CANNED.items()
    ]
    tasks.append(asyncio.create_task(_buddy_loop(stop)))
    return tasks
