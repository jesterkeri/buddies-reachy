"""#58 commit B — MemoryLocked contract tests.

Every storage module must raise `MemoryLocked` when `wallet_key.get()`
has no cached key for the entity. This is the storage-modules-always-
raise invariant from the r4 plan; UI/presentation/scheduler layers
catch at their own boundary.

Also verifies the 412 contract end-to-end via TestClient against
/tasks GET, the resolved-wallet branch of the MemoryLocked handler,
and the explicit `tech_profile_block` presentation-degradation rule.
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-locked-"))

sys.path.insert(0, os.path.dirname(__file__))

import hashlib

import pytest
from fastapi.testclient import TestClient

from _p23_test_helpers import install_storage
from encryption_errors import MemoryLocked


# This module deliberately exercises the LOCKED path, so the conftest
# autouse unlock must be disabled.
pytestmark = pytest.mark.no_unlock_patch


def _det_key(entity_id: str) -> bytes:
    return hashlib.sha256(f"test-key:{entity_id}".encode()).digest()


# ──────────────────────────────────────────────────────────────────────
# Storage modules ALWAYS raise MemoryLocked when uncached
# ──────────────────────────────────────────────────────────────────────


def test_tasks_read_raises_memory_locked_when_uncached(monkeypatch):
    install_storage(monkeypatch)
    import tasks as task_store
    import wallet_key
    wallet_key.clear_all()
    # Seed a row encrypted under a stand-in key, then clear cache so
    # the next read finds the blob but no key to decrypt.
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    task_store.write_tasks("alice", [{
        "id": "task-1", "title": "x", "status": "todo",
        "priority": "P1", "createdBy": "user",
        "createdAt": 1, "updatedAt": 1,
        "workOutput": [], "discussion": [], "statusHistory": [],
    }])
    wallet_key.clear("alice")
    with pytest.raises(MemoryLocked):
        task_store.read_tasks("alice")


def test_alerts_read_raises_memory_locked_when_uncached(monkeypatch):
    install_storage(monkeypatch)
    import alerts
    import wallet_key
    wallet_key.clear_all()
    # Pre-populate so read finds a row. An empty envelope is hash-
    # equal to the "no data" envelope, so commit_locked is a no-op.
    # Force a real write by including a sentinel alert.
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    envelope = alerts._empty("alice")
    envelope["alerts"] = [{
        "id": "seed", "fingerprint": "seed",
        "osv_primary_id": "GHSA-seed",
        "aliases": [], "ecosystem": "npm", "dep_name": "x",
        "status": "active", "source_status": "available",
        "severity": "high", "detected_at_ms": 1, "updated_at_ms": 1,
        "acked": False, "dismissed": False,
        "affected_instances": [{
            "version": "1.0", "repo_full_names": [],
            "last_seen_ms": 1, "stale": False,
            "severity_per_instance": "high",
        }],
        "source_url": "x", "raw_evidence": {},
        "evidence_revisions": [], "merge_provenance": [],
        "redirected_from": [],
    }]
    alerts.commit_locked("alice", envelope, "seed")
    wallet_key.clear("alice")
    with pytest.raises(MemoryLocked):
        alerts.read("alice")


def test_tech_profile_read_raises_memory_locked_when_uncached(monkeypatch):
    install_storage(monkeypatch)
    import tech_profile
    import wallet_key
    wallet_key.clear_all()
    # Seed.
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    with tech_profile._profile_lock:
        tech_profile._write_profile("alice", {
            "schema_version": tech_profile.SCHEMA_VERSION,
            "user_id": "alice", "updated_at": 0, "repos_seen": [],
            "deps": {}, "services": {}, "languages": {},
        })
    wallet_key.clear("alice")
    with pytest.raises(MemoryLocked):
        tech_profile.read_profile("alice")


def test_watch_subscriptions_read_raises_memory_locked_when_uncached(
        monkeypatch):
    install_storage(monkeypatch)
    import watch_subscriptions as ws
    import wallet_key
    wallet_key.clear_all()
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    ws.write_opt_in("alice", fingerprint=ws.identity_fingerprint([]),
                     private_opt_ins=[])
    wallet_key.clear("alice")
    with pytest.raises(MemoryLocked):
        ws.read("alice")


def test_watch_checkpoint_read_raises_memory_locked_when_uncached(
        monkeypatch, tmp_path):
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    import importlib
    import memory as memory_mod
    importlib.reload(memory_mod)
    import watch_checkpoint
    importlib.reload(watch_checkpoint)
    import wallet_key
    wallet_key.clear_all()
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    watch_checkpoint.write_locked("alice", {"fp": 1})
    wallet_key.clear("alice")
    with pytest.raises(MemoryLocked):
        watch_checkpoint.read("alice")


def test_pending_log_append_raises_memory_locked_when_uncached(
        monkeypatch, tmp_path):
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    import importlib
    import pending_log
    importlib.reload(pending_log)
    import wallet_key
    wallet_key.clear_all()
    with pytest.raises(MemoryLocked):
        pending_log.append("sess-1", "alice", "chat", {"x": 1})


def test_pending_log_boot_replay_marks_locked(monkeypatch, tmp_path):
    """r3 MINOR-3 — the boot orphan-recovery path must record locked
    orphans without dropping them, so a later unlock can replay."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    import importlib
    import pending_log
    importlib.reload(pending_log)
    import summarizer
    importlib.reload(summarizer)
    import wallet_key
    wallet_key.clear_all()
    # Write an event while unlocked, then lock and call recover.
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    pending_log.append("sess-orphan", "alice", "lifecycle",
                        {"event": "start", "user_id": "alice",
                         "started_at": 1})
    wallet_key.clear("alice")
    result = summarizer.recover_orphans()
    orphans = result["orphans"]
    assert len(orphans) == 1
    o = orphans[0]
    assert o["session_id"] == "sess-orphan"
    assert o["user_id"] == "alice"
    assert o["locked"] is True


