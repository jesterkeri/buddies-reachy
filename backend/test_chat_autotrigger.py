"""#98 — integration tests for the chat handler's auto-trigger contract.

Codex r2 asked for exactly this: monkeypatch timed_chat + append_task and
pin (a) the deterministic confirmation lands in BOTH agentResponse.text and
the published to="User" channel copy under the same rid, (b) the failure
paths append the scratch-that line, (c) the bare-trigger shape appends the
"nothing was added" line instead of letting the prompt-block claim stand.

The LLM is faked, the task store is faked — what's under test is the
backend coordination: suffix wording, branch selection, and the deferred
Buddy->User publish carrying the finalized reply.
"""

from __future__ import annotations

import os
import sys
import tempfile
import types

os.environ.setdefault(
    "BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-autotrig-"))

sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient

import api
import auth
import channel
from encryption_errors import MemoryLocked, WrongKey

_HDRS = {"Origin": "http://localhost:5173", "X-Buddies-CSRF": "1"}

# Fake LLM reply: must NOT parse as an agent name (so the Step-3 classifier
# falls through to Buddy) and must NOT contain CRITICAL (so triggers.evaluate
# stays quiet).
_FAKE_LLM_TEXT = "Hello from the squad! All good here."

_FAKE_CFG = types.SimpleNamespace(
    agent="fake", api_key="k", base_url="http://fake/v1", model="fake-model")


def _client() -> TestClient:
    client = TestClient(api.core_app)
    client.cookies.set(
        auth.AUTH_COOKIE_NAME,
        auth.mint_user_token(
            "0x1111111111111111111111111111111111111111", "alice",
            api._auth_cfg()),
    )
    return client


def _send(client: TestClient, content: str) -> dict:
    sid = client.post(
        "/api/messaging/sessions", headers=_HDRS,
        json={"agentId": "buddy"},
    ).json()["sessionId"]
    response = client.post(
        f"/api/messaging/sessions/{sid}/messages", headers=_HDRS,
        json={"content": content},
    )
    assert response.status_code == 200, response.text
    return response.json()["agentResponse"]


def _patch_llm(monkeypatch) -> None:
    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        return _FAKE_LLM_TEXT, 7
    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)


def test_tracked_task_suffix_in_response_and_channel(monkeypatch):
    """Happy path with a temporal request: suffix (confirmation + the
    no-scheduler caveat) appears in agentResponse.text AND in the to="User"
    channel copy under the SAME rid — the deferred-publish contract."""
    _patch_llm(monkeypatch)
    monkeypatch.setattr(
        api.task_store, "append_task_dedup",
        lambda uid, task: {"tasks": [task], "stored": 1, "dropped": 0})

    resp = _send(_client(), "todo: bump GLM-5 max_tokens tomorrow")

    text = resp["text"]
    assert text.startswith(_FAKE_LLM_TEXT)
    assert "Already handled, no need to confirm" in text
    assert "Missions board" in text
    # Temporal request -> the honest tracked-not-scheduled caveat.
    assert "can't ping you at a set time" in text

    published = [m for m in channel.recent("alice", 200)
                 if m.get("id") == resp["responseId"]]
    assert len(published) == 1, "exactly one channel copy under the rid"
    assert published[0]["to"] == "User"
    assert published[0]["from"] == "Buddy"
    # The channel copy carries the SUFFIXED text (Codex r1 MAJOR — the
    # publish is deferred until after the auto-trigger finalizes reply).
    assert published[0]["content"] == text


def test_tracked_task_without_time_has_no_scheduler_caveat(monkeypatch):
    """No time named -> clean confirm, no caveat."""
    _patch_llm(monkeypatch)
    monkeypatch.setattr(
        api.task_store, "append_task_dedup",
        lambda uid, task: {"tasks": [task], "stored": 1, "dropped": 0})

    resp = _send(_client(), "todo: review the staking contract")
    assert "Already handled, no need to confirm" in resp["text"]
    assert "can't ping you at a set time" not in resp["text"]


