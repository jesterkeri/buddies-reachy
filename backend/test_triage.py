"""Bundle 4 — triage tests.

route() ladder, is_task_intent helper, and the LLM fallback prompt /
parser pair. The LLM call itself is driven by api.py; here we just
verify the inputs and outputs to triage's helpers are correct.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import triage
from agents.prompts import AGENT_NAMES


# --- route() ---

def test_route_returns_three_tuple():
    """Bundle 4 — route() now exposes the ambiguous flag for the LLM
    fallback caller."""
    result = triage.route("hello")
    assert isinstance(result, tuple)
    assert len(result) == 3


def test_route_explicit_at_mention():
    agent, explicit, ambiguous = triage.route("@Hawk review my contract")
    assert agent == "Hawk"
    assert explicit is True
    assert ambiguous is False


def test_route_bare_name():
    agent, explicit, ambiguous = triage.route("Chief, what's up?")
    assert agent == "Chief"
    assert explicit is True
    assert ambiguous is False


def test_route_keyword_inferred_not_explicit():
    # "contract" is one of Hawk's domain keywords; the user didn't name
    # Hawk so it's inferred (explicit=False) and not ambiguous.
    agent, explicit, ambiguous = triage.route(
        "Please review this Solidity contract for reentrancy.")
    assert agent in AGENT_NAMES
    assert explicit is False
    assert ambiguous is False


def test_route_code4rena_bounties_goes_to_bounty_hunter():
    """Regression — 'code' (Hawk) substring used to win on 'Code4rena'
    because of the dict-insertion order. Word-boundary regex prevents
    the substring collision; 'bounties' (Bounty Hunter explicit plural)
    is the only match."""
    agent, explicit, ambiguous = triage.route(
        "Are there any bounties on Code4rena right now?")
    assert agent == "Bounty Hunter"
    assert explicit is False
    assert ambiguous is False


def test_route_substring_does_not_match_inside_other_words():
    """'code' inside 'codebase' should still match (word-prefix boundary),
    but 'code' inside 'code4rena' should NOT (digit breaks the boundary
    in the wrong direction — '4' is a word char so the keyword runs
    into it)."""
    # 'code' inside 'code4rena' → no match (Hawk score 0)
    agent, _, _ = triage.route("Code4rena audits")
    # 'audits' (Hawk plural) wins instead of misfiring on 'code'.
    assert agent == "Hawk"


def test_route_handles_plurals_via_trailing_s():
    """Regular plurals — task→tasks, audit→audits, bug→bugs — work
    automatically because of the trailing s? in the pattern."""
    assert triage.route("I have lots of tasks today")[0] == "Chief"
    assert triage.route("we need to audit these bugs")[0] == "Hawk"


def test_route_handles_irregular_plurals_via_explicit_entries():
    """Irregular plurals (y → ies) are listed explicitly in
    DOMAIN_KEYWORDS so they match without any English-pluralization
    regex hack."""
    assert triage.route("any new bounties this week?")[0] == "Bounty Hunter"
    assert triage.route("scan for vulnerabilities")[0] == "Hawk"
    assert triage.route("show me the dependencies")[0] == "Radar"


def test_route_keyword_already_ending_in_s_has_no_double_suffix():
    """Codex r1 NIT — keywords that already end in 's' ('docs', 'gas')
    must NOT get the trailing `s?` (which would build the silly
    `\\bdocss?\\b` matching 'docss'). The base form still matches."""
    # 'docs' is a Radar keyword; still routes on the literal token.
    assert triage.route("can you pull the docs for this?")[0] == "Radar"
    # 'gas' is a Hawk keyword; still matches.
    assert triage.route("how do I lower gas on this contract?")[0] == "Hawk"
    # The pattern for an s-ending keyword has no trailing s?.
    pat = triage._keyword_pattern("docs")
    assert pat.pattern == r"\bdocs\b"
    assert triage._keyword_pattern("audit").pattern == r"\baudits?\b"


def test_route_ambiguous_falls_back_to_buddy():
    agent, explicit, ambiguous = triage.route("k")
    assert agent == "Buddy"
    assert explicit is False
    assert ambiguous is True


# --- is_task_intent ---

def test_is_task_intent_track_this():
    intent, title = triage.is_task_intent(
        "Hey track this: fix the auth race condition.")
    assert intent is True
    assert "fix the auth race condition" in title.lower()


def test_is_task_intent_remind_me_to():
    intent, title = triage.is_task_intent("remind me to bump 0G models tomorrow")
    assert intent is True
    assert title.startswith("bump 0G models")


def test_is_task_intent_add_to_my_tasks():
    intent, title = triage.is_task_intent(
        "Audit Pillar 3 wiring. Add this to my tasks.")
    assert intent is True
    assert "Audit Pillar 3 wiring" in title


def test_is_task_intent_todo_prefix():
    intent, title = triage.is_task_intent("TODO: write the migration script")
    assert intent is True
    assert "write the migration script" in title.lower()


def test_is_task_intent_no_trigger_returns_false():
    intent, title = triage.is_task_intent("just chatting about the weather")
    assert intent is False
    assert title == ""


def test_is_task_intent_word_boundary_avoids_false_positive():
    """`attract this` must not match `track this`."""
    intent, _ = triage.is_task_intent("attract this customer")
    assert intent is False


def test_is_task_intent_trigger_only_returns_empty_title():
    """User typed JUST the trigger with no payload; caller should treat
    empty title as no-op rather than creating a blank task."""
    intent, title = triage.is_task_intent("track this")
    assert intent is True
    assert title == ""


def test_is_task_intent_mid_message_prefers_after():
    """Bundle 4 v1.1 — for mid-message triggers, the text AFTER is the
    task. v1 spliced before+after with a space and produced
    'Hey can you  idea about logging' (double-space, no real task)."""
    intent, title = triage.is_task_intent(
        "Hey can you track this idea about better logging?")
    assert intent is True
    assert title.startswith("idea about better logging")
    assert "  " not in title


def test_is_task_intent_strips_trailing_question_mark():
    """Codex r1 NIT — '?' must be in the wrapper strip set so 'track this?'
    doesn't leave '?' as the entire title and mid-message triggers don't
    glue the trailing '?' to the task."""
    intent, title = triage.is_task_intent("track this?")
    assert intent is True
    assert title == ""

    intent, title = triage.is_task_intent(
        "Hey can you track this idea about better logging?")
    assert intent is True
    assert title == "idea about better logging"


def test_is_task_intent_strips_trailing_exclamation():
    intent, title = triage.is_task_intent("track this!")
    assert intent is True
    assert title == ""


def test_is_task_intent_falls_back_to_before_when_after_empty():
    """Trigger at end of message ('Add this to my tasks.') has empty
    after; the title comes from before."""
    intent, title = triage.is_task_intent(
        "Bump GLM-5 max_tokens to 2000. Add this to my tasks.")
    assert intent is True
    assert title == "Bump GLM-5 max_tokens to 2000"


def test_is_task_intent_handles_none():
    intent, title = triage.is_task_intent("")
    assert intent is False
    assert title == ""


def test_is_task_intent_remind_me_tomorrow_is_not_a_trigger():
    """Codex #98 r3 MINOR regression — 'remind me to' used to partial-
    match inside 'remind me tomorrow' and create a card titled 'morrow'.
    The \\b after 'to' kills it: 'to' runs straight into 'morrow' with no
    word boundary."""
    intent, title = triage.is_task_intent("remind me tomorrow")
    assert intent is False
    assert title == ""


def test_is_task_intent_remind_me_to_x_tomorrow_still_works():
    """The boundary must not break the legitimate shape where 'to' is its
    own word and the time rides at the end."""
    intent, title = triage.is_task_intent(
        "remind me to bump max_tokens tomorrow")
    assert intent is True
    assert title == "bump max_tokens tomorrow"


def test_is_task_intent_truncates_long_title():
    long_payload = "do this thing " * 50  # ~700 chars
    intent, title = triage.is_task_intent(f"track this: {long_payload}")
    assert intent is True
    assert len(title) <= 160


# --- #98 has_temporal_request (SEPARATE from is_task_intent) ---

def test_temporal_false_for_plain_task():
    """No time language → False. The clean auto-track + plain confirm path."""
    assert triage.has_temporal_request(
        "track this: review the new staking contract") is False


def test_temporal_true_for_tomorrow():
    assert triage.has_temporal_request(
        "remind me to bump GLM-5 max_tokens tomorrow") is True


def test_temporal_true_for_common_markers():
    for msg in [
        "do it today",
        "ping me tonight",
        "review it on Friday",
        "let's sync next week",
        "meeting at 5pm",
        "call at 5:30pm",
        "remind me at noon",
        "in 2 hours",
        "in 3 days",
        "by Monday",
        "by tomorrow",
        "every morning",
        "every Tuesday",
        "circle back later",
        "do this soon",
    ]:
        assert triage.has_temporal_request(msg) is True, msg


def test_temporal_word_boundary_no_false_positive():
    """Word-boundary anchored — 'todayish' / 'soonish' don't match, and a
    plain sentence with no time stays False."""
    assert triage.has_temporal_request("this is a todayish vibe") is False
    assert triage.has_temporal_request(
        "fix the reentrancy bug in the vault") is False


def test_temporal_and_task_intent_are_independent():
    """The two detectors don't interfere. A task with a time fires BOTH;
    a task without a time fires only is_task_intent; a time without a task
    fires only has_temporal_request."""
    # task + time
    intent, _ = triage.is_task_intent("remind me to deploy tomorrow")
    assert intent is True
    assert triage.has_temporal_request("remind me to deploy tomorrow") is True
    # task, no time
    intent, _ = triage.is_task_intent("track this: write the migration")
    assert intent is True
    assert triage.has_temporal_request("track this: write the migration") is False
    # time, no task
    intent, _ = triage.is_task_intent("what's the weather tomorrow?")
    assert intent is False
    assert triage.has_temporal_request("what's the weather tomorrow?") is True


def test_temporal_handles_empty():
    assert triage.has_temporal_request("") is False


# --- LLM fallback helpers ---

def test_build_fallback_prompt_lists_all_agents():
    prompt = triage.build_fallback_prompt("ambiguous user message")
    for name in AGENT_NAMES:
        assert name in prompt
    assert "ambiguous user message" in prompt


def test_build_fallback_prompt_carries_role_hints():
    """#108 — names alone misroute on the 30B tier; every canonical agent
    line must carry its role descriptor."""
    prompt = triage.build_fallback_prompt("some ambiguous message")
    assert "- Hawk: code review, security" in prompt
    assert "- Bounty Hunter: earning opportunities" in prompt
    assert "- Buddy: wellness" in prompt


def test_build_fallback_prompt_custom_agents_render_name_only():
    """A custom agent list without hints must not KeyError; unknown names
    render as bare roster lines."""
    prompt = triage.build_fallback_prompt("msg", agents=["X", "Hawk"])
    assert "- X\n" in prompt or prompt.count("- X") == 1
    assert "- Hawk: code review" in prompt


def test_parse_fallback_choice_exact_match():
    assert triage.parse_fallback_choice("Hawk") == "Hawk"


def test_parse_fallback_choice_strips_punctuation_and_quotes():
    assert triage.parse_fallback_choice("`Hawk`.") == "Hawk"
    assert triage.parse_fallback_choice('"Bounty Hunter"') == "Bounty Hunter"


def test_parse_fallback_choice_case_insensitive():
    assert triage.parse_fallback_choice("hawk") == "Hawk"
    assert triage.parse_fallback_choice("BUDDY") == "Buddy"


def test_parse_fallback_choice_strict_first_line():
    """Bundle 4 v1.1 — STRICT first-non-empty-line policy. A chatty
    model that ignores the format contract and prepends prose gets
    rejected; the caller falls back to Buddy."""
    text = "Reasoning: because XYZ\nHawk\nDone."
    assert triage.parse_fallback_choice(text) is None


def test_parse_fallback_choice_first_line_with_wrappers():
    """First line wrapped in markup still resolves."""
    assert triage.parse_fallback_choice("`Hawk`\nDone.") == "Hawk"


def test_parse_fallback_choice_skips_leading_blank_lines():
    """Leading whitespace-only lines are skipped; the first
    *content* line is the only one honored."""
    assert triage.parse_fallback_choice("\n\n  \nHawk\nfollowing prose") == "Hawk"


def test_parse_fallback_choice_forgives_emoji_decoration():
    """Multi-model split — the classifier runs on the qwen instruct tier,
    which decorates replies (live probe: "Say OK" -> "OK! 😊"). Emoji and
    unicode punctuation around the name must unwrap; the name must
    survive intact (incl. the two-word agent)."""
    assert triage.parse_fallback_choice("Radar 😊") == "Radar"
    assert triage.parse_fallback_choice("😊 Radar!") == "Radar"
    assert triage.parse_fallback_choice("✨Bounty Hunter✨") == "Bounty Hunter"
    assert triage.parse_fallback_choice("→ Hawk ←") == "Hawk"


def test_parse_fallback_choice_decoration_does_not_loosen_strictness():
    """The emoji shave is decoration-forgiveness only: verbose multi-line
    replies and prose-wrapped names are still rejected (first-non-empty-
    line policy, Bundle 4 v1.1)."""
    assert triage.parse_fallback_choice(
        "Reasoning: this is clearly security 🤔\nHawk") is None
    assert triage.parse_fallback_choice("I think Hawk fits best 😊") is None


def test_parse_fallback_choice_returns_none_for_unknown():
    assert triage.parse_fallback_choice("RandomAgentName") is None
    assert triage.parse_fallback_choice("") is None
    assert triage.parse_fallback_choice(None) is None


def test_parse_fallback_choice_custom_agent_list():
    assert triage.parse_fallback_choice("X", agents=["X", "Y"]) == "X"
    assert triage.parse_fallback_choice("Z", agents=["X", "Y"]) is None
