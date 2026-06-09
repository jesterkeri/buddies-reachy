import hashlib


class FakeStorage:
    def __init__(self):
        self.blobs = {}
        self.items = []
        self.pointers: dict[str, str | None] = {}
        self.pointer_seqs: dict[str, int] = {}
        self.clock = 0
        self.fail_put = False
        # P2.4 v2 controls for cas_put / pointer behavior testing.
        self.force_stale_on_next = False
        self.force_ambiguous_on_next = False
        self.force_pointer_corrupt_on_next = False

    def put(self, ciphertext, *, logical_key=None, content_type=None):
        if self.fail_put:
            raise RuntimeError("put failed")
        self.clock += 1
        # P2.4 v2 — match the sidecar contract: root_hash = sha256(ciphertext).
        # Tests that need to disambiguate identical bytes can vary the bytes
        # they pass; collisions on identical payload are intentional and
        # mirror real production behavior.
        root = hashlib.sha256(ciphertext).hexdigest()
        self.blobs[root] = ciphertext
        self.items.append({"root_hash": root, "key": logical_key, "ts": self.clock})
        return root

    def get(self, root_hash):
        return self.blobs.get(root_hash)

    def list_prefix(self, prefix):
        return [row.copy() for row in self.items
                if str(row.get("key") or "").startswith(prefix)]

    def delete(self, root_hash):
        self.blobs.pop(root_hash, None)
        self.items = [row for row in self.items if row["root_hash"] != root_hash]
        return "deleted"

    # ── P2.4 v2 — CAS layer ─────────────────────────────────────────────

    def compute_root_hash(self, ciphertext):
        return hashlib.sha256(ciphertext).hexdigest()

    def get_current(self, logical_key):
        if self.force_pointer_corrupt_on_next:
            self.force_pointer_corrupt_on_next = False
            import storage_client
            raise storage_client.PointerCorrupt("fake corruption")
        return self.pointers.get(logical_key)

    def cas_put(self, logical_key, ciphertext, *, expected_root_hash,
                content_type="application/octet-stream"):
        import storage_client
        if self.force_pointer_corrupt_on_next:
            self.force_pointer_corrupt_on_next = False
            raise storage_client.PointerCorrupt("fake corruption")
        if self.force_stale_on_next:
            self.force_stale_on_next = False
            raise storage_client.StaleVersion(
                self.pointers.get(logical_key))
        if self.force_ambiguous_on_next:
            self.force_ambiguous_on_next = False
            # Sidecar contract: rename may have succeeded; commit the write
            # so a post-read can find the candidate and disambiguate.
            new_root = self.put(
                ciphertext, logical_key=logical_key,
                content_type=content_type)
            self.pointers[logical_key] = new_root
            self.pointer_seqs[logical_key] = self.pointer_seqs.get(
                logical_key, 0) + 1
            raise storage_client.AmbiguousCommitError(
                self.compute_root_hash(ciphertext), "fake ambiguous")
        current = self.pointers.get(logical_key)
        if current != expected_root_hash:
            raise storage_client.StaleVersion(current)
        new_root = self.put(
            ciphertext, logical_key=logical_key, content_type=content_type)
        self.pointers[logical_key] = new_root
        self.pointer_seqs[logical_key] = self.pointer_seqs.get(
            logical_key, 0) + 1
        return new_root


def install_storage(monkeypatch):
    import storage_client
    fake = FakeStorage()
    monkeypatch.setattr(storage_client, "put", fake.put)
    monkeypatch.setattr(storage_client, "get", fake.get)
    monkeypatch.setattr(storage_client, "list_prefix", fake.list_prefix)
    monkeypatch.setattr(storage_client, "delete", fake.delete)
    monkeypatch.setattr(storage_client, "get_current", fake.get_current)
    monkeypatch.setattr(storage_client, "cas_put", fake.cas_put)
    monkeypatch.setattr(storage_client, "compute_root_hash", fake.compute_root_hash)
    return fake


def unlock(entity_id: str, *, key: bytes | None = None) -> bytes:
    """#58 commit B test helper. Pre-populate the wallet_key cache so
    encrypted modules see an unlocked user. The key is deterministic so
    a re-encrypt + re-decrypt round-trip works the same way production
    does once the wallet signs the unlock message.

    Tests that don't call this will get MemoryLocked from any encrypted
    storage call — which is the intended fail-fast for the "did you
    forget to unlock?" mistake.
    """
    import wallet_key
    cache_key_bytes = key or hashlib.sha256(
        f"test-key:{entity_id}".encode()).digest()
    wallet_key.cache_key(entity_id, cache_key_bytes, now_ms=0)
    return cache_key_bytes


def lock(entity_id: str) -> None:
    """Inverse of `unlock`. Useful for tests that explicitly exercise
    the MemoryLocked path."""
    import wallet_key
    wallet_key.clear(entity_id)


def profile_with_dep(name="next", version="15.0.0"):
    return {
        "deps": {
            f"npm:{name}": {
                "ecosystem": "npm",
                "name": name,
                "sources": [{"repo": "owner/repo", "version": version}],
            },
        },
    }
