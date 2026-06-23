"""#102 — the Hawk-CRITICAL -> Chief cascade fires on a structured tag, not
the bare word.

Live failure: Hawk's prompt defines a severity scale, so phrases like
"severity tag: CRITICAL, HIGH, MEDIUM, or LOW" and "No CRITICAL issues
found" tripped \\bCRITICAL\\b and cascaded a false Chief P0
reprioritization into the chat. The trigger now requires a line-leading
"CRITICAL:" tag (markdown bullets/headers/numbering allowed in front).
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import types

os.environ.setdefault(
    "BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-triggers-"))

sys.path.insert(0, os.path.dirname(__file__))

import pytest

import channel
import triggers


# ── the regex itself ──

@pytest.mark.parametrize("content", [
    "CRITICAL: reentrancy in withdraw()",
    "critical: lowercase tag still pages",
    "- **CRITICAL:** unchecked external call",
    # Codex r1 MINOR — emphasis closing BEFORE the colon is just as common.
    "**CRITICAL**: reentrancy in withdraw()",
    "__CRITICAL__: unchecked delegatecall",
    "## CRITICAL: storage collision",
    "> CRITICAL : spacing before the colon",
    "1. CRITICAL: integer overflow in mint()",
    "Summary looks fine overall.\nCRITICAL: drain risk in claim()",
    # The two intentional non-chat producers keep firing:
    # watch_loop's count-only OSV message…
    "CRITICAL: 3 new OSV advisories require review in the ALERTS tab.",
    # …and director.py's canned audit.
    "CRITICAL: reentrancy in withdraw() — the external call precedes the "
    "balance update. HIGH: withdrawAll() has no access control.",
])
def test_structured_tag_matches(content):
    assert triggers._CRITICAL_RE.search(content)


@pytest.mark.parametrize("content", [
    # The exact live false positive — Hawk's severity legend.
    "Every issue you report gets a severity tag: CRITICAL, HIGH, MEDIUM, "
    "or LOW.",
    "No CRITICAL issues found in this contract.",
    "Severity: CRITICAL",
    "This is critical to fix before launch.",
    "The CRITICAL label means funds are at risk.",
    "I checked for CRITICAL, HIGH and MEDIUM issues: none found.",
])
def test_prose_mentions_do_not_match(content):
    assert not triggers._CRITICAL_RE.search(content)


# ── evaluate() end-to-end with a faked model ──

_CFG = types.SimpleNamespace(
    agent="Chief", api_key="k", base_url="http://fake/v1", model="fake-model")


def _run_evaluate(monkeypatch, frm: str, content: str) -> tuple[list, int]:
    """Returns (messages published during evaluate, llm call count)."""
    calls = []

    async def fake_timed_chat(cfg, prompt, system="", max_tokens=2000):
        calls.append(prompt)
        return "Bumping this to P0 — Hawk owns the fix.", 5

    monkeypatch.setattr(triggers, "timed_chat", fake_timed_chat)
    # Track by seq, not list position — the feed caps at channel._MAX and
    # evicts from the front, so positional slicing breaks when earlier
    # tests in the suite have already filled it.
    ent = "ent-test"
    feed = channel.recent(ent, 200)
    before_seq = int(feed[-1]["seq"]) if feed else 0
    asyncio.run(triggers.evaluate(
        ent, {"id": "t-test", "from": frm, "to": "Team", "content": content},
        lambda name: _CFG))
    published = [m for m in channel.recent(ent, 200)
                 if int(m["seq"]) > before_seq]
    return published, len(calls)


def test_hawk_critical_tag_fires_chief_and_buddy(monkeypatch):
    published, llm_calls = _run_evaluate(
        monkeypatch, "Hawk", "CRITICAL: reentrancy in withdraw()")
    assert llm_calls == 1
    pairs = [(m["from"], m["to"]) for m in published]
    assert ("Chief", "Team") in pairs
    assert ("Buddy", "User") in pairs


def test_hawk_severity_legend_stays_silent(monkeypatch):
    published, llm_calls = _run_evaluate(
        monkeypatch, "Hawk",
        "Every issue gets a severity tag: CRITICAL, HIGH, MEDIUM, or LOW. "
        "No CRITICAL issues found here.")
    assert llm_calls == 0
    assert published == []


def test_non_hawk_critical_does_not_fire(monkeypatch):
    published, llm_calls = _run_evaluate(
        monkeypatch, "Radar", "CRITICAL: new CVE dropped")
    assert llm_calls == 0
    assert published == []
