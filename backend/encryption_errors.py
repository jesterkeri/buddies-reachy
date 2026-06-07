"""#58 — encryption layer error types.

Three distinct conditions that storage modules MUST distinguish:

- MemoryLocked: the user's wallet-derived key is not in the cache (they
  haven't signed the unlock message this session). Storage modules raise
  this; FastAPI handler translates to 412 with the unlock message body.

- WrongKey: AES-GCM tag mismatch during decrypt. Caused by either
  cross-wallet access (one user's blob being read with another wallet's
  key — should never happen in normal flow because each blob is bound to
  one wallet via AAD) OR wallet signature drift (the r1 contingency: a
  wallet that returned different signatures on subsequent unlocks).
  API translates to 409.

- CryptoStorageError: encryption-layer storage operation failed. This is
  DISTINCT from storage_client.StorageError, which covers the underlying
  sidecar driver. Use this for failures inside the wallet_key cache or
  the verifier table read/write. API translates to 503.
"""


class MemoryLocked(Exception):
    """User's wallet-derived key is not cached. Caller should not treat
    this as 'no data' — empty storage results always mean 'decrypted to
    empty,' never 'could not decrypt.'"""

    def __init__(self, entity_id: str, *, wallet: str | None = None):
        self.entity_id = entity_id
        self.wallet = wallet
        super().__init__(
            f"memory locked for entity {entity_id}"
            + (f" (wallet {wallet})" if wallet else ""))


class WrongKey(Exception):
    """AES-GCM InvalidTag — the key in cache doesn't decrypt this blob.
    Surface to API as 409 (cross-wallet access attempt or signature
    drift); audit for forensics."""


class CryptoStorageError(Exception):
    """Encryption-layer storage failure (verifier DB row read/write,
    wallet_key cache backing). Distinct from storage_client.StorageError.
    API → 503."""
