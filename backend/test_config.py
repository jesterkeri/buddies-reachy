"""#88 Router migration tests — verify Router precedence, Direct SDK
fallback, and the error messages each path produces. Config resolution
is pure-env-driven so monkeypatching os.environ is enough."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import config


_VARS_TO_CLEAR = [
    "OG_ROUTER_KEY", "OG_ROUTER_BASE_URL",
    "OG_KEY", "OG_BASE_URL", "OG_MODEL",
    "OG_KEY_CHIEF", "OG_BASE_URL_CHIEF", "OG_MODEL_CHIEF",
    "OG_KEY_HAWK", "OG_BASE_URL_HAWK", "OG_MODEL_HAWK",
    "OG_KEY_RADAR", "OG_BASE_URL_RADAR", "OG_MODEL_RADAR",
    "OG_KEY_BOUNTY_HUNTER", "OG_BASE_URL_BOUNTY_HUNTER",
    "OG_MODEL_BOUNTY_HUNTER",
    "OG_KEY_BUDDY", "OG_BASE_URL_BUDDY", "OG_MODEL_BUDDY",
]


def _clear_env(monkeypatch):
    for var in _VARS_TO_CLEAR:
        monkeypatch.delenv(var, raising=False)


# --- Router mode ---

def test_router_mode_wins_when_both_router_vars_set(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_ROUTER_KEY", "router-key-123")
    monkeypatch.setenv("OG_ROUTER_BASE_URL", "https://router.example/v1")
    monkeypatch.setenv("OG_MODEL", "glm-5-fp8")
    # Direct SDK vars also set; Router must take precedence.
    monkeypatch.setenv("OG_KEY", "direct-key-DEPRECATED")
    monkeypatch.setenv("OG_BASE_URL", "https://direct.example/v1")

    cfg = config.load_model_config("Chief")
    assert cfg.api_key == "router-key-123"
    assert cfg.base_url == "https://router.example/v1"
    assert cfg.model == "glm-5-fp8"


def test_router_mode_with_per_agent_model_override(monkeypatch):
    """All agents share the Router key + url; only the model id varies."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_ROUTER_KEY", "router-key")
    monkeypatch.setenv("OG_ROUTER_BASE_URL", "https://router.example/v1")
    monkeypatch.setenv("OG_MODEL", "default-model")
    monkeypatch.setenv("OG_MODEL_HAWK", "glm-5-fp8")
    monkeypatch.setenv("OG_MODEL_CHIEF", "qwen3-instruct")

    hawk = config.load_model_config("Hawk")
    chief = config.load_model_config("Chief")
    radar = config.load_model_config("Radar")  # no per-agent override
    assert hawk.api_key == chief.api_key == radar.api_key == "router-key"
    assert hawk.model == "glm-5-fp8"
    assert chief.model == "qwen3-instruct"
    assert radar.model == "default-model"


def test_router_mode_missing_model_raises_helpful_error(monkeypatch):
    """Router is set but no model is resolvable for the agent — error
    must name the missing var so the operator can fix it."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_ROUTER_KEY", "router-key")
    monkeypatch.setenv("OG_ROUTER_BASE_URL", "https://router.example/v1")
    # No OG_MODEL or OG_MODEL_CHIEF.
    import pytest
    with pytest.raises(RuntimeError, match="Router mode"):
        config.load_model_config("Chief")


def test_router_partial_setup_falls_back_to_direct(monkeypatch):
    """Only OG_ROUTER_KEY set (no base URL) — treat as Router NOT
    configured, fall back to Direct SDK resolution."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_ROUTER_KEY", "router-key-orphan")
    # Direct SDK vars provide the actual config.
    monkeypatch.setenv("OG_KEY", "direct-key")
    monkeypatch.setenv("OG_BASE_URL", "https://direct.example/v1")
    monkeypatch.setenv("OG_MODEL", "glm-5-fp8")

    cfg = config.load_model_config("Hawk")
    assert cfg.api_key == "direct-key"
    assert cfg.base_url == "https://direct.example/v1"


