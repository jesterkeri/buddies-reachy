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
