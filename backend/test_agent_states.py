"""#106 — /api/buddies/states carries real last-call health per agent.

The sidebar badge used to be hardcoded all-available (frontend patch 2):
Hawk wore a green badge while its provider 404'd live. The endpoint now
enriches each agent with the outcome of its most recent receipt — green
needs proof, red carries the reason, no receipt means "unproven this
session".
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault(
    "BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-states-"))

sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient

import api
import auth
import receipts


def _client() -> TestClient:
    client = TestClient(api.core_app)
    client.cookies.set(
        auth.AUTH_COOKIE_NAME,
        auth.mint_user_token(
            "0x1111111111111111111111111111111111111111", "alice",
            api._auth_cfg()),
    )
    return client


def _states(client) -> dict:
    body = client.get("/api/buddies/states").json()
    return {row["agentName"]: row for row in body["data"]}


def test_ok_receipt_surfaces_as_health(monkeypatch):
    receipts.record("Hawk", "deepseek-v4-pro", "ok", 1234, "chat")
    rows = _states(_client())
    health = rows["Hawk"]["health"]
    assert health["status"] == "ok"
    assert health["model"] == "deepseek-v4-pro"
    assert health["kind"] == "chat"
    assert health["at"] > 0


def test_error_receipt_carries_reason(monkeypatch):
    receipts.record("Radar", "fake-model", "error", 0, "chat",
                    reason="HTTP 404 — 404 page not found")
    rows = _states(_client())
    health = rows["Radar"]["health"]
    assert health["status"] == "error"
    assert "404" in health["reason"]


def test_reason_is_truncated():
    receipts.record("Chief", "m", "error", 0, "chat", reason="x" * 500)
    last = receipts.last_by_agent()["Chief"]
    assert len(last["reason"]) == 120


def test_last_call_wins(monkeypatch):
    receipts.record("Buddy", "m1", "error", 0, "chat", reason="boom")
    receipts.record("Buddy", "m2", "ok", 9, "chat")
    rows = _states(_client())
    assert rows["Buddy"]["health"]["status"] == "ok"
    assert rows["Buddy"]["health"]["model"] == "m2"


def test_health_survives_ring_eviction():
    """The per-agent map is deliberately separate from the capped RECEIPTS
    ring: 200+ later calls by other agents must not erase an agent's last
    known health."""
    receipts.record("Bounty Hunter", "m-bh", "ok", 5, "chat")
    for _ in range(receipts._MAX + 10):
        receipts.record("Chief", "m-chief", "ok", 1, "trigger")
    assert all(r["agent"] == "Chief" for r in receipts.recent(receipts._MAX))
    last = receipts.last_by_agent()
    assert last["Bounty Hunter"]["model"] == "m-bh"


def test_all_agents_present_with_health_field(monkeypatch):
    """Every canonical agent appears; the field exists even when null
    (the frontend distinguishes 'unproven' from 'missing')."""
    rows = _states(_client())
    for name in api.AGENT_NAMES:
        assert name in rows
        assert "health" in rows[name]
