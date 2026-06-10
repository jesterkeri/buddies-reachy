"""#103 — empty-content retry in async_chat_once.

GLM-5 (a reasoning model) sometimes spends the entire max_tokens budget on
thinking and returns empty content — live failure: bare "track this" made
Buddy answer "(Buddy is unavailable: empty content)". The fix retries ONCE
at max(max_tokens * 2, EMPTY_RETRY_MIN_TOKENS). These tests fake the OpenAI
client and pin: retry fires only on empty content, escalates the budget
correctly, respects the floor, never retries transport errors, and can be
disabled per-call.
"""

from __future__ import annotations

import asyncio
import sys
import os
import types

sys.path.insert(0, os.path.dirname(__file__))

import httpx
import pytest
from openai import APITimeoutError

import chat


_CFG = types.SimpleNamespace(
    agent="Hawk", api_key="k", base_url="http://fake/v1", model="fake-model")


def _resp(content: str):
    return types.SimpleNamespace(choices=[
        types.SimpleNamespace(message=types.SimpleNamespace(content=content))])


class _FakeCompletions:
    """Pops one scripted item per create() call: a response object to return
    or an exception to raise. Records every call's kwargs."""

    def __init__(self, script: list, calls: list):
        self._script = script
        self._calls = calls

    async def create(self, **kwargs):
        self._calls.append(kwargs)
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _install(monkeypatch, script: list) -> list:
    calls: list = []

    def fake_client(**kwargs):
        return types.SimpleNamespace(chat=types.SimpleNamespace(
            completions=_FakeCompletions(script, calls)))

    monkeypatch.setattr(chat, "AsyncOpenAI", fake_client)
    return calls


def test_success_first_try_makes_one_call(monkeypatch):
    calls = _install(monkeypatch, [_resp("all clear")])
    out = asyncio.run(chat.async_chat_once(_CFG, "audit this"))
    assert out == "all clear"
    assert len(calls) == 1
    assert calls[0]["max_tokens"] == 2000


def test_empty_then_content_retries_at_doubled_budget(monkeypatch):
    calls = _install(monkeypatch, [_resp(""), _resp("recovered")])
    out = asyncio.run(chat.async_chat_once(_CFG, "track this"))
    assert out == "recovered"
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 2000
    # 2000 * 2 = 4000 > EMPTY_RETRY_MIN_TOKENS, so doubling wins.
    assert calls[1]["max_tokens"] == 4000


def test_small_budget_retry_uses_floor(monkeypatch):
    """The 32-token triage classifier would retry at 64 — still all-reasoning.
    The floor lifts it to EMPTY_RETRY_MIN_TOKENS."""
    calls = _install(monkeypatch, [_resp(""), _resp("Hawk")])
    out = asyncio.run(chat.async_chat_once(_CFG, "classify", max_tokens=32))
    assert out == "Hawk"
    assert calls[1]["max_tokens"] == chat.EMPTY_RETRY_MIN_TOKENS


def test_whitespace_only_counts_as_empty(monkeypatch):
    calls = _install(monkeypatch, [_resp("  \n\t "), _resp("ok")])
    assert asyncio.run(chat.async_chat_once(_CFG, "p")) == "ok"
    assert len(calls) == 2


def test_empty_twice_raises_with_retry_note(monkeypatch):
    calls = _install(monkeypatch, [_resp(""), _resp("")])
    with pytest.raises(chat.ChatError) as exc:
        asyncio.run(chat.async_chat_once(_CFG, "p"))
    assert "empty content" in str(exc.value)
    assert "retry" in str(exc.value)
    assert len(calls) == 2


def test_retry_disabled_raises_after_one_call(monkeypatch):
    calls = _install(monkeypatch, [_resp("")])
    with pytest.raises(chat.ChatError) as exc:
        asyncio.run(chat.async_chat_once(_CFG, "p", retry_on_empty=False))
    assert "empty content" in str(exc.value)
    assert "retry" not in str(exc.value)
    assert len(calls) == 1


def test_transport_error_does_not_retry(monkeypatch):
    """Timeouts/HTTP errors aren't budget-shaped; the script holds a second
    response that must never be consumed."""
    err = APITimeoutError(request=httpx.Request("POST", "http://fake/v1"))
    calls = _install(monkeypatch, [err, _resp("never reached")])
    with pytest.raises(chat.ChatError) as exc:
        asyncio.run(chat.async_chat_once(_CFG, "p"))
    assert "timeout" in str(exc.value)
    assert len(calls) == 1


def test_no_choices_does_not_retry(monkeypatch):
    """A choiceless response is a malformed reply, not a budget problem."""
    calls = _install(monkeypatch, [types.SimpleNamespace(choices=[]),
                                   _resp("never reached")])
    with pytest.raises(chat.ChatError) as exc:
        asyncio.run(chat.async_chat_once(_CFG, "p"))
    assert "no choices" in str(exc.value)
    assert len(calls) == 1


def test_timed_chat_forwards_retry_and_reports_total_latency(monkeypatch):
    calls = _install(monkeypatch, [_resp(""), _resp("recovered")])
    text, latency = asyncio.run(chat.timed_chat(_CFG, "p"))
    assert text == "recovered"
    assert isinstance(latency, int) and latency >= 0
    assert len(calls) == 2
