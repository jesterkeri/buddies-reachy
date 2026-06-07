"""Shared pytest fixtures for the backend test suite.

#58 commit B — encrypted storage modules now require a wallet-derived
key in `wallet_key`'s cache before any read/write succeeds. To avoid
sprinkling `unlock(entity_id)` across every test, this autouse fixture
patches `wallet_key.get` to return a deterministic per-entity test key
for the duration of the test session.

Tests that EXPLICITLY want to exercise the locked path (MemoryLocked
must raise) should use the `lock_entity` fixture below, which removes
the patch for that test only.
"""

from __future__ import annotations

import hashlib
import os
import sys

import pytest


sys.path.insert(0, os.path.dirname(__file__))


def _deterministic_test_key(entity_id: str) -> bytes:
    """Same per (entity_id) across the test session so encrypt/decrypt
    round-trips cleanly."""
    return hashlib.sha256(f"test-key:{entity_id}".encode()).digest()


@pytest.fixture(autouse=True)
def _wallet_key_unlock_all_entities(request, monkeypatch):
    """Default state: every test sees `wallet_key.get(entity_id)`
    returning a deterministic test key. Storage modules behave exactly
    as before commit B.

    Tests that need the REAL cache semantics (e.g. test_wallet_key.py
    that asserts get raises MemoryLocked when no key is cached) opt out
    via `pytestmark = pytest.mark.no_unlock_patch` at module level OR
    `@pytest.mark.no_unlock_patch` per-test.
    """
    if request.node.get_closest_marker("no_unlock_patch"):
        return
    import wallet_key
    monkeypatch.setattr(wallet_key, "get", _deterministic_test_key)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "no_unlock_patch: disable the auto wallet_key.get monkeypatch "
        "for this test (used by wallet_key's own tests).",
    )
