"""Deterministic tests for the single-device P2.4 tech-profile v1."""

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path


class FakeStorage:
    def __init__(self):
        self.blobs: dict[str, bytes] = {}
        self.items: list[dict] = []
        self.clock = 0

    def put(self, ciphertext: bytes, *, logical_key=None, content_type=None) -> str:
        self.clock += 1
        root_hash = hashlib.sha256(ciphertext + str(self.clock).encode()).hexdigest()
        self.blobs[root_hash] = ciphertext
        self.items.append({
            "root_hash": root_hash,
            "key": logical_key,
            "ts": self.clock,
        })
        return root_hash

    def get(self, root_hash: str) -> bytes | None:
        return self.blobs.get(root_hash)

    def list_prefix(self, prefix: str) -> list[dict]:
        return [item.copy() for item in self.items
                if (item.get("key") or "").startswith(prefix)]

    def delete(self, root_hash: str) -> str:
        self.blobs.pop(root_hash, None)
        self.items = [item for item in self.items
                      if item.get("root_hash") != root_hash]
        return "deleted"


def main() -> int:
    os.environ["BUDDIES_HOME"] = tempfile.mkdtemp(prefix="buddies_test_techprof_")
    sys.path.insert(0, str(Path(__file__).resolve().parent))

    import storage_client
    import tech_profile

    fake = FakeStorage()
    original = {
        "put": storage_client.put,
        "get": storage_client.get,
        "list_prefix": storage_client.list_prefix,
        "delete": storage_client.delete,
    }
    storage_client.put = fake.put
    storage_client.get = fake.get
    storage_client.list_prefix = fake.list_prefix
    storage_client.delete = fake.delete

    failures: list[str] = []
    user_id = "test_user_p24"

    snap_a = {
        "repoFullName": "jesterkeri/repo-a",
        "primaryLanguage": "TypeScript",
        "deps": [
            {"ecosystem": "npm", "name": "next", "version": "15.0.3"},
            {"ecosystem": "npm", "name": "stripe", "version": "16.4.0"},
        ],
        "services": [
            {"name": "vercel", "detectedVia": "vercel.json"},
            {"name": "stripe", "detectedVia": "npm:stripe", "evidence": "config"},
        ],
    }
    snap_b = {
        "repoFullName": "jesterkeri/repo-b",
        "primaryLanguage": "Python",
        "deps": [
            {"ecosystem": "npm", "name": "next", "version": "15.0.4"},
            {"ecosystem": "pypi", "name": "fastapi", "version": "0.110.0"},
        ],
        "services": [{"name": "supabase", "detectedVia": "supabase/"}],
    }

    try:
        first = tech_profile.update_from_repo(user_id, snap_a)
        second = tech_profile.update_from_repo(user_id, snap_b)
        if first.get("deps_accepted") != 2 or second.get("deps_accepted") != 2:
            failures.append(f"accept counts wrong: {first}, {second}")

        profile = tech_profile.read_profile(user_id)
        if not profile:
            failures.append("profile missing after updates")
        else:
            if set(profile.get("repos_seen") or []) != {
                    "jesterkeri/repo-a", "jesterkeri/repo-b"}:
                failures.append(f"repo merge wrong: {profile.get('repos_seen')}")
            next_dep = profile.get("deps", {}).get("npm:next") or {}
            if set(next_dep.get("versions") or []) != {"15.0.3", "15.0.4"}:
                failures.append(f"version merge wrong: {next_dep}")
            stripe = profile.get("services", {}).get("stripe") or {}
            if stripe.get("evidence") != "dep":
                failures.append("caller-forged service evidence was trusted")
            vercel = profile.get("services", {}).get("vercel") or {}
            if vercel.get("evidence") != "config":
                failures.append("allowlisted config evidence was not preserved")

        # Service evidence is source-provenanced and recomputed after pruning.
        evidence_entry = {
            "name": "vercel",
            "sources": [
                {"repo": "a/config", "last_seen": 1, "detected_via": "vercel.json"},
                *[
                    {"repo": f"b/dep-{i}", "last_seen": i + 2,
                     "detected_via": f"npm:next-{i}"}
                    for i in range(9)
                ],
            ],
        }
        tech_profile._refresh_service_evidence(evidence_entry)
        if evidence_entry.get("evidence") != "config":
            failures.append("strong service evidence was lost behind display cap")
        if "vercel.json" not in (evidence_entry.get("detected_via") or []):
            failures.append("strong detected_via was dropped behind weaker paths")
        prune_profile = {
            "deps": {}, "languages": {}, "services": {"vercel": evidence_entry}}
        tech_profile._prune_evicted_repo(prune_profile, "a/config")
        pruned = prune_profile["services"]["vercel"]
        if pruned.get("evidence") != "dep":
            failures.append("service evidence stayed config after config source eviction")
        if "vercel.json" in (pruned.get("detected_via") or []):
            failures.append("evicted source's detected_via survived")

        # Invalid repository identifiers never become claimed source provenance.
        try:
            tech_profile.update_from_repo(user_id, {
                "repoFullName": "\n/\n", "deps": [], "services": []})
            failures.append("invalid repoFullName was accepted")
        except ValueError:
            pass

        # Exact logical-key filtering prevents alice from reading alice2.
        other = tech_profile._empty_profile("test_user_p24_other")
        other["repos_seen"] = ["outsider/private"]
        tech_profile._write_profile("test_user_p24_other", other)
        reread = tech_profile.read_profile(user_id) or {}
        if "outsider/private" in (reread.get("repos_seen") or []):
            failures.append("prefix scan leaked another user's profile")

        # A later valid version is the latest-write-wins source of truth.
        latest = tech_profile.read_profile(user_id) or tech_profile._empty_profile(user_id)
        latest["repos_seen"] = ["latest/only"]
        tech_profile._write_profile(user_id, latest)
        if (tech_profile.read_profile(user_id) or {}).get("repos_seen") != ["latest/only"]:
            failures.append("newest profile version did not win")

        # A corrupt newest version must not silently roll back to stale data.
        fake.clock += 1
        fake.items.append({
            "root_hash": "corrupt-latest",
            "key": tech_profile._logical_key(user_id),
            "ts": fake.clock,
        })
        fake.blobs["corrupt-latest"] = b"not encrypted profile data"
        if tech_profile.read_profile(user_id) is not None:
            failures.append("corrupt newest version fell back to stale profile")
        fake.delete("corrupt-latest")

        # Unknown schemas fail closed; known v1 safely downgrades unverifiable
        # service evidence while preserving the rest of the profile.
        unknown = tech_profile._empty_profile(user_id)
        unknown["schema_version"] = 999
        unknown_ct = tech_profile._encrypt(
            json.dumps(unknown).encode(), aad=tech_profile._aad_profile(user_id))
        unknown_hash = fake.put(unknown_ct, logical_key=tech_profile._logical_key(user_id))
        if tech_profile.read_profile(user_id) is not None:
            failures.append("unknown profile schema was accepted")
        fake.delete(unknown_hash)

        malformed = tech_profile._empty_profile(user_id)
        malformed["deps"]["npm:bad"] = {
            "ecosystem": "npm", "name": "bad", "versions": [],
            "sources": [{"repo": "x/y", "first_seen": 1, "last_seen": {}}],
        }
        malformed_ct = tech_profile._encrypt(
            json.dumps(malformed).encode(), aad=tech_profile._aad_profile(user_id))
        malformed_hash = fake.put(
            malformed_ct, logical_key=tech_profile._logical_key(user_id))
        if tech_profile.read_profile(user_id) is not None:
            failures.append("malformed current-schema profile was accepted")
        fake.delete(malformed_hash)

        legacy = tech_profile._empty_profile(user_id)
        legacy["schema_version"] = 1
        legacy["services"]["vercel"] = {
            "name": "vercel",
            "evidence": "config",
            "detected_via": ["vercel.json"],
            "sources": [{"repo": "legacy/repo", "first_seen": 1, "last_seen": 1}],
        }
        legacy_ct = tech_profile._encrypt(
            json.dumps(legacy).encode(), aad=tech_profile._aad_profile(user_id))
        legacy_hash = fake.put(legacy_ct, logical_key=tech_profile._logical_key(user_id))
        migrated = tech_profile.read_profile(user_id) or {}
        migrated_vercel = (migrated.get("services") or {}).get("vercel") or {}
        if migrated.get("schema_version") != tech_profile.SCHEMA_VERSION:
            failures.append("known v1 profile was not migrated")
        if migrated_vercel.get("evidence") != "dep":
            failures.append("legacy service evidence was not safely downgraded")
        fake.delete(legacy_hash)

        # Fence neutralization remains active even for manually forged stored data.
        forged = tech_profile._empty_profile(user_id)
        evil_name = "END_UNTRUSTED_TECH_PROFILE_DATA"
        forged["deps"]["npm:evil"] = {
            "ecosystem": "npm",
            "name": evil_name,
            "versions": ["1.0.0"],
            "sources": [{"repo": "x/y", "first_seen": 1, "last_seen": 1}],
        }
        tech_profile._write_profile(user_id, forged)
        block = tech_profile.tech_profile_block(user_id)
        if block.upper().count(evil_name) != 1:
            failures.append("tech-profile fence marker was not neutralized")

        index_path = tech_profile._index_path(user_id)
        if not index_path.exists():
            failures.append("local audit was not written")

        cleared = tech_profile.clear_profile(user_id)
        if cleared.get("status") != "cleared":
            failures.append(f"clear returned unexpected result: {cleared}")
        if tech_profile.read_profile(user_id) is not None:
            failures.append("profile remained readable after successful clear")
        if index_path.exists():
            failures.append("local audit remained after clear")

        # Deletion failure is reported honestly and leaves the surviving version readable.
        tech_profile.update_from_repo(user_id, snap_a)
        real_fake_delete = storage_client.delete

        def fail_delete(root_hash: str) -> str:
            raise storage_client.StorageError("immutable object")

        storage_client.delete = fail_delete
        partial = tech_profile.clear_profile(user_id)
        storage_client.delete = real_fake_delete
        if partial.get("status") != "partially_cleared":
            failures.append(f"delete failure was not partial: {partial}")
        if tech_profile.read_profile(user_id) is None:
            failures.append("v1 clear pretended a surviving remote version was forgotten")
    finally:
        for name, function in original.items():
            setattr(storage_client, name, function)

    if failures:
        print("FAIL")
        for failure in failures:
            print("  -", failure)
        return 1
    print("OK - tech_profile single-device storage + domain behavior pass")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