# ──────────────────────────────────────────────────────────────────────
# Presentation-layer distinction: tech_profile_block degrades; read_profile raises
# ──────────────────────────────────────────────────────────────────────


def test_tech_profile_block_degrades_on_lock_when_read_profile_raises(
        monkeypatch):
    """The agent prompt must STILL render when the user is locked —
    the block helper catches MemoryLocked and returns '' so the agent
    just sees no tech profile context this turn."""
    install_storage(monkeypatch)
    import tech_profile
    import wallet_key
    wallet_key.clear_all()
    # Seed a profile, then lock.
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    with tech_profile._profile_lock:
        tech_profile._write_profile("alice", {
            "schema_version": tech_profile.SCHEMA_VERSION,
            "user_id": "alice", "updated_at": 0, "repos_seen": ["o/r"],
            "deps": {}, "services": {}, "languages": {},
        })
    wallet_key.clear("alice")
    # read_profile must raise.
    with pytest.raises(MemoryLocked):
        tech_profile.read_profile("alice")
    # tech_profile_block must NOT raise — it catches and degrades.
    assert tech_profile.tech_profile_block("alice") == ""


# ──────────────────────────────────────────────────────────────────────
# 412 contract end-to-end (resolved wallet)
# ──────────────────────────────────────────────────────────────────────


def test_pending_log_read_propagates_wrong_key(monkeypatch, tmp_path):
    """Codex r1 MAJOR — broad except used to swallow WrongKey, so
    finalize_session would see empty content and DELETE the pending log
    — losing an undecryptable session forever."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    import importlib
    import pending_log
    importlib.reload(pending_log)
    import wallet_key
    from encryption_errors import WrongKey
    wallet_key.clear_all()
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    pending_log.append("sess-wk", "alice", "chat", {"x": 1})
    # Swap the cached key to a DIFFERENT one — decrypt now fails.
    wallet_key.clear("alice")
    wallet_key.cache_key("alice", hashlib.sha256(b"different-key").digest(),
                          now_ms=0)
    with pytest.raises(WrongKey):
        pending_log.read("sess-wk", "alice")


def test_recover_orphans_flags_wrong_key_separately(monkeypatch, tmp_path):
    """A wrong-key orphan must be marked wrong_key=True (NOT
    locked=True) so the boot loop refuses to finalize it."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    import importlib
    import pending_log
    importlib.reload(pending_log)
    import summarizer
    importlib.reload(summarizer)
    import wallet_key
    wallet_key.clear_all()
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    pending_log.append("sess-wk", "alice", "lifecycle",
                        {"event": "start", "user_id": "alice"})
    # Replace key with a different one.
    wallet_key.cache_key("alice", hashlib.sha256(b"x").digest(), now_ms=0)
    orphans = summarizer.recover_orphans()["orphans"]
    assert len(orphans) == 1
    o = orphans[0]
    assert o["wrong_key"] is True
    assert o["locked"] is False