def test_storage_failure_appends_scratch_that(monkeypatch):
    """append_task raising -> honest 'did NOT get tracked' line (Codex r1
    MAJOR), still HTTP 200 with the LLM reply preserved.

    Content is chosen to route to BUDDY (no domain keywords) because only
    the receptionist path publishes a to="User" channel copy under the rid
    — inferred-routing turns intentionally publish only the specialist's
    RAW to="Team" provenance, never the suffixed reply.
    """
    _patch_llm(monkeypatch)

    def boom(uid, task):
        raise RuntimeError("sidecar exploded")
    monkeypatch.setattr(api.task_store, "append_task_dedup", boom)

    resp = _send(_client(), "todo: water the office plants")
    assert "scratch that" in resp["text"]
    assert "did NOT get tracked" in resp["text"]
    # The deferred channel copy matches the corrected text too.
    published = [m for m in channel.recent("alice", 200)
                 if m.get("id") == resp["responseId"]]
    assert published and published[0]["content"] == resp["text"]


def test_memory_locked_gets_tailored_copy(monkeypatch):
    """Codex r2 MINOR — MemoryLocked must NOT say 'try again in a moment'
    (retrying can never fix a locked store); it points at the unlock."""
    _patch_llm(monkeypatch)

    def locked(uid, task):
        raise MemoryLocked("alice")
    monkeypatch.setattr(api.task_store, "append_task_dedup", locked)

    resp = _send(_client(), "todo: review the staking contract")
    assert "memory is locked" in resp["text"]
    assert "did NOT get tracked" in resp["text"]
    assert "Try again in a moment" not in resp["text"]


def test_wrong_key_gets_tailored_copy(monkeypatch):
    """Codex r3 NIT — pin the WrongKey branch too: honest non-retry copy,
    no 'try again in a moment' (retrying can never fix a sealed blob)."""
    _patch_llm(monkeypatch)

    def sealed(uid, task):
        raise WrongKey("AES-GCM tag mismatch")
    monkeypatch.setattr(api.task_store, "append_task_dedup", sealed)

    resp = _send(_client(), "todo: water the office plants")
    assert "did NOT get tracked" in resp["text"]
    assert "different wallet" in resp["text"]
    assert "Try again in a moment" not in resp["text"]


def test_cap_hit_appends_honest_failure(monkeypatch):
    """Codex r3 NIT — pin the landed=False branch (the 256-cap truncation
    shape: append_task returns, but our task isn't in the stored list)."""
    _patch_llm(monkeypatch)
    monkeypatch.setattr(
        api.task_store, "append_task_dedup",
        lambda uid, task: {"tasks": [], "stored": 0, "dropped": 0})

    resp = _send(_client(), "todo: water the office plants")
    assert "scratch that" in resp["text"]
    assert "-task cap" in resp["text"]
    assert "Already handled" not in resp["text"]


def test_duplicate_open_title_says_already_on_it(monkeypatch):
    """#100 — an open card with the same normalized title: the store writes
    nothing and the deterministic suffix says the ORIGINAL card is still
    open, instead of 'Already handled' implying a new card was created."""
    _patch_llm(monkeypatch)
    monkeypatch.setattr(
        api.task_store, "append_task_dedup",
        lambda uid, task: {"tasks": [], "stored": 0, "dropped": 0,
                           "duplicate_of": "task-original",
                           "duplicate_title": "water the office plants",
                           "duplicate_status": "todo"})

    resp = _send(_client(), "todo: water the office plants")
    assert "Already on it" in resp["text"]
    assert "didn't add a duplicate card" in resp["text"]
    assert "Already handled" not in resp["text"]
    assert "scratch that" not in resp["text"]
    # The deferred channel copy carries the same finalized text.
    published = [m for m in channel.recent("alice", 200)
                 if m.get("id") == resp["responseId"]]
    assert published and published[0]["content"] == resp["text"]


