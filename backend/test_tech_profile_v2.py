"""P2.4 v2 — cross-device CAS, tombstones, deterministic caps, migration.

The FakeStorage in `_p23_test_helpers.py` simulates the sidecar's CAS
contract: pointer + seq, StaleVersion / AmbiguousCommitError / PointerCorrupt
on demand. Storage-modules-always-raise (MemoryLocked / WrongKey) is covered
by test_memory_locked.py; v2 tests assume keys are cached.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile

os.environ.setdefault(
    "BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789"
)
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-p24v2-"))

sys.path.insert(0, os.path.dirname(__file__))

import pytest

from _p23_test_helpers import install_storage, unlock


def _snap(repo="owner/test", lang="TypeScript",
          deps=(("npm", "react", "18.0.0"),),
          services=()):
    return {
        "repoFullName": repo,
        "primaryLanguage": lang,
        "deps": [
            {"ecosystem": e, "name": n, "version": v} for e, n, v in deps
        ],
        "services": [{"name": s, "detectedVia": ""} for s in services],
        "scannedAt": 0,
    }


# ── compute_root_hash parity ──────────────────────────────────────────


def test_compute_root_hash_matches_sha256():
    """Pin the contract: storage_client.compute_root_hash MUST equal
    sha256(ciphertext).hexdigest() so AmbiguousCommitError disambiguation
    can compare against the sidecar's post-failure pointer.
    """
    import storage_client
    payload = b"\x01\x02\x03ciphertext"
    expected = hashlib.sha256(payload).hexdigest()
    assert storage_client.compute_root_hash(payload) == expected


# ── CAS exception types ───────────────────────────────────────────────


def test_storage_client_exception_hierarchy():
    """StaleVersion / AmbiguousCommitError / PointerCorrupt subclass
    StorageError so existing `except StorageError:` handlers still
    catch them. AmbiguousCommitError carries the candidate hash."""
    import storage_client
    assert issubclass(storage_client.StaleVersion, storage_client.StorageError)
    assert issubclass(storage_client.AmbiguousCommitError, storage_client.StorageError)
    assert issubclass(storage_client.PointerCorrupt, storage_client.StorageError)
    exc = storage_client.AmbiguousCommitError("abc123", "detail")
    assert exc.candidate_root_hash == "abc123"


# ── Schema migration v2 → v3 ──────────────────────────────────────────


def test_v2_to_v3_migration_adds_clear_epoch_and_tombstones():
    """A v2 envelope decrypts into a v3-shape profile in memory.
    Migration adds clear_epoch=0, _profile_cleared_at=None, tombstones={}.
    """
    import tech_profile
    v2 = {
        "schema_version": 2, "user_id": "alice", "updated_at": 123,
        "repos_seen": ["owner/repo"],
        "deps": {}, "services": {}, "languages": {},
    }
    result = tech_profile._normalize_profile_schema(v2, "alice")
    assert result is not None
    assert result["schema_version"] == 3
    assert result["clear_epoch"] == 0
    assert result["_profile_cleared_at"] is None
    assert result["tombstones"] == {}


def test_v2_to_v3_preserves_version_order_via_index_timestamps():
    """Legacy ["v1", "v2", "v3"] migrates to records with last_seen =
    updated_at + index so the deterministic cap's (last_seen desc, version
    asc) tie-break preserves observation order on overflow.
    """
    import tech_profile
    v2 = {
        "schema_version": 2, "user_id": "alice", "updated_at": 1000,
        "repos_seen": [],
        "deps": {
            "npm:react": {
                "ecosystem": "npm", "name": "react",
                "versions": ["16.0.0", "17.0.0", "18.0.0"],
                "sources": [],
            }
        },
        "services": {}, "languages": {},
    }
    result = tech_profile._normalize_profile_schema(v2, "alice")
    versions = result["deps"]["npm:react"]["versions"]
    assert versions == [
        {"version": "16.0.0", "last_seen": 1000},
        {"version": "17.0.0", "last_seen": 1001},
        {"version": "18.0.0", "last_seen": 1002},
    ]


# ── Deterministic caps ────────────────────────────────────────────────


def test_cap_sources_idempotent_under_reordering():
    """Same source set in two different append orders → same cap output.
    Sort key (last_seen desc, repo asc) is stable, so the bucket converges.
    """
    import tech_profile
    a = [
        {"repo": "a/foo", "last_seen": 10},
        {"repo": "b/bar", "last_seen": 20},
        {"repo": "c/baz", "last_seen": 20},
    ]
    b = list(reversed(a))
    out_a = tech_profile._cap_sources(list(a), 2)
    out_b = tech_profile._cap_sources(list(b), 2)
    assert out_a == out_b
    # Highest last_seen first; tie broken by repo asc → b/bar over c/baz.
    assert [s["repo"] for s in out_a] == ["b/bar", "c/baz"]


def test_cap_versions_orders_by_last_seen_then_version_asc():
    import tech_profile
    versions = [
        {"version": "1.0.0", "last_seen": 5},
        {"version": "1.0.1", "last_seen": 5},
        {"version": "1.0.2", "last_seen": 10},
    ]
    capped = tech_profile._cap_versions(list(versions), 2)
    assert capped == [
        {"version": "1.0.2", "last_seen": 10},
        {"version": "1.0.0", "last_seen": 5},
    ]


def test_cap_bucket_orders_by_max_source_recency():
    import tech_profile
    bucket = {
        "old": {"sources": [{"repo": "x", "last_seen": 1}]},
        "new": {"sources": [{"repo": "y", "last_seen": 99}]},
        "mid": {"sources": [{"repo": "z", "last_seen": 50}]},
    }
    capped = tech_profile._cap_bucket(bucket, 2)
    assert list(capped.keys()) == ["new", "mid"]


# ── Apply-snapshot tombstones ─────────────────────────────────────────


def test_apply_snapshot_profile_cleared_at_drops_stale_sources(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    profile = tech_profile._empty_profile("alice")
    profile["_profile_cleared_at"] = 100
    # Snapshot ts = 50 < 100 → all sources blocked.
    merged, stats = tech_profile._apply_snapshot(
        profile, _snap(deps=(("npm", "react", "18.0.0"),)), ts=50,
    )
    assert merged["deps"] == {}
    assert stats["tombstones_applied"] >= 1


def test_apply_snapshot_per_key_repo_tombstone_blocks_only_that_repo(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    profile = tech_profile._empty_profile("alice")
    profile["tombstones"] = {
        "deps": {
            "npm:react": {"all": None, "by_repo": {"owner/foo": 999}},
        }
    }
    # Same key+repo, last_seen < tombstone → drop.
    merged, _ = tech_profile._apply_snapshot(
        profile, _snap(repo="owner/foo"), ts=500,
    )
    assert "npm:react" not in merged["deps"]
    # Same key but DIFFERENT repo → not blocked.
    merged2, _ = tech_profile._apply_snapshot(
        profile, _snap(repo="owner/bar"), ts=500,
    )
    assert "npm:react" in merged2["deps"]


def test_apply_snapshot_all_key_tombstone_blocks_all_repos(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    profile = tech_profile._empty_profile("alice")
    profile["tombstones"] = {
        "deps": {"npm:react": {"all": 999, "by_repo": {}}}
    }
    merged, _ = tech_profile._apply_snapshot(
        profile, _snap(repo="owner/foo"), ts=500,
    )
    assert "npm:react" not in merged["deps"]


def test_apply_snapshot_resurrection_clears_tombstone(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    profile = tech_profile._empty_profile("alice")
    profile["tombstones"] = {
        "deps": {"npm:react": {"all": None, "by_repo": {"owner/foo": 100}}},
    }
    # ts > tombstone → accepted AND tombstone cleared.
    merged, _ = tech_profile._apply_snapshot(
        profile, _snap(repo="owner/foo"), ts=500,
    )
    assert "npm:react" in merged["deps"]
    assert merged["tombstones"].get("deps", {}).get("npm:react") is None


# ── CAS retry on StaleVersion ─────────────────────────────────────────


def test_update_from_repo_retries_on_stale_version(monkeypatch):
    fake = install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    fake.force_stale_on_next = True
    result = tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    # Result indicates successful commit after the forced retry.
    assert result["status"] == "updated"
    assert result["deps_accepted"] == 1


def test_update_from_repo_exhausts_retries_to_commit_conflict(monkeypatch):
    fake = install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    real_cas_put = fake.cas_put

    def always_stale(*args, **kwargs):
        import storage_client
        raise storage_client.StaleVersion(None)

    monkeypatch.setattr("storage_client.cas_put", always_stale)
    with pytest.raises(tech_profile.CommitConflict):
        tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)


# ── SnapshotPreClear contract ─────────────────────────────────────────


def test_update_from_repo_rejects_pre_clear_snapshot(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    # Seed a profile at clear_epoch=2.
    tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    tech_profile.clear_profile("alice")
    tech_profile.clear_profile("alice")
    # Profile is now at epoch >= 2.
    with pytest.raises(tech_profile.SnapshotPreClear) as info:
        tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    assert info.value.current_clear_epoch >= 2


def test_update_from_repo_accepts_cold_path_snapshot(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    # No prior profile, no clear → cold path with epoch=0 accepted.
    result = tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    assert result["status"] == "updated"
    assert result["clear_epoch"] == 0


# ── clear_profile semantics ───────────────────────────────────────────


def test_clear_profile_bumps_clear_epoch_and_writes_horizon(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    result = tech_profile.clear_profile("alice")
    assert result["clear_epoch"] == 1
    profile, _ = tech_profile.read_profile_with_root_hash("alice")
    assert profile is not None
    assert profile["clear_epoch"] == 1
    assert profile["_profile_cleared_at"] is not None
    # Buckets empty after clear (tombstone envelope = empty profile).
    assert profile["deps"] == {}


def test_clear_profile_on_empty_starts_at_epoch_one(monkeypatch):
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    # No prior profile.
    result = tech_profile.clear_profile("alice")
    assert result["clear_epoch"] == 1


def test_clear_profile_fails_closed_on_storage_error(monkeypatch):
    """Codex r1 MAJOR regression — read failing must NOT fall through to
    old-root delete / audit wipe before the tombstone envelope commits.
    Re-raised as CommitConflict so callers know to retry."""
    fake = install_storage(monkeypatch)
    unlock("alice")
    import storage_client
    import tech_profile

    # Seed a profile so there's something to delete + an audit file to
    # wipe — proves the fail-closed path doesn't touch them.
    tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    blobs_before = dict(fake.blobs)
    items_before = list(fake.items)
    audit_path = tech_profile._index_path("alice")
    audit_existed_before = audit_path.exists()

    def raise_storage_error(_logical_key):
        raise storage_client.StorageError("simulated read failure")

    monkeypatch.setattr(storage_client, "get_current", raise_storage_error)
    with pytest.raises(tech_profile.CommitConflict):
        tech_profile.clear_profile("alice")

    # Storage state is unchanged — no deletes occurred.
    assert fake.blobs == blobs_before
    assert fake.items == items_before
    # Audit log not wiped.
    assert audit_path.exists() == audit_existed_before


# ── AmbiguousCommitError disambiguation ───────────────────────────────


def test_update_from_repo_resolves_ambiguous_commit_as_success(monkeypatch):
    """When the sidecar reports ambiguous_commit but the pointer DID
    actually commit (FakeStorage commits before raising), the post-read
    sees the candidate hash → caller treats as success."""
    fake = install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    fake.force_ambiguous_on_next = True
    result = tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    assert result["status"] == "updated"


# ── GET response shape regression ─────────────────────────────────────


def test_get_tech_profile_response_includes_clear_epoch(monkeypatch):
    """The GET /api/tech-profile contract: existing `summary` keys are
    preserved; `clear_epoch` is a NEW sibling. DevInfo callers reading
    `summary.*` continue to work."""
    install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    tech_profile.update_from_repo("alice", _snap(), observed_clear_epoch=0)
    profile = tech_profile.read_profile("alice")
    summary = tech_profile.affinity_summary(profile)
    # Pre-existing keys still present.
    assert "deps" in summary
    assert "services" in summary
    assert "languages" in summary
    # clear_epoch readable from the profile.
    assert profile["clear_epoch"] == 0


# ── read_profile no-write-back ────────────────────────────────────────


def test_read_profile_does_not_write_back_migrated_v3(monkeypatch):
    """A v2 envelope decrypts to v3 in memory. read_profile must NOT
    commit the migrated shape — only update / clear can write."""
    fake = install_storage(monkeypatch)
    unlock("alice")
    import tech_profile

    # Manually seed a v2 envelope at the storage layer.
    from crypto_helpers import encrypt as _enc
    import wallet_key
    v2 = {
        "schema_version": 2, "user_id": "alice", "updated_at": 5,
        "repos_seen": [], "deps": {}, "services": {}, "languages": {},
    }
    import json
    ct = _enc(
        json.dumps(v2).encode(),
        key=wallet_key.get("alice"),
        aad=tech_profile._aad_profile("alice"),
    )
    rh = fake.put(
        ct, logical_key=tech_profile._logical_key("alice"),
        content_type="application/octet-stream",
    )
    fake.pointers[tech_profile._logical_key("alice")] = rh

    pointers_before = dict(fake.pointers)
    profile = tech_profile.read_profile("alice")
    pointers_after = dict(fake.pointers)
    assert profile is not None
    assert profile["schema_version"] == 3  # migrated in memory
    # read_profile must not have moved the pointer.
    assert pointers_after == pointers_before
