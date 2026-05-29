"""Intent triage ladder (Codex-B) — decides which specialist handles a user turn,
replacing the 5x per-message should-respond LLM gate from buddies/staging.

Ladder:
  Step 1  explicit @<Agent> or agent-name in text  -> that agent (0 LLM)
  Step 2  keyword match against DOMAIN_KEYWORDS     -> best agent (0 LLM)
  Step 3  ambiguous                                  -> default Buddy
          (3B will add an optional 1-call LLM fallback here)

Everything enters on Buddy's session (frontend patch 3). If triage picks a
specialist, the backend calls that specialist and Buddy relays; if it picks
Buddy, Buddy answers directly.
"""

import re

from config import DOMAIN_KEYWORDS
from agents.prompts import AGENT_NAMES

_MENTION_RE = re.compile(r"@([\w][\w ]*[\w])(?=\s|$|[.,!?])")


def route(content: str) -> tuple[str, bool]:
    """Return (agent, explicit).

    explicit=True means the USER named the agent (@mention or the name in text) —
    so the agent should answer AS itself in the chat. explicit=False means we
    inferred the agent by keyword (or fell back to Buddy) — Buddy receptionist
    relays it. This keeps the chat coherent: "@Chief" shows Chief; "review my
    contract" shows Buddy relaying Hawk.
    """
    lower = content.lower()

    # Step 1a: explicit @mention -> explicit
    m = _MENTION_RE.search(content)
    if m:
        name = m.group(1).strip().lower()
        for agent in AGENT_NAMES:
            if agent.lower() == name:
                return agent, True

    # Step 1b: bare agent name in text -> explicit
    for agent in AGENT_NAMES:
        if agent.lower() in lower:
            return agent, True

    # Step 2: keyword domain scoring -> inferred (Buddy relays)
    best, best_score = None, 0
    for agent, kws in DOMAIN_KEYWORDS.items():
        score = sum(1 for kw in kws if kw in lower)
        if score > best_score:
            best, best_score = agent, score
    if best and best_score > 0:
        return best, False

    # Step 3: default to the receptionist
    return "Buddy", False