def test_duplicate_with_temporal_request_repeats_caveat(monkeypatch):
    """#100 + #98 — duplicate AND a named time: still honest about the
    missing scheduler (the existing card can't ping them either)."""
    _patch_llm(monkeypatch)
    monkeypatch.setattr(
        api.task_store, "append_task_dedup",
        lambda uid, task: {"tasks": [], "stored": 0, "dropped": 0,
                           "duplicate_of": "task-original",
                           "duplicate_title": "water the office plants",
                           "duplicate_status": "todo"})

    resp = _send(_client(), "todo: water the office plants tomorrow")
    assert "didn't add a duplicate card" in resp["text"]
    assert "can't ping you at a set time" in resp["text"]


def test_bare_trigger_appends_nothing_added_line(monkeypatch):
    """Codex r2 MAJOR — bare trigger ('track this' with no title) creates
    NO card; the deterministic line must say nothing was added so the
    prompt-block's 'acknowledge as handled' can't stand uncorrected."""
    _patch_llm(monkeypatch)

    calls = []
    monkeypatch.setattr(
        api.task_store, "append_task_dedup",
        lambda uid, task: calls.append(task) or {"tasks": [task]})

    resp = _send(_client(), "track this")
    assert calls == [], "no card may be created for a bare trigger"
    assert "nothing was added to your Missions board" in resp["text"]


# ── #107 — Bounty Hunter fabrication guard ──

_FABRICATED_BH_TEXT = (
    "Let's scan the opportunities — I'm pulling live data from hackathons "
    "and bug bounties.\n\n(All with live listings fetched just now)\n\n"
    "| Opportunity | Prize | Deadline |\n"
    "| MadeUp Hack | $50K total | Jun 27 |\n"
)

_HONEST_BH_TEXT = (
    "I can pull live listings when you ask about hackathons or bounties — "
    "my feeds didn't run for this message, so no specific events from me. "
    "Want me to scan?"
)


def _bh_guard_setup(monkeypatch, llm_text: str, fetch_items: list) -> None:
    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        if "routing classifier" in system:
            return "Bounty Hunter", 5
        return llm_text, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)
    monkeypatch.setattr(api.bounties, "fetch_devpost", lambda: fetch_items)
    monkeypatch.setattr(
        api.bounties, "format_listings",
        lambda items: "Live hackathon listings (fetched just now from "
                      "devpost.com — REAL data): MadeUp Hack $50K")


def test_bounty_intent_widened_to_earn_shapes():
    """#107 — money-shaped wording now gates the live fetch (the live miss:
    'earn from my coding skills' fetched nothing)."""
    for content in (
        "any good ways to earn from my coding skills this month?",
        "how do i make some money on the side?",
        "looking for a side hustle",
        "i need more income this summer",
        "ways to get paid for open source work",
    ):
        assert api._BOUNTY_INTENT.search(content), content
    # The original narrow-phrase guards still hold.
    assert not api._BOUNTY_INTENT.search("the job failed on CI again")
    assert not api._BOUNTY_INTENT.search("grant access to the repo")


def test_fetchless_fabrication_gets_corrected(monkeypatch):
    """#107 — no fetch ran (no intent words in the message) but the reply
    claims live listings AND looks like listings: the deterministic
    correction lands on the user-facing reply and a war-room note fires."""
    _bh_guard_setup(monkeypatch, _FABRICATED_BH_TEXT, fetch_items=[])

    resp = _send(_client(), "what should i do with my coding skills soon?")
    assert resp["routedTo"] == "Bounty Hunter"
    assert "no live Devpost data made it into this reply" in resp["text"]
    assert "UNVERIFIED" in resp["text"]
    notes = [m for m in channel.recent("alice", 200)
             if m.get("from") == "Bounty Hunter"
             and "No live fetch ran this turn" in (m.get("content") or "")]
    assert notes, "war-room fabrication note missing"


