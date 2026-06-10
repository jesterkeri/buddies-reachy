"""Cross-agent triggers — ports buddies/staging src/shared/triggers.ts.

A trigger watches messages on the TeamChannel and fires a follow-up agent action.
The flagship demo trigger: Hawk posts a CRITICAL finding -> Chief reprioritizes
-> the follow-up is marked to='User' so Buddy voices it.

`evaluate` is async and takes a model resolver + the chat primitive so it can
make the follow-up LLM call without importing api.py (avoids a cycle).
"""

import re

import channel
import receipts
from agents.prompts import system_with_clock
from chat import timed_chat, ChatError

_CRITICAL_RE = re.compile(r"\bCRITICAL\b", re.IGNORECASE)


async def evaluate(msg: dict, resolve_model) -> None:
    """Inspect a freshly-published message and fire any matching follow-ups.

    `resolve_model(name)` returns that agent's ModelConfig. Failures are swallowed
    (a trigger must never break the originating turn)."""
    # Hawk CRITICAL -> Chief reprioritizes, surfaced to the user via Buddy.
    if msg.get("from") == "Hawk" and _CRITICAL_RE.search(msg.get("content", "")):
        try:
            cfg = resolve_model("Chief")
            prompt = (
                f"Hawk just flagged a CRITICAL issue:\n\n{msg['content']}\n\n"
                "Reprioritize the team in 2 sentences: bump this to P0 and say who you're "
                "putting on it."
            )
            text, latency = await timed_chat(cfg, prompt,
                                             system=system_with_clock("Chief"))
            receipts.record("Chief", cfg.model, "ok", latency, "trigger")
            # War-room keeps Chief's provenance (to="Team"), but the user-facing
            # announcement comes from Buddy so the chat stays user<->Buddy and
            # voice.py --listen-feed (which speaks only Buddy->User) voices it.
            channel.publish("Chief", "Team", text)
            channel.publish(
                "Buddy", "User",
                f"Hawk just flagged a critical issue and Chief is reprioritizing. {text}")
        except (ChatError, RuntimeError):
            pass  # trigger is best-effort; never break the turn
