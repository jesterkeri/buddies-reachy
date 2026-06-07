"""Envelope encryption primitives for Buddies-on-Reachy.

Per-call AES-256-GCM with a random 12-byte nonce, AAD bound to caller
context (e.g. `tasks:<entity_id>`).

#58 commit B — `key=` is now REQUIRED keyword-only. The old
`get_root_key()` path (reading `~/.buddies/key.bin`) is DELETED. Every
user-data caller MUST pass `key=wallet_key.get(entity_id)` so the
backend never decrypts without the wallet-derived key in cache.

Decrypt now catches `cryptography.exceptions.InvalidTag` and raises
`WrongKey` (defined in encryption_errors) so the caller can distinguish
"this key doesn't decrypt this blob" (cross-wallet access or wallet
signature drift) from a generic storage failure.

The encrypted blob shape is `nonce(12) || ciphertext+tag`, base64-
encoded for storage/network. AAD (authenticated additional data) binds
ciphertext to a context — REQUIRED for every user-data call.
"""

from __future__ import annotations

import base64
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

from encryption_errors import WrongKey

_NONCE_BYTES = 12  # AES-GCM standard


def encrypt(plaintext: bytes, *, key: bytes,
            aad: bytes | None = None) -> bytes:
    """Encrypt `plaintext`. Returns nonce(12) || ciphertext+tag — raw bytes.
    Use `encrypt_b64` if you want base64 (NDJSON-friendly).

    `key` is REQUIRED keyword-only (#58 commit B). User-data callers
    look it up via `wallet_key.get(entity_id)`; missing-key raises
    MemoryLocked before reaching this point.
    """
    aes = AESGCM(key)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ct = aes.encrypt(nonce, plaintext, aad)
    return nonce + ct


def decrypt(blob: bytes, *, key: bytes, aad: bytes | None = None) -> bytes:
    """Inverse of `encrypt`. Raises `WrongKey` (NOT InvalidTag) on tag
    mismatch so the caller can map to a 409 instead of leaking the raw
    crypto-library exception."""
    if len(blob) < _NONCE_BYTES + 16:
        raise ValueError("ciphertext too short")
    aes = AESGCM(key)
    nonce, ct = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
    try:
        return aes.decrypt(nonce, ct, aad)
    except InvalidTag as exc:
        raise WrongKey("AES-GCM tag mismatch") from exc


def encrypt_b64(plaintext: bytes, *, key: bytes,
                aad: bytes | None = None) -> str:
    return base64.b64encode(encrypt(plaintext, key=key, aad=aad)).decode()


def decrypt_b64(b64: str, *, key: bytes, aad: bytes | None = None) -> bytes:
    return decrypt(base64.b64decode(b64), key=key, aad=aad)