def test_fetch_ran_but_empty_fabrication_still_corrected(monkeypatch):
    """Codex #107 r1 MINOR — the flagship real-world path: the user USED a
    trigger word, the fetch ran but returned [] (Devpost down), and the
    model fabricated anyway. The correction must fire and its wording must
    not claim the feeds "only run when you ask" to a user who just
    asked."""
    _bh_guard_setup(monkeypatch, _FABRICATED_BH_TEXT, fetch_items=[])

    resp = _send(_client(), "any hackathons worth entering this month?")
    assert resp["routedTo"] == "Bounty Hunter"
    assert "no live Devpost data made it into this reply" in resp["text"]
    assert "came back empty" in resp["text"]
    assert "only run when you ask" not in resp["text"]


def test_injected_listings_get_no_correction(monkeypatch):
    """#107 — when REAL listings were injected, 'fetched just now' is the
    truth; the guard must stay silent."""
    _bh_guard_setup(monkeypatch, _FABRICATED_BH_TEXT,
                    fetch_items=[{"title": "MadeUp Hack"}])

    # Intent word present -> fetch branch runs -> items injected.
    resp = _send(_client(), "any hackathons worth entering this month?")
    assert resp["routedTo"] == "Bounty Hunter"
    assert "no live Devpost data made it into this reply" not in resp["text"]


def test_honest_fetchless_reply_gets_no_correction(monkeypatch):
    """#107 — an honest 'I can pull live listings, just ask' mentions live
    data but has NO listing shape: the guard must not fire."""
    _bh_guard_setup(monkeypatch, _HONEST_BH_TEXT, fetch_items=[])

    resp = _send(_client(), "what should i do with my coding skills soon?")
    assert resp["routedTo"] == "Bounty Hunter"
    assert "no live Devpost data made it into this reply" not in resp["text"]


def test_non_task_message_gets_no_suffix(monkeypatch):
    """A plain message (no task intent) must not grow any suffix."""
    _patch_llm(monkeypatch)

    resp = _send(_client(), "how is everyone doing over there?")
    assert resp["text"] == _FAKE_LLM_TEXT


def test_classifier_gets_deliberate_routing_budget(monkeypatch):
    """#105 — the Step-3 classifier runs at a REAL budget (2000 tokens, so
    a reasoning model can think and still emit the choice) with the #103
    retry as a deliberate safety net. The 32-token fail-fast era is over:
    Joshua's product call is that Chief routes by question type."""
    calls = []

    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        calls.append({"system": system, "max_tokens": max_tokens,
                      "retry_on_empty": retry_on_empty})
        return _FAKE_LLM_TEXT, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)

    _send(_client(), "how is everyone doing over there?")
    classifier_calls = [c for c in calls if "routing classifier" in c["system"]]
    assert classifier_calls, "expected the Step-3 classifier to run"
    assert all(c["max_tokens"] == 2000 for c in classifier_calls)
    assert all(c["retry_on_empty"] is True for c in classifier_calls)


def test_classifier_routes_ambiguous_turn_to_specialist(monkeypatch):
    """#105 — a working classifier actually routes: the bubble is
    attributed to the specialist (same-model passthrough, #97), Chief
    drops a war-room routing note (the router is visible, not silent
    magic), and the triage call lands on the receipts ledger."""
    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        if "routing classifier" in system:
            return "Radar", 5
        return _FAKE_LLM_TEXT, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)

    resp = _send(
        _client(),
        "did anything important change in the latest ethers release?")
    assert resp["routedTo"] == "Radar"
    assert resp["actualAgent"] == "Radar"
    notes = [m for m in channel.recent("alice", 200)
             if m.get("from") == "Chief"
             and "Radar's lane" in (m.get("content") or "")]
    assert notes, "Chief routing provenance missing from the war room"
    import receipts
    triage_receipts = [r for r in receipts.recent("alice", 50)
                       if r.get("kind") == "triage"
                       and r.get("agent") == "Chief"]
    assert triage_receipts, "triage call missing from the receipts ledger"


