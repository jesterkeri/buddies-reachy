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

# #102 — a structured line-leading "CRITICAL:" tag, not the bare word. Hawk's
# prompt defines a severity scale, so ordinary output like "severity tag:
# CRITICAL, HIGH, MEDIUM, or LOW" and "No CRITICAL issues found" tripped the
# bare-word regex live and cascaded a false Chief P0 reprioritization. The
# two intentional producers already emit the tag shape: Hawk's prompt now
# instructs "CRITICAL: <issue>" for real findings only, and watch_loop's
# count-only OSV message starts with "CRITICAL: N new advisories...". The
# leading class lets the tag survive markdown bullets/headers/numbering
# ("- **CRITICAL:** x", "1. CRITICAL: y"); the [*_]* after the tag accepts
# emphasis closing before the colon ("**CRITICAL**: x", Codex r1 MINOR).
# Accepted residuals (all prompt-forbidden / self-inflicted, noise-only):
# (a) a legend formatted as a line-leading definition ("CRITICAL: means
# funds at risk"); (b) a user-authored board title starting "CRITICAL:"
# that Hawk lists in line-leading form — the missions fence protects the
# INPUT, but this regex runs on Hawk's OUTPUT (Codex r1 NIT); (c) bare
# lowercase identifier shapes like "_critical: ..." at line start (a
# sliver on the pre-existing accepted breadth — bare "critical:" has
# matched since the tag landed).
_CRITICAL_RE = re.compile(r"(?m)^[\s>*#\d.\-_]*CRITICAL[*_]*\s*:", re.IGNORECASE)


async def evaluate(entity_id: str, msg: dict, resolve_model) -> None:
    """Inspect a freshly-published message and fire any matching follow-ups for
    `entity_id` (the visitor whose turn produced the message), so the cascade's
    receipt + war-room posts land in THAT visitor's isolated slice.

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
            receipts.record(entity_id, "Chief", cfg.model, "ok", latency, "trigger")
            # War-room keeps Chief's provenance (to="Team"), but the user-facing
            # announcement comes from Buddy so the chat stays user<->Buddy and
            # voice.py --listen-feed (which speaks only Buddy->User) voices it.
            channel.publish(entity_id, "Chief", "Team", text)
            channel.publish(
                entity_id, "Buddy", "User",
                f"Hawk just flagged a critical issue and Chief is reprioritizing. {text}")
        except (ChatError, RuntimeError):
            pass  # trigger is best-effort; never break the turn