def test_session_summaries_propagates_memory_locked(monkeypatch):
    """Codex r1 MAJOR — session_summaries used to convert MemoryLocked
    into an empty list, so /api/memory/sessions returned empty memory
    when the user just hadn't unlocked. Must raise so the API maps
    to 412."""
    install_storage(monkeypatch)
    import summarizer
    import wallet_key
    from encryption_errors import MemoryLocked
    wallet_key.clear_all()
    # write_session writes encrypted; needs key.
    import memory as memory_mod
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    memory_mod.write_session(
        "sess-locked", "alice", "# md content\n",
        started_at=1, ended_at=2)
    wallet_key.clear("alice")
    with pytest.raises(MemoryLocked):
        summarizer.session_summaries("alice")


def test_memory_context_block_degrades_on_lock(monkeypatch):
    """Presentation-layer helper for the agent prompt: locked → "" so
    the agent answers without memory context instead of 500ing."""
    install_storage(monkeypatch)
    import summarizer
    import memory as memory_mod
    import wallet_key
    wallet_key.clear_all()
    wallet_key.cache_key("alice", _det_key("alice"), now_ms=0)
    memory_mod.write_session(
        "sess-locked-2", "alice", "# md\n",
        started_at=1, ended_at=2)
    wallet_key.clear("alice")
    # Must NOT raise — should degrade to empty.
    assert summarizer.memory_context_block("alice") == ""


def test_wrong_key_returns_409_through_tasks_endpoint(monkeypatch):
    """End-to-end: seed a /tasks blob under one key, swap the cache
    to a different key, GET /tasks must return 409 (NOT 500) with
    code WRONG_KEY — proving the handler is registered on config_app
    and the storage path propagates WrongKey instead of swallowing
    it as a generic 500."""
    install_storage(monkeypatch)
    import api
    import auth
    import tasks as task_store
    import wallet_key
    wallet_key.clear_all()
    wallet = "0x" + "e" * 40
    entity_id = "ent-wk-1"
    conn = auth.get_conn()
    import time
    now_ms = int(time.time() * 1000)
    with auth.write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO users("
            "wallet, entity_id, created_at_ms, last_login_at_ms, "
            "migration_kind, is_owner) VALUES (?,?,?,?,?,1)",
            (wallet, entity_id, now_ms, now_ms, "fresh"))
    # Seed under key_A.
    wallet_key.cache_key(entity_id, _det_key(entity_id), now_ms=0)
    task_store.write_tasks(entity_id, [{
        "id": "task-wk", "title": "x", "status": "todo",
        "priority": "P1", "createdBy": "user",
        "createdAt": 1, "updatedAt": 1,
        "workOutput": [], "discussion": [], "statusHistory": [],
    }])
    # Swap to key_B — decrypt under key_B fails AES-GCM tag.
    wallet_key.cache_key(
        entity_id, hashlib.sha256(b"different-wallet-key").digest(),
        now_ms=0)
    token = auth.mint_user_token(wallet, entity_id, api._auth_cfg())
    client = TestClient(api.config_app)
    res = client.get("/tasks",
                     cookies={auth.AUTH_COOKIE_NAME: token})
    assert res.status_code == 409, res.text
    assert res.json()["code"] == "WRONG_KEY"
    with auth.write_transaction(conn):
        conn.execute("DELETE FROM users WHERE wallet=?", (wallet,))


def test_delete_session_propagates_412_when_locked(monkeypatch):
    """Codex r2 MAJOR — DELETE /api/sessions/{sid} used to catch
    Exception broadly and emit 500. Must let MemoryLocked through to
    the registered handler (412)."""
    install_storage(monkeypatch)
    import api
    import auth
    import wallet_key
    wallet_key.clear_all()
    wallet = "0x" + "a" * 40
    entity_id = "ent-del-sess"
    conn = auth.get_conn()
    import time
    now_ms = int(time.time() * 1000)
    with auth.write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO users("
            "wallet, entity_id, created_at_ms, last_login_at_ms, "
            "migration_kind, is_owner) VALUES (?,?,?,?,?,1)",
            (wallet, entity_id, now_ms, now_ms, "fresh"))
    token = auth.mint_user_token(wallet, entity_id, api._auth_cfg())
    client = TestClient(api.core_app)
    # No key cached — delete_session calls _load_tombstone_session_ids
    # → _read_all → wallet_key.get(entity_id) → MemoryLocked.
    res = client.delete(
        f"/api/sessions/sess-x?user_id={entity_id}",
        cookies={auth.AUTH_COOKIE_NAME: token},
        headers={"Origin": "http://localhost:5173",
                 "X-Buddies-CSRF": "1"})
    assert res.status_code == 412, res.text
    assert res.json()["code"] == "MEMORY_LOCKED"
    with auth.write_transaction(conn):
        conn.execute("DELETE FROM users WHERE wallet=?", (wallet,))


