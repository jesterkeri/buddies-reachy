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

# Pre-compiled word-boundary patterns per domain keyword. Substring matching
# (`kw in lower`) on a 4-char keyword like "code" wrongly catches
# "Code4rena" (a bug-bounty platform) and routes a Bounty Hunter message to
# Hawk. Word-boundary regex requires the keyword to be its own token. A
# trailing `s?` covers the regular-plural case ("audit" → "audits"); irregular
# plurals like "bounties" / "vulnerabilities" are listed explicitly in
# DOMAIN_KEYWORDS so they still match. Codex r1 NIT — only add the `s?` when
# the keyword doesn't already end in `s`, so "docs"/"gas" don't expand to the
# silly forms `\bdocss?\b` / `\bgass?\b` (which would match "docss"/"gass").
def _keyword_pattern(kw: str) -> "re.Pattern[str]":
    suffix = "" if kw.endswith("s") else "s?"
    return re.compile(rf"\b{re.escape(kw)}{suffix}\b", re.IGNORECASE)


_KEYWORD_PATTERNS = {
    agent: [_keyword_pattern(kw) for kw in kws]
    for agent, kws in DOMAIN_KEYWORDS.items()
}

# Bundle 4 v1.1 — extracted from the api.py magic literal. The Step-3 LLM
# fallback is only worth the round-trip when the message has enough
# substance for a classifier to disambiguate. Tuned conservatively:
# "@hawk?" (6 chars) is explicit; "how do i deploy?" (16 chars) is short
# but trivial enough to default to Buddy; "what does the router look
# like in mako" (37 chars) is the kind of thing the classifier helps on.
MIN_FALLBACK_CONTENT_CHARS = 24

# Bundle 4 — Chief task auto-trigger. Match common ways a user asks the
# team to remember something. Word boundaries on either side so embedded
# fragments ("attract this idea") don't false-positive.
_TASK_INTENT_RE = re.compile(
    r"\b("
    r"track (?:this|that|it|the(?:se)?)|"
    r"add (?:this|that|it)?\s*to\s+(?:my\s+)?(?:tasks?|todo|list)|"
    # Codex #98 r3 MINOR — \b after "to" so "remind me tomorrow" doesn't
    # partial-match "remind me to" + leave a card titled "morrow".
    r"remind me to\b|"
    r"todo[:\s]|"
    r"task[:\s]|"
    r"create a task|"
    r"please track"
    r")",
    re.IGNORECASE,
)