def test_classifier_runs_on_buddys_model(monkeypatch):
    """Multi-model split — the routing classifier rides BUDDY's config
    (the fast instruct tier), not Chief's (GLM-5, reasoning): a one-word
    routing decision gains nothing from reasoning and would cost ~20-30s
    per ambiguous turn. Chief stays the router in attribution (war-room
    note + triage receipt); only the engine is Buddy's."""
    calls = []

    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        calls.append({"agent": cfg.agent, "system": system})
        return _FAKE_LLM_TEXT, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    # Distinct cfg per agent so the classifier's engine is identifiable.
    monkeypatch.setattr(api, "_model", lambda name: types.SimpleNamespace(
        agent=name, api_key="k", base_url="http://fake/v1", model=f"m-{name}"))

    _send(_client(), "how is everyone doing over there?")
    classifier_calls = [c for c in calls if "routing classifier" in c["system"]]
    assert classifier_calls, "expected the Step-3 classifier to run"
    assert all(c["agent"] == "Buddy" for c in classifier_calls)


def test_classifier_failure_still_falls_back_to_buddy(monkeypatch):
    """#105 — the Buddy fallback survives: a classifier that errors keeps
    the turn alive on the receptionist default."""
    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        if "routing classifier" in system:
            raise RuntimeError("classifier exploded")
        return _FAKE_LLM_TEXT, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)

    resp = _send(
        _client(),
        "did anything important change in the latest ethers release?")
    assert resp["routedTo"] == "Buddy"
    assert resp["text"] == _FAKE_LLM_TEXT


def test_missions_block_injected_into_prompt(monkeypatch):
    """#99 wiring — the chat handler prepends the live missions block to the
    user prompt for EVERY agent, read fresh each turn."""
    prompts = []

    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        prompts.append(prompt)
        return _FAKE_LLM_TEXT, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)
    fake_block = ("CURRENT MISSIONS BOARD (REAL — the user's live task "
                  "tracker; 1 open).\nBEGIN_UNTRUSTED_MISSION_DATA\n"
                  '- [P2/todo] "water the plants" (assignee: Chief)\n'
                  "END_UNTRUSTED_MISSION_DATA")
    monkeypatch.setattr(api.task_store, "missions_block",
                        lambda uid: fake_block)

    _send(_client(), "how is everyone doing over there?")
    agent_prompts = [p for p in prompts
                     if "BEGIN_UNTRUSTED_MISSION_DATA" in p]
    assert agent_prompts, f"missions block missing from prompts: {prompts}"


def test_missions_block_failure_never_breaks_chat(monkeypatch):
    """#99 — a locked/unreadable task store skips the block silently."""
    _patch_llm(monkeypatch)

    def locked(uid):
        raise MemoryLocked("alice")
    monkeypatch.setattr(api.task_store, "missions_block", locked)

    resp = _send(_client(), "how is everyone doing over there?")
    assert resp["text"] == _FAKE_LLM_TEXT


def test_chat_system_prompt_carries_live_clock(monkeypatch):
    """#101 wiring — the chat handler must call the specialist with
    system_with_clock(), not the static SYSTEM_PROMPTS dict, so every turn
    knows the current date/time."""
    systems = []

    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000,
                              retry_on_empty=True):
        systems.append(system)
        return _FAKE_LLM_TEXT, 7

    monkeypatch.setattr(api, "timed_chat", fake_timed_chat)
    monkeypatch.setattr(api, "_model", lambda name: _FAKE_CFG)

    _send(_client(), "how is everyone doing over there?")
    # The Step-3 routing classifier may run first and is deliberately
    # clock-free; the agent call (the one carrying a Buddies persona) is
    # what must know the time.
    agent_systems = [s for s in systems if "productivity squad" in s]
    assert agent_systems, f"no agent persona call captured: {systems}"
    assert all("## Current date & time" in s for s in agent_systems)
