"""Operational cursor for OSV withdrawal-poll scheduling.

Stored as an encrypted single-device file under BUDDIES_HOME — NOT through
the content-addressed sidecar (Codex r3 M2). The sidecar's per-write
immutability would create roughly 4,380 retained versions per user/year at
the 2-hour cadence, just relocating the churn problem the dedicated module
was supposed to solve.

Contract:
  - read(user_id) -> {fingerprint: last_checked_ms} for that user
  - write_locked(user_id, mapping) overwrites the file under
    tech_profile._profile_lock. Empty mapping deletes the file so stale
    state can't linger after every alert becomes inactive (Codex r3
    MINOR-1).
  - The file is encrypted with the same root key as the alerts blob,
    AAD = b"watchcp:<uid>". Lost on a fresh install; first scan after
    that rebuilds the cursor by polling oldest-first.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import crypto_helpers
import memory
import wallet_key

SCHEMA_VERSION = 1
MAX_ENTRIES = 5_000


def _checkpoint_path(user_id: str) -> Path:
    return memory._home() / "watch_checkpoint" / f"{user_id}.json.enc"


def _aad(user_id: str) -> bytes:
    return f"watchcp:{user_id}".encode()


def _empty() -> dict[str, int]:
    return {}


def read(user_id: str) -> dict[str, int]:
    """Return {fingerprint: last_checked_ms} for the user, or empty on any
    failure. Read paths are best-effort: a missing or unreadable checkpoint
    just means the cursor is cold."""
    try:
        memory._validate_id(user_id, kind="user_id")
    except ValueError:
        return _empty()
    path = _checkpoint_path(user_id)
    if not path.exists():
        return _empty()
    ciphertext = path.read_bytes()
    # #58 commit B — MemoryLocked + WrongKey propagate; the scheduler
    # catches them at its own boundary and treats the user as "locked"
    # in the audit log, NOT as a fresh cursor. Pre-decrypt sanity
    # (ValueError "ciphertext too short") and post-decrypt parse
    # failures still degrade to empty: those are corruption-after-
    # successful-decrypt cases (or truncated cipher with no key
    # ambiguity), not a "locked" signal.
    try:
        plaintext = crypto_helpers.decrypt(
            ciphertext, key=wallet_key.get(user_id), aad=_aad(user_id))
    except ValueError:
        return _empty()
    try:
        data = json.loads(plaintext)
        if (not isinstance(data, dict) or
                int(data.get("schema_version") or 0) != SCHEMA_VERSION or
                not isinstance(data.get("entries"), dict)):
            return _empty()
        return {str(fp): int(ts) for fp, ts in data["entries"].items()
                if isinstance(ts, int)}
    except (json.JSONDecodeError, ValueError):
        return _empty()


def write_locked(user_id: str, mapping: dict[str, int]) -> str | None:
    """Overwrite the checkpoint file with `mapping`. Empty mapping deletes
    the file so stale entries can't survive (Codex r3 MINOR-1). Caller
    must hold tech_profile._profile_lock."""
    memory._validate_id(user_id, kind="user_id")
    path = _checkpoint_path(user_id)
    if not mapping:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return None
    # Bound the stored map — newest last_checked first, drop the oldest if
    # we ever exceed MAX_ENTRIES. Missing entries become "oldest" on the
    # next scan, so this only delays a check, never skips it.
    items = sorted(mapping.items(), key=lambda kv: int(kv[1]), reverse=True)
    entries = {fp: int(ts) for fp, ts in items[:MAX_ENTRIES]}
    blob = json.dumps({
        "schema_version": SCHEMA_VERSION,
        "user_id": user_id,
        "entries": entries,
    }, sort_keys=True, separators=(",", ":")).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    ciphertext = crypto_helpers.encrypt(
        blob, key=wallet_key.get(user_id), aad=_aad(user_id))
    # Atomic write: temp file + rename so a crash mid-write leaves either
    # the previous valid blob or the new valid blob in place — never a
    # half-encrypted truncated file. Path.replace is atomic on POSIX and
    # uses ReplaceFile semantics on Windows.
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(ciphertext)
    os.replace(tmp, path)
    return str(path)
