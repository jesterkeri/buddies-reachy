"""Small honest ambient loops for the demo.

Radar security notices and Hawk CRITICAL findings are produced only by the
real P2.3 OSV watch pipeline. No canned security messages live here.
"""

import asyncio
import os
import time

import channel

_SESSION_START = time.time()

_CANNED = {
    "Bounty Hunter": [
        "Devpost watch is ready. Ask me to fetch live hackathons when you want a ranked list.",
    ],
    "Chief": [
        "Standup check: reviewing priorities and waiting on the next team signal.",
    ],
}

_INTERVALS = {"Bounty Hunter": 95, "Chief": 130}


async def _ambient_loop(agent: str, items: list[str], interval: float,
                        stop: asyncio.Event):
    i = 0
    while not stop.is_set():
        await asyncio.sleep(interval)
        if stop.is_set():
            break
        channel.publish(agent, "Team", items[i % len(items)])
        i += 1


async def _buddy_loop(stop: asyncio.Event):
    nudged = False
    while not stop.is_set():
        await asyncio.sleep(30)
        if stop.is_set():
            break
        elapsed_min = (time.time() - _SESSION_START) / 60
        if not nudged and elapsed_min >= 90:
            channel.publish(
                "Buddy", "User",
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