# #98 — temporal-request detector. SEPARATE from is_task_intent so task
# detection and time detection stay independent (the task router doesn't
# care about time; only the auto-trigger confirmation does). The point is
# narrow: did the user name a SCHEDULED time we cannot honor (no scheduler
# exists)? If so, the confirmation must say "tracked, not scheduled".
# Word-boundary anchored so "today" doesn't match "todayish" etc.
_WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_TEMPORAL_RE = re.compile(
    r"\b("
    r"tomorrow|today|tonight|yesterday|"
    r"this (?:morning|afternoon|evening|week|month|weekend)|"
    r"next (?:week|month|year|" + _WEEKDAY + r")|"
    + _WEEKDAY + r"|"
    r"in \d+ (?:second|minute|hour|day|week|month|year)s?|"
    r"at \d{1,2}(?::\d{2})?\s*(?:am|pm)|"
    r"at (?:noon|midnight)|"
    r"by (?:tomorrow|today|tonight|noon|midnight|" + _WEEKDAY
    + r"|\d{1,2}(?::\d{2})?\s*(?:am|pm))|"
    r"on (?:" + _WEEKDAY + r")|"
    r"every (?:day|week|month|morning|night|" + _WEEKDAY + r")|"
    r"later|soon"
    r")\b",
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

    # Step 2: keyword domain scoring -> inferred (Buddy relays).
    # Uses word-boundary regex so "code" doesn't match "Code4rena", "task"
    # doesn't match "task5x", etc. The regex itself is case-insensitive so
    # we search the original content rather than the lower-cased copy.
    best, best_score = None, 0
    for agent, patterns in _KEYWORD_PATTERNS.items():
        score = sum(1 for pat in patterns if pat.search(content))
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
    # Bundle 4 v1.1 — for mid-message triggers ("Hey can you track this idea
    # about logging?"), the text AFTER the trigger is almost always the
    # actual task. Fall back to the text BEFORE if after is empty (the
    # "TODO: do thing" + "Audit the wiring. Add this to my tasks." cases).
    # Joining before+after with a space (as v1 did) produced awkward
    # fragments like "Hey can you  idea about logging" with double spaces.
    # Codex r1 NIT — include ?! so "track this?" / "...idea?" don't leave
    # the trailing punctuation glued to the title (or worse, leave "?" as
    # the entire title when the trigger was followed only by punctuation).
    wrappers = " .,:;-—\n\t?!"
    after = content[match.end():].strip(wrappers)
    before = content[:match.start()].strip(wrappers)
    title = after or before
    # "track this" with nothing on either side returns an empty title,
    # which the caller should treat as no-op.
    return True, title[:160]


# "Wake the body from comms" — detect a request to control the Reachy body in
# chat and map it to one of reachy_supervisor's fixed actions. Kept narrow
# because a match SPAWNS a local process.
#
# The ANCHOR must be Reachy/robot/body-SPECIFIC (Codex MAJOR): generic words like
# "hardware", "daemon", "simulator", or "simulation" appear all over normal dev
# chat ("connect my hardware wallet", "run a simulation of this queue", "stop the
# daemon after tests") and must NOT spawn a process. So a match requires a
# control verb AND one of these robot-specific anchors. The natural phrasing is
# "start reachy" / "connect the reachy hardware" / "stop the robot".
# `\brobot\b` is robot-specific (it won't match "robotics"); the niche
# "robot framework" test tool is an accepted, benign, reversible false positive.
_BODY_ANCHOR_RE = re.compile(
    r"\b(reachy(?:\s*mini)?|robot|the\s+body)\b",
    re.IGNORECASE,
)
_BODY_START_VERB_RE = re.compile(
    r"\b(start|restart|wake|boot|launch|run|open|connect|activate|plug|"
    r"fire\s*up|spin\s*up|bring\s*up|power\s*on|turn\s*on)\b",
    re.IGNORECASE,
)
_BODY_STOP_VERB_RE = re.compile(
    r"\b(stop|shutdown|shut\s*down|kill|disconnect|deactivate|"
    r"power\s*off|turn\s*off|sleep)\b",
    re.IGNORECASE,
)
# Explicit hardware signal — only meaningful once the robot anchor is present, so
# "hardware wallet" can't reach here. A bare start (anchor + no sim/hardware
# word) defaults to the SAFE simulator.
_BODY_HARDWARE_RE = re.compile(
    r"\b(hardware|physical|real\s+robot|plug|usb)\b",
    re.IGNORECASE,
)
_BODY_SIM_RE = re.compile(r"\b(sim|simulator|simulation|simulated|virtual)\b",
                          re.IGNORECASE)


def is_body_intent(content: str) -> tuple[bool, str]:
    """Detect a request to control the Reachy body from chat. Return
    (detected, action) where action is 'start-sim' | 'start-hardware' | 'stop'.

    Conservative by design — this triggers a process spawn — so it requires BOTH
    a control verb AND a robot-specific anchor (reachy / the robot / the body);
    generic 'sim'/'hardware'/'daemon' words alone never fire. STOP is checked
    before START. A start that names neither sim nor hardware defaults to the
    SAFE simulator (never auto-touch physical hardware on an ambiguous ask).
    Both a start and a stop verb, or neither, returns (False, '') and the message
    flows to normal chat."""
    if not content or not _BODY_ANCHOR_RE.search(content):
        return False, ""
    is_stop = bool(_BODY_STOP_VERB_RE.search(content))
    is_start = bool(_BODY_START_VERB_RE.search(content))
    if is_stop and not is_start:
        return True, "stop"
    if is_start and not is_stop:
        if _BODY_HARDWARE_RE.search(content):
            return True, "start-hardware"
        if _BODY_SIM_RE.search(content):
            return True, "start-sim"
        # bare "wake up reachy" / "start the robot" — default to the simulator.
        return True, "start-sim"
    # both verbs (e.g. "stop and restart") or neither: ambiguous, don't act.
    return False, ""


def has_temporal_request(content: str) -> bool:
    """#98 — True when the message names a specific time/day/recurrence
    ("tomorrow", "Friday", "at 5pm", "in 2 hours", "every Monday").

    Kept deliberately SEPARATE from is_task_intent: a task can be tracked
    with or without a time, and only the confirmation wording branches on
    this. The caller uses it to decide whether to add the honest
    "I-can-track-but-not-schedule" caveat, since Buddies has no scheduler.
    """
    if not content:
        return False
    return bool(_TEMPORAL_RE.search(content))


# #108 — one-line role hints for the classifier roster. Names alone carry
# no routing signal for a small instruct model: live, the 30B tier sent
# "is this withdraw function safe enough to ship?" to Bounty Hunter
# ("ship" read as opportunity-flavored). GLM could lean on world knowledge
# about the names; the light tier needs the roles spelled out. Keys must
# match AGENT_NAMES; an agent without a hint renders name-only.
_ROLE_HINTS = {
    "Chief": "priorities, planning, what to work on first, coordination",
    "Hawk": "code review, security, audits, bugs, testing, smart contracts, "
            "anything about whether code is safe or correct",
    "Radar": "releases, dependency updates, CVEs, docs, ecosystem changes, "
             "research",
    "Bounty Hunter": "earning opportunities, hackathons, bounties, gigs, "
                     "jobs, grants",
    "Buddy": "wellness, breaks, food, music, mood, small talk, "
             "anything that fits nobody else",
}


def build_fallback_prompt(content: str, agents: list[str] | None = None) -> str:
    """Compose a classifier prompt for the Step-3 LLM fallback. Return ONE
    line containing the agent name; the parser is strict about format."""
    names = list(agents or AGENT_NAMES)
    roster = "\n".join(
        f"- {n}: {_ROLE_HINTS[n]}" if n in _ROLE_HINTS else f"- {n}"
        for n in names)
    return (
        "You are a triage classifier. Pick exactly ONE of these agents for "
        "the user's message:\n"
        f"{roster}\n\n"
        "Return ONLY the agent's name on a line by itself. No prose, no "
        "punctuation, no explanation.\n\n"
        f"Message:\n{content}\n\n"
        "Agent:"
    )


def parse_fallback_choice(text: str,
                          agents: list[str] | None = None) -> str | None:
    """Parse the classifier's reply. Tolerate surrounding whitespace,
    backticks, quotes, and trailing punctuation. Return the canonical agent
    name (matching AGENT_NAMES case) or None if no agent matched.

    Bundle 4 v1.1 — STRICT first-non-empty-line policy. The system prompt
    asks for the agent name on a line by itself. A chatty model that
    prepends "Reasoning: ..." and only writes the name on line 2 has
    ignored the format contract; accepting it would let a verbose reply
    smuggle past whatever shape the prompt was meant to enforce. If the
    first non-empty line doesn't unwrap to a known agent, return None and
    let the caller fall back to Buddy.
    """
    if not text:
        return None
    names = list(agents or AGENT_NAMES)
    name_by_lower = {n.lower(): n for n in names}
    wrappers = " `*\"'.,;:!?"
    for raw_line in text.splitlines():
        cand = raw_line.strip()
        if not cand:
            continue
        # Strip wrappers + punctuation iteratively so nested markup like
        # `Hawk`. fully unwraps (one-pass .strip() would leave `Hawk`).
        while True:
            new = cand.strip(wrappers)
            if new == cand:
                break
            cand = new
        # Multi-model split — the classifier now runs on the qwen instruct
        # tier, which decorates replies with emoji (live probe: "Say OK" ->
        # "OK! 😊"). The ASCII wrapper set above can't strip those, so a
        # "Radar 😊" reply silently failed to Buddy. Final unwrap: shave
        # ANY leading/trailing non-letter runs (emoji, unicode punctuation)
        # while keeping the strict first-line-only policy — a verbose
        # multi-line reply is still rejected, only decoration is forgiven.
        # Inner spaces survive, so "Bounty Hunter" still matches.
        # ASSUMES agent names are letters + spaces only — a future name
        # carrying digits (e.g. "Hawk2") would shave to "Hawk" and
        # mis-resolve; revisit this strip if that ever changes.
        cand = re.sub(r"^[^A-Za-z]+|[^A-Za-z]+$", "", cand)
        # First non-empty line is the only one we honor. Match or None.
        return name_by_lower.get(cand.lower()) if cand else None
    return None