# --- Direct SDK (legacy) mode ---

def test_direct_sdk_shared_default(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_KEY", "shared-key")
    monkeypatch.setenv("OG_BASE_URL", "https://shared.example/v1")
    monkeypatch.setenv("OG_MODEL", "glm-5-fp8")

    cfg = config.load_model_config("Hawk")
    assert cfg.api_key == "shared-key"
    assert cfg.base_url == "https://shared.example/v1"
    assert cfg.model == "glm-5-fp8"


def test_direct_sdk_per_agent_overrides_shared(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_KEY", "shared-key")
    monkeypatch.setenv("OG_BASE_URL", "https://shared.example/v1")
    monkeypatch.setenv("OG_MODEL", "glm-5-fp8")
    monkeypatch.setenv("OG_KEY_HAWK", "hawk-specific")
    monkeypatch.setenv("OG_BASE_URL_HAWK", "https://hawk.example/v1")
    monkeypatch.setenv("OG_MODEL_HAWK", "gpt-oss-120b")

    hawk = config.load_model_config("Hawk")
    chief = config.load_model_config("Chief")
    assert hawk.api_key == "hawk-specific"
    assert hawk.model == "gpt-oss-120b"
    assert chief.api_key == "shared-key"  # fell back


def test_router_mode_bounty_hunter_slug(monkeypatch):
    """Codex r1 NIT — verify the slug transform works under Router mode
    too. Production slug logic is shared, but explicit coverage prevents
    a future refactor from silently breaking the multi-word agent."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_ROUTER_KEY", "router-key")
    monkeypatch.setenv("OG_ROUTER_BASE_URL", "https://router.example/v1")
    monkeypatch.setenv("OG_MODEL_BOUNTY_HUNTER", "gpt-oss-120b")

    cfg = config.load_model_config("Bounty Hunter")
    assert cfg.api_key == "router-key"
    assert cfg.base_url == "https://router.example/v1"
    assert cfg.model == "gpt-oss-120b"


def test_direct_sdk_bounty_hunter_slug(monkeypatch):
    """'Bounty Hunter' uppercases to BOUNTY_HUNTER — verify the slug
    transform handles the space."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_KEY_BOUNTY_HUNTER", "bh-key")
    monkeypatch.setenv("OG_BASE_URL_BOUNTY_HUNTER", "https://bh.example/v1")
    monkeypatch.setenv("OG_MODEL_BOUNTY_HUNTER", "gpt-oss-120b")

    cfg = config.load_model_config("Bounty Hunter")
    assert cfg.api_key == "bh-key"
    assert cfg.model == "gpt-oss-120b"


# --- error messages ---

def test_missing_all_config_error_mentions_both_modes(monkeypatch):
    """The error message must hint at BOTH Router and Direct SDK so
    the operator knows which path to fill."""
    _clear_env(monkeypatch)
    import pytest
    with pytest.raises(RuntimeError) as exc_info:
        config.load_model_config("Chief")
    msg = str(exc_info.value)
    assert "OG_ROUTER_KEY" in msg
    assert "OG_ROUTER_BASE_URL" in msg
    assert "OG_KEY_CHIEF" in msg or "OG_*_CHIEF" in msg


def test_whitespace_in_env_is_trimmed(monkeypatch):
    """Vercel-style paste-newline guard. A trailing \\n in OG_ROUTER_KEY
    must NOT show up in the resolved config."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("OG_ROUTER_KEY", "  router-key-trimmed  \n")
    monkeypatch.setenv("OG_ROUTER_BASE_URL", " https://router.example/v1 ")
    monkeypatch.setenv("OG_MODEL", "glm-5-fp8")

    cfg = config.load_model_config("Hawk")
    assert cfg.api_key == "router-key-trimmed"
    assert cfg.base_url == "https://router.example/v1"
