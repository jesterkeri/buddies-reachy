"""#58 — wallet-derived encryption key v1.

Trust model:
  - Identity = wallet address (SIWE from #62).
  - Encryption key = HKDF-SHA256 of a deterministic EIP-191 signature
    over a canonical message that names this app + this version + this
    wallet.
  - Backend caches the derived key IN-MEMORY per entity_id; never on
    disk. Process restart loses the cache and users re-sign.
  - SQLite `wallet_key_verifiers` table stores ONLY a one-way HMAC
    fingerprint of the key, keyed by wallet. Used to detect wallet
    non-determinism on subsequent unlocks (return 409 instead of silent
    cross-encryption-key corruption).

Canonical message format — DO NOT CHANGE without bumping `Version` AND
designing a re-encryption migration:

    App: Buddies-on-Reachy
    Purpose: encryption key derivation
    Version: 1
    Wallet: 0x<lowercase address>

Cache canonical key = entity_id (auth claim subject). The wallet appears
only in the verifier table + the canonical message + signature recovery.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
from collections import OrderedDict

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from eth_account import Account
from eth_account.messages import encode_defunct

from encryption_errors import MemoryLocked


KEY_BYTES = 32
VERIFIER_BYTES = 32
_HKDF_INFO = b"buddies-memory-key-v1"
_VERIFIER_INFO = b"buddies-key-verifier-v1"
_MEMORY_KEY_MESSAGE_TEMPLATE = (
    "App: Buddies-on-Reachy\n"
    "Purpose: encryption key derivation\n"
    "Version: 1\n"
    "Wallet: {wallet}"
)

_MAX_CACHE = 1024
_cache: "OrderedDict[str, tuple[bytes, int]]" = OrderedDict()  # entity_id -> (key, derived_at_ms)
_cache_lock = threading.Lock()


def message_for(wallet: str) -> str:
    """Canonical EIP-191 message bytes that the wallet must sign to
    unlock its key. Wallet is lowercased; never trust the caller's
    casing for cryptographic input."""
    return _MEMORY_KEY_MESSAGE_TEMPLATE.format(wallet=wallet.lower())


def recover_signer(message: str, signature: str) -> str:
    """Recover the Ethereum address that produced this EIP-191 signature
    over `message`. Returns lowercase 0x-prefixed address.

    Raises ValueError on malformed signature (wrong length, bad hex)."""
    encoded = encode_defunct(text=message)
    recovered = Account.recover_message(encoded, signature=signature)
    return recovered.lower()


def derive_key(wallet: str, signature: str) -> bytes:
    """HKDF-SHA256 the signature bytes into a 32-byte key.

    salt = wallet address bytes (public; pure domain separator)
    info = b"buddies-memory-key-v1" (version-pinned label)
    IKM  = signature bytes (65 high-entropy ECDSA bytes)

    Raises ValueError if the signature is not valid hex.
    """
    sig_bytes = _hex_to_bytes(signature)
    salt = wallet.lower().encode("utf-8")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_BYTES,
        salt=salt,
        info=_HKDF_INFO,
    )
    return hkdf.derive(sig_bytes)


def verifier_for(key: bytes) -> bytes:
    """One-way HMAC fingerprint of the key. Public-safe to persist; lets
    us detect a subsequent unlock that produced a DIFFERENT key without
    storing the key itself. 32 bytes, constant-time compared on lookup."""
    if len(key) != KEY_BYTES:
        raise ValueError(f"key must be {KEY_BYTES} bytes, got {len(key)}")
    return hmac.new(key, _VERIFIER_INFO, hashlib.sha256).digest()


def verifiers_match(stored: bytes, candidate: bytes) -> bool:
    """Constant-time compare for verifier equality."""
    return hmac.compare_digest(stored, candidate)


def cache_key(entity_id: str, key: bytes, *, now_ms: int) -> None:
    """Insert into the per-entity LRU cache. Evict the oldest entry when
    over `_MAX_CACHE`. The cache is process-local and dies on restart."""
    if len(key) != KEY_BYTES:
        raise ValueError(f"key must be {KEY_BYTES} bytes")
    with _cache_lock:
        _cache[entity_id] = (key, now_ms)
        _cache.move_to_end(entity_id)
        while len(_cache) > _MAX_CACHE:
            _cache.popitem(last=False)


def get(entity_id: str) -> bytes:
    """Return the cached key for `entity_id` or raise MemoryLocked.

    Callers use the result as `crypto_helpers.encrypt(..., key=...)`.
    """
    with _cache_lock:
        entry = _cache.get(entity_id)
        if entry is None:
            raise MemoryLocked(entity_id)
        _cache.move_to_end(entity_id)
        return entry[0]


def is_unlocked(entity_id: str) -> bool:
    with _cache_lock:
        return entity_id in _cache


def clear(entity_id: str) -> None:
    """Explicit eviction. Called on logout."""
    with _cache_lock:
        _cache.pop(entity_id, None)


def clear_all() -> None:
    """Used by tests and by the cutover script's post-stop verification."""
    with _cache_lock:
        _cache.clear()


def cache_size() -> int:
    with _cache_lock:
        return len(_cache)


def _hex_to_bytes(value: str) -> bytes:
    if value.startswith("0x") or value.startswith("0X"):
        value = value[2:]
    return bytes.fromhex(value)
