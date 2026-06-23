"""#93 — demo_limits: per-IP rate limit + daily 0G spend cap, both inert unless
demo mode / BUDDIES_DEMO_LIMITS is on. Plus the shared-demo identity constants
must be valid for the auth layer."""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))

import demo_limits


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("BUDDIES_DEMO_LIMITS", raising=False)
    monkeypatch.delenv("BUDDIES_DEMO", raising=False)
    demo_limits._reset_for_tests()
    assert demo_limits.enabled() is False
    # No-ops when off: always allow.
    assert demo_limits.check_ip("1.2.3.4") is True
    assert demo_limits.check_and_count_daily() is True


def test_demo_mode_forces_limits_on(monkeypatch):
    monkeypatch.delenv("BUDDIES_DEMO_LIMITS", raising=False)
    monkeypatch.setenv("BUDDIES_DEMO", "1")
    assert demo_limits.demo_mode() is True
    assert demo_limits.enabled() is True  # demo mode always forces caps on


def test_per_ip_sliding_window(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_IP_LIMIT", "3")
    monkeypatch.setenv("BUDDIES_DEMO_IP_WINDOW_SEC", "60")
    demo_limits._reset_for_tests()
    ip = "9.9.9.9"
    assert demo_limits.check_ip(ip, now=1000.0) is True
    assert demo_limits.check_ip(ip, now=1001.0) is True
    assert demo_limits.check_ip(ip, now=1002.0) is True
    assert demo_limits.check_ip(ip, now=1003.0) is False          # 4th in-window
    assert demo_limits.check_ip(ip, now=1062.0) is True           # window slid past


def test_per_ip_is_independent_per_key(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_IP_LIMIT", "1")
    demo_limits._reset_for_tests()
    assert demo_limits.check_ip("a", now=1.0) is True
    assert demo_limits.check_ip("a", now=1.1) is False
    assert demo_limits.check_ip("b", now=1.1) is True


def test_daily_cap_and_utc_reset(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_DAILY_CALL_CAP", "2")
    demo_limits._reset_for_tests()
    day0 = 100 * 86400 + 10.0
    assert demo_limits.check_and_count_daily(wall_now=day0) is True
    assert demo_limits.check_and_count_daily(wall_now=day0 + 1) is True
    assert demo_limits.check_and_count_daily(wall_now=day0 + 2) is False   # cap hit
    nextday = 101 * 86400 + 5.0
    assert demo_limits.check_and_count_daily(wall_now=nextday) is True     # reset


def test_daily_used_reports(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_DAILY_CALL_CAP", "5")
    demo_limits._reset_for_tests()
    demo_limits.check_and_count_daily(wall_now=200 * 86400 + 1)
    used, cap = demo_limits.daily_used()
    assert used == 1 and cap == 5


def test_invalid_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_IP_LIMIT", "not-a-number")
    assert demo_limits.per_ip_limit() == 20
    monkeypatch.setenv("BUDDIES_DEMO_IP_LIMIT", "-5")
    assert demo_limits.per_ip_limit() == 20   # non-positive -> default


def test_demo_identity_constants_are_auth_valid():
    # DEMO_WALLET must pass auth._validate_wallet (0x + 40 lowercase hex, no
    # mixed case), DEMO_ENTITY must pass the entity regex — else mint_user_token
    # would reject the shared-demo session.
    assert re.match(r"^0x[0-9a-f]{40}$", demo_limits.DEMO_WALLET)
    assert re.match(r"^[A-Za-z0-9._-]{1,128}$", demo_limits.DEMO_ENTITY)


def test_demo_memory_key_stable_unique_per_entity_and_32_bytes():
    ent_a, ent_b = "ent-demo-aaaa", "ent-demo-bbbb"
    k1 = demo_limits.demo_memory_key("secret-A-0123456789abcdef", ent_a)
    k2 = demo_limits.demo_memory_key("secret-A-0123456789abcdef", ent_a)
    k3 = demo_limits.demo_memory_key("secret-B-0123456789abcdef", ent_a)
    k4 = demo_limits.demo_memory_key("secret-A-0123456789abcdef", ent_b)
    assert len(k1) == 32
    assert k1 == k2          # stable per (secret, entity) -> on-disk data decrypts across restarts
    assert k1 != k3          # differs per secret
    assert k1 != k4          # differs per ENTITY -> per-visitor isolation


def test_demo_entity_helpers():
    e = demo_limits.new_demo_entity()
    assert e.startswith("ent-demo-") and e != demo_limits.DEMO_ENTITY
    assert demo_limits.new_demo_entity() != demo_limits.new_demo_entity()  # unique
    assert re.match(r"^[A-Za-z0-9._-]{1,128}$", e)  # passes auth._VALID_ENTITY_RE
    assert demo_limits.is_demo_entity(e)
    assert demo_limits.is_demo_entity("ent-demo")           # bare legacy
    assert not demo_limits.is_demo_entity("ent-realuser123")
    assert not demo_limits.is_demo_entity("")


def test_over_budget_pre_check_does_not_increment(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_DAILY_CALL_CAP", "2")
    demo_limits._reset_for_tests()
    day = 300 * 86400 + 1.0
    assert demo_limits.over_budget(wall_now=day) is False     # nothing counted yet
    demo_limits.check_and_count_daily(wall_now=day)
    demo_limits.check_and_count_daily(wall_now=day)
    assert demo_limits.over_budget(wall_now=day) is True       # cap reached
    used, _ = demo_limits.daily_used()
    assert used == 2                                           # over_budget didn't bump
    monkeypatch.delenv("BUDDIES_DEMO_LIMITS", raising=False)
    monkeypatch.delenv("BUDDIES_DEMO", raising=False)
    assert demo_limits.over_budget(wall_now=day) is False      # disabled -> never over


def test_hits_map_is_bounded_under_distinct_ip_flood(monkeypatch):
    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_IP_LIMIT", "100")
    monkeypatch.setenv("BUDDIES_DEMO_IP_WINDOW_SEC", "3600")
    monkeypatch.setattr(demo_limits, "_MAX_IP_KEYS", 50)
    demo_limits._reset_for_tests()
    for i in range(200):                       # 200 distinct, all in-window
        demo_limits.check_ip(f"ip-{i}", now=1000.0 + i)
    assert len(demo_limits._HITS) <= 50        # oldest-evicted, never unbounded


def test_async_chat_once_gated_per_call_by_daily_cap(monkeypatch):
    import asyncio
    import types

    import chat

    monkeypatch.setenv("BUDDIES_DEMO_LIMITS", "1")
    monkeypatch.setenv("BUDDIES_DEMO_DAILY_CALL_CAP", "1")
    demo_limits._reset_for_tests()

    calls = {"n": 0}

    class _Completions:
        async def create(self, **kw):
            calls["n"] += 1
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content="ok"))])

    class _Chat:
        completions = _Completions()

    class _FakeClient:
        def __init__(self, **kw):
            pass
        chat = _Chat()

    monkeypatch.setattr(chat, "AsyncOpenAI", _FakeClient)
    cfg = types.SimpleNamespace(agent="Hawk", api_key="k", base_url="http://x/v1", model="m")

    # 1st call: under cap=1 -> counts + hits the API.
    out = asyncio.run(chat.async_chat_once(cfg, "hi", retry_on_empty=False))
    assert out == "ok" and calls["n"] == 1
    # 2nd call: over budget -> DemoBudgetError BEFORE any API call.
    import pytest
    with pytest.raises(chat.DemoBudgetError):
        asyncio.run(chat.async_chat_once(cfg, "hi", retry_on_empty=False))
    assert calls["n"] == 1   # the blocked call never reached the model
