"""Local envelope-encryption primitives for Phase 1 persistence.

Per plan v4 §4.1: AES-256-GCM, per-call random 12-byte nonce. The "root key"
lives at `~/.buddies/key.bin` and is generated on first use. **This is the
LOCAL DEV path only** — Phase 2 (SaaS) replaces the keystore with wallet-derived
or client-held keys (plan §4.3). For now the key file is `chmod 600`-equivalent
on Unix (we don't enforce on Windows; the dir lives in the user profile).

The encrypted blob shape is `nonce(12) | ciphertext+tag`, base64-encoded for
storage/network. AAD (authenticated additional data) is supported so callers
can bind the ciphertext to a context (e.g. session_id, file role).
"""

import base64
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12  # AES-GCM standard


def _key_dir() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies"))


def _key_path() -> Path:
    return _key_dir() / "key.bin"


def get_root_key() -> bytes:
    """Load `~/.buddies/key.bin`, generating it on first use.

    32 bytes (AES-256). Phase 1 dev only — see plan §4.3 SaaS gating.
    """
    p = _key_path()
    if p.exists():
        data = p.read_bytes()
        if len(data) != 32:
            raise RuntimeError(
                f"{p} is not a 32-byte key (got {len(data)}). Refusing to use "
                "an unexpected key file."
            )
        return data
    _key_dir().mkdir(parents=True, exist_ok=True)
    data = secrets.token_bytes(32)
    # Best-effort restrictive perms; on Windows the user-profile dir is the
    # boundary.
    p.write_bytes(data)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return data


def encrypt(plaintext: bytes, *, aad: bytes | None = None,
            key: bytes | None = None) -> bytes:
    """Encrypt `plaintext`. Returns nonce(12) || ciphertext+tag — raw bytes.
    Use `encrypt_b64` if you want base64 (NDJSON-friendly)."""
    k = key if key is not None else get_root_key()
    aes = AESGCM(k)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ct = aes.encrypt(nonce, plaintext, aad)
    return nonce + ct


def decrypt(blob: bytes, *, aad: bytes | None = None,
            key: bytes | None = None) -> bytes:
    """Inverse of `encrypt`."""
    if len(blob) < _NONCE_BYTES + 16:
        raise ValueError("ciphertext too short")
    k = key if key is not None else get_root_key()
    aes = AESGCM(k)
    nonce, ct = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
    return aes.decrypt(nonce, ct, aad)


def encrypt_b64(plaintext: bytes, *, aad: bytes | None = None,
                key: bytes | None = None) -> str:
    return base64.b64encode(encrypt(plaintext, aad=aad, key=key)).decode()


def decrypt_b64(b64: str, *, aad: bytes | None = None,
                key: bytes | None = None) -> bytes:
    return decrypt(base64.b64decode(b64), aad=aad, key=key)
