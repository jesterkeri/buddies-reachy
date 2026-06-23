"""#109 — receipts.health_ping lights the #106 activity badge from background
work WITHOUT touching the 0G LEDGER, and NEVER clears a real inference error.

The two load-bearing invariants (now per-entity — multi-tenant isolation):
  1. health_ping updates _LAST_BY_AGENT[entity] only; the per-entity RECEIPTS
     ledger stays inference-only. A background HTTP scan is not a 0G model call.
  2. health_ping is a NO-OP on an outstanding inference `error` — only a real
     record(..., "ok", ...) clears a red badge (#106 ERROR-never-decays).
Plus: one entity's ledger/badges never bleed into another's.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import receipts

ENT = "ent-test"
ENT_B = "ent-other"


def _reset():
    with receipts._LOCK:
        receipts._RECEIPTS.clear()
        receipts._LAST_BY_AGENT.clear()
        receipts._LAST_TOUCH.clear()


def test_health_ping_lights_badge_but_not_ledger():
    _reset()
    receipts.health_ping(ENT, "Radar", kind="watch", activity="osv", detail="3 advisories")
    last = receipts.last_by_agent(ENT)
    assert last["Radar"]["status"] == "ok"
    assert last["Radar"]["activity"] == "osv"
    assert "model" not in last["Radar"]  # background work is not a model call
    # THE separation invariant: the ledger did not grow.
    assert receipts.recent(ENT) == []


def test_record_still_writes_ledger():
    _reset()
    receipts.record(ENT, "Hawk", "deepseek-v4-pro", "ok", 1200, "chat")
    assert len(receipts.recent(ENT)) == 1
    assert receipts.last_by_agent(ENT)["Hawk"]["model"] == "deepseek-v4-pro"


def test_health_ping_does_not_clear_inference_error():
    _reset()
    receipts.record(ENT, "Bounty Hunter", "qwen", "error", 50, "chat", reason="boom")
    # A successful background scan must NOT flip the red badge green.
    receipts.health_ping(ENT, "Bounty Hunter", kind="bounty-scan", activity="devpost")
    last = receipts.last_by_agent(ENT)["Bounty Hunter"]
    assert last["status"] == "error"
    assert last["reason"] == "boom"
    # Only a real inference success clears it.
    receipts.record(ENT, "Bounty Hunter", "qwen", "ok", 800, "chat")
    assert receipts.last_by_agent(ENT)["Bounty Hunter"]["status"] == "ok"


def test_health_ping_may_overwrite_a_prior_green():
    _reset()
    receipts.record(ENT, "Radar", "glm", "ok", 900, "chat")  # real inference green
    receipts.health_ping(ENT, "Radar", kind="watch", activity="osv", detail="later")
    last = receipts.last_by_agent(ENT)["Radar"]
    assert last["status"] == "ok"
    assert last.get("activity") == "osv"  # background activity overwrote a green
    # The record() is in the ledger; the ping is not.
    assert len(receipts.recent(ENT)) == 1


def test_per_entity_isolation():
    """One visitor's ledger + badges never appear in another's."""
    _reset()
    receipts.record(ENT, "Hawk", "deepseek-v4-pro", "ok", 100, "chat")
    receipts.health_ping(ENT, "Radar", kind="watch", activity="osv")
    # ENT_B has done nothing -> empty ledger, no badges.
    assert receipts.recent(ENT_B) == []
    assert receipts.last_by_agent(ENT_B) == {}
    # ENT's data is intact + unaffected by reading ENT_B.
    assert len(receipts.recent(ENT)) == 1
    assert "Radar" in receipts.last_by_agent(ENT)
    assert "Hawk" in receipts.last_by_agent(ENT)
