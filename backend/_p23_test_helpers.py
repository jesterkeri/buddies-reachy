import hashlib


class FakeStorage:
    def __init__(self):
        self.blobs = {}
        self.items = []
        self.clock = 0
        self.fail_put = False

    def put(self, ciphertext, *, logical_key=None, content_type=None):
        if self.fail_put:
            raise RuntimeError("put failed")
        self.clock += 1
        root = hashlib.sha256(ciphertext + str(self.clock).encode()).hexdigest()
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


def install_storage(monkeypatch):
    import storage_client
    fake = FakeStorage()
    monkeypatch.setattr(storage_client, "put", fake.put)
    monkeypatch.setattr(storage_client, "get", fake.get)
    monkeypatch.setattr(storage_client, "list_prefix", fake.list_prefix)
    monkeypatch.setattr(storage_client, "delete", fake.delete)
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
