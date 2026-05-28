"""Autonomous agent loops — ports the scheduling pattern of buddies/staging
src/shared/autonomous-loops.ts.

Each agent posts ambient activity to the TeamChannel on a slow interval so the
war-room looks alive during the demo. Buddy's loop is the only "real" one (it
nudges based on elapsed session time); the other four post canned, plausible
demo content. Ambient posts use to='Team' (war-room only, not the chat); the
Hawk loop additionally routes its CRITICAL post through triggers so Chief reacts
and Buddy voices it.

Gated behind BUDDIES_AUTONOMOUS=1 so it stays silent during the interactive
smoke test and is switched on for the demo dry-run.
"""

import asyncio
import os
import time

import channel
import triggers

_SESSION_START = time.time()

_CANNED = {
    "Bounty Hunter": [
        "Scanning Devpost + Superteam: 3 live hackathons match your stack. Top hit: $5K Solana DeFi, 8 days left, 87% skill match.",
        "Immunefi briefing: new DEX bug bounty, $50K pool, complexity HIGH. Want the scope?",
    ],
    "Radar": [
        "Heads up: solana web3.js v2 shipped overnight — 14 breaking changes, 3 touch your APIs. Pulled the migration guide.",
        "New CVE in a dependency you use. Severity MEDIUM. I flagged the patch version to Hawk.",
    ],
    "Chief": [
        "Standup check: 2 P1 tasks open, 1 in review. Nudging whoever's idle.",
    ],
}

_INTERVALS = {"Bounty Hunter": 95, "Radar": 110, "Chief": 130, "Hawk": 70}


async def _ambient_loop(agent: str, items: list[str], interval: float, stop: asyncio.Event):
    i = 0
    while not stop.is_set():
        await asyncio.sleep(interval)
        if stop.is_set():
            break
        channel.publish(agent, "Team", items[i % len(items)])
        i += 1


async def _hawk_loop(interval: float, stop: asyncio.Event, resolve_model):
    # Hawk occasionally surfaces a CRITICAL finding, which fires the Chief trigger.
    items = [
        "Idle scan complete: no new commits since last check.",
        "CRITICAL: reentrancy in withdraw() — state update happens after the external call (line 42). Move the balance write before the transfer.",
    ]
    i = 0
    while not stop.is_set():
        await asyncio.sleep(interval)
        if stop.is_set():
            break
        msg = channel.publish("Hawk", "Team", items[i % len(items)])
        await triggers.evaluate(msg, resolve_model)
        i += 1


async def _buddy_loop(stop: asyncio.Event):
    # Real-ish: nudge a break once the session passes a threshold.
    nudged = False
    while not stop.is_set():
        await asyncio.sleep(30)
        if stop.is_set():
            break
        elapsed_min = (time.time() - _SESSION_START) / 60
        if not nudged and elapsed_min >= 90:
            channel.publish("Buddy", "User",
                            "You've been at it 90 minutes straight 😅 grab water and a quick stretch — I'll hold the timer.")
            nudged = True


def enabled() -> bool:
    return os.environ.get("BUDDIES_AUTONOMOUS", "0") == "1"


async def start(stop: asyncio.Event, resolve_model) -> list[asyncio.Task]:
    """Launch all autonomous loops. Returns the task handles. No-op if disabled."""
    if not enabled():
        return []
    tasks = [
        asyncio.create_task(_ambient_loop(a, _CANNED[a], _INTERVALS[a], stop))
        for a in _CANNED
    ]
    tasks.append(asyncio.create_task(_hawk_loop(_INTERVALS["Hawk"], stop, resolve_model)))
    tasks.append(asyncio.create_task(_buddy_loop(stop)))
    return tasks
