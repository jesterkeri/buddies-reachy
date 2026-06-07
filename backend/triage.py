"""Intent triage ladder (Codex-B) — decides which specialist handles a user turn,
replacing the 5x per-message should-respond LLM gate from buddies/staging.

Ladder:
  Step 1  explicit @<Agent> or agent-name in text  -> that agent (0 LLM)
  Step 2  keyword match against DOMAIN_KEYWORDS     -> best agent (0 LLM)
  Step 3  ambiguous                                  -> default Buddy, flag for
          optional LLM fallback (handled in api.py)

Everything enters on Buddy's session (frontend patch 3). If triage picks a
specialist, the backend calls that specialist and Buddy relays; if it picks
Buddy, Buddy answers directly.

Bundle 4 additions:
  - `route()` now returns (agent, explicit, ambiguous) so the caller can opt
    into a Step-3 LLM classifier when keyword scoring missed.
  - `is_task_intent()` detects "track this / add to my tasks / remind me to"
    phrases for Chief's auto-trigger.
  - `build_fallback_prompt()` + `parse_fallback_choice()` are pure helpers
    that let api.py drive the LLM call without dragging chat dependencies
    into triage.
"""

import re

from config import DOMAIN_KEYWORDS
from agents.prompts import AGENT_NAMES

_MENTION_RE = re.compile(r"@([\w][\w ]*[\w])(?=\s|$|[.,!?])")

# Bundle 4 — Chief task auto-trigger. Match common ways a user asks the
# team to remember something. Word boundaries on either side so embedded
# fragments ("attract this idea") don't false-positive.
_TASK_INTENT_RE = re.compile(
    r"\b("
    r"track (?:this|that|it|the(?:se)?)|"
    r"add (?:this|that|it)?\s*to\s+(?:my\s+)?(?:tasks?|todo|list)|"
    r"remind me to|"
    r"todo[:\s]|"
    r"task[:\s]|"
    r"create a task|"
    r"please track"
    r")",
    re.IGNORECASE,
)


def route(content: str) -> tuple[str, bool, bool]:
    """Return (agent, explicit, ambiguous).

    - explicit=True means the USER named the agent (@mention or the name in
      text) — agent answers AS itself; Buddy does NOT relay.
    - explicit=False means we inferred the agent by keyword or fell back —
      Buddy receptionist relays.
    - ambiguous=True means Step 3 was hit (no keyword match) and the caller
      may want to invoke the LLM classifier via build_fallback_prompt /
      parse_fallback_choice. Buddy is the deterministic default until the
      LLM upgrades the pick.
    """
    lower = content.lower()

    # Step 1a: explicit @mention -> explicit
    m = _MENTION_RE.search(content)
    if m:
        name = m.group(1).strip().lower()
        for agent in AGENT_NAMES:
            if agent.lower() == name:
                return agent, True, False

    # Step 1b: bare agent name in text -> explicit
    for agent in AGENT_NAMES:
        if agent.lower() in lower:
            return agent, True, False

    # Step 2: keyword domain scoring -> inferred (Buddy relays)
    best, best_score = None, 0
    for agent, kws in DOMAIN_KEYWORDS.items():
        score = sum(1 for kw in kws if kw in lower)
        if score > best_score:
            best, best_score = agent, score
    if best and best_score > 0:
        return best, False, False

    # Step 3: default to the receptionist + flag for LLM fallback
    return "Buddy", False, True


def is_task_intent(content: str) -> tuple[bool, str]:
    """Detect 'track this' / 'add to my tasks' / 'remind me to ...' phrases.
    Return (intent_detected, extracted_title).

    The title is the message with the trigger phrase removed and surrounding
    punctuation stripped, truncated to 160 chars. If the user typed JUST the
    trigger ("track this") with no actual task, returns ('', '') so the
    caller can decide whether to ignore or prompt for more.
    """
    if not content:
        return False, ""
    match = _TASK_INTENT_RE.search(content)
    if not match:
        return False, ""
    title = (content[:match.start()] + content[match.end():]).strip(
        " .,:;-—\n\t")
    # Common case: user wrote "Track this: <thing>" — the colon was eaten by
    # the trigger; the remainder is the title. "track this" with nothing
    # after returns an empty title, which the caller should treat as no-op.
    return True, title[:160]


def build_fallback_prompt(content: str, agents: list[str] | None = None) -> str:
    """Compose a classifier prompt for the Step-3 LLM fallback. Return ONE
    line containing the agent name; the parser is strict about format."""
    names = list(agents or AGENT_NAMES)
    return (
        "You are a triage classifier. Pick exactly ONE of these agents for "
        f"the user's message: {', '.join(names)}.\n\n"
        "Return ONLY the agent's name on a line by itself. No prose, no "
        "punctuation, no explanation.\n\n"
        f"Message:\n{content}\n\n"
        "Agent:"
    )


def parse_fallback_choice(text: str,
                          agents: list[str] | None = None) -> str | None:
    """Parse the classifier's reply. Tolerate surrounding whitespace,
    backticks, quotes, and trailing punctuation. Return the canonical agent
    name (matching AGENT_NAMES case) or None if no agent matched."""
    if not text:
        return None
    names = list(agents or AGENT_NAMES)
    name_by_lower = {n.lower(): n for n in names}
    wrappers = " `*\"'.,;:!?"
    for raw_line in text.splitlines():
        # Strip wrappers + punctuation iteratively so nested markup like
        # `Hawk`. fully unwraps (one-pass .strip() would leave `Hawk`).
        cand = raw_line.strip()
        while True:
            new = cand.strip(wrappers)
            if new == cand:
                break
            cand = new
        if not cand:
            continue
        match = name_by_lower.get(cand.lower())
        if match:
            return match
    return None