def test_tech_profile_update_propagates_412_when_locked(monkeypatch):
    """Codex r2 MAJOR — /api/tech-profile/update used to swallow
    MemoryLocked into 500. Must let it through to 412."""
    install_storage(monkeypatch)
    import api
    import auth
    import wallet_key
    wallet_key.clear_all()
    wallet = "0x" + "b" * 40
    entity_id = "ent-tp-update"
    conn = auth.get_conn()
    import time
    now_ms = int(time.time() * 1000)
    with auth.write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO users("
            "wallet, entity_id, created_at_ms, last_login_at_ms, "
            "migration_kind, is_owner) VALUES (?,?,?,?,?,1)",
            (wallet, entity_id, now_ms, now_ms, "fresh"))
    token = auth.mint_user_token(wallet, entity_id, api._auth_cfg())
    client = TestClient(api.core_app)
    snapshot = {"repoFullName": "owner/test", "deps": [
        {"ecosystem": "npm", "name": "react", "version": "16.0.0"}]}
    res = client.post(
        "/api/tech-profile/update",
        json={"user_id": entity_id, "snapshot": snapshot},
        cookies={auth.AUTH_COOKIE_NAME: token},
        headers={"Origin": "http://localhost:5173",
                 "X-Buddies-CSRF": "1"})
    assert res.status_code == 412, res.text
    assert res.json()["code"] == "MEMORY_LOCKED"
    with auth.write_transaction(conn):
        conn.execute("DELETE FROM users WHERE wallet=?", (wallet,))


def test_412_unlock_message_resolves_wallet_via_users_table(monkeypatch):
    """The handler looks up the wallet from auth.users when the
    storage layer raises MemoryLocked(entity_id). The response body
    must carry the canonical unlock_message bytes."""
    install_storage(monkeypatch)
    import api
    import auth
    import tasks as task_store
    import wallet_key
    wallet_key.clear_all()
    # Bind a user so lookup_wallet_by_entity returns a wallet.
    wallet = "0x" + "f" * 40
    entity_id = "ent-locked-1"
    conn = auth.get_conn()
    import time
    now_ms = int(time.time() * 1000)
    with auth.write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO users("
            "wallet, entity_id, created_at_ms, last_login_at_ms, "
            "migration_kind, is_owner) VALUES (?,?,?,?,?,1)",
            (wallet, entity_id, now_ms, now_ms, "fresh"))
    # Seed a task while unlocked so GET /tasks has something to
    # decrypt; then lock to trigger the 412 path.
    wallet_key.cache_key(entity_id, _det_key(entity_id), now_ms=0)
    task_store.write_tasks(entity_id, [{
        "id": "task-1", "title": "x", "status": "todo",
        "priority": "P1", "createdBy": "user",
        "createdAt": 1, "updatedAt": 1,
        "workOutput": [], "discussion": [], "statusHistory": [],
    }])
    wallet_key.clear(entity_id)
    # Mint a user cookie pointing at that entity, then request /tasks.
    token = auth.mint_user_token(wallet, entity_id, api._auth_cfg())
    # /tasks is on config_app per Pillar ④. config_app must have the
    # same handler registered (asserted by this test).
    client = TestClient(api.config_app)
    res = client.get("/tasks", cookies={auth.AUTH_COOKIE_NAME: token})
    assert res.status_code == 412, res.text
    body = res.json()
    assert body["code"] == "MEMORY_LOCKED"
    assert body["wallet"] == wallet.lower()
    assert "App: Buddies-on-Reachy" in body["unlock_message"]
    assert wallet.lower() in body["unlock_message"]
    # Cleanup.
    with auth.write_transaction(conn):
        conn.execute("DELETE FROM users WHERE wallet=?", (wallet,))
