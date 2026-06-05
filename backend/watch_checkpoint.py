"""Operational cursor for OSV withdrawal-poll scheduling.

Kept in its own per-user blob so scheduled-scan timestamp writes never
churn the authoritative alerts blob — Codex r2 M3.

Contract:
  - read(user_id) -> {fingerprint: last_checked_ms} for that user
  - write_locked(user_id, mapping) writes under tech_profile._profile_lock
  - mapping is bounded: we only keep entries for fingerprints the caller
    passes in, so removed/withdrawn alerts drop out naturally

The blob is encrypted with the same key+AAD pattern as alerts. Lost on a
fresh install; first scan after that simply rebuilds the cursor by polling
oldest-first against the in-memory state (no row field consulted).
"""

from __future__ import annotations

import json

import crypto_helpers
import memory
import storage_client

SCHEMA_VERSION = 1
MAX_ENTRIES = 5_000


def _logical_key(user_id: str) -> str:
    return f"watch_checkpoint/{user_id}.json"


def _aad(user_id: str) -> bytes:
    return f"watchcp:{user_id}".encode()


def _matching_items(user_id: str) -> list[dict]:
    key = _logical_key(user_id)
    return [item for item in storage_client.list_prefix(key)
            if item.get("key") == key]


def _empty() -> dict[str, int]:
    return {}


def read(user_id: str) -> dict[str, int]:
    """Return {fingerprint: last_checked_ms} for the user, or empty on any
    failure. Read paths are best-effort: a missing or unreadable checkpoint
    just means the cursor is cold."""
    try:
        memory._validate_id(user_id, kind="user_id")
        items = _matching_items(user_id)
    except (ValueError, storage_client.StorageError):
        return _empty()
    items.sort(key=lambda item: int(item.get("ts") or 0), reverse=True)
    if not items:
        return _empty()
    root_hash = items[0].get("root_hash")
    try:
        ciphertext = storage_client.get(root_hash)
        data = json.loads(crypto_helpers.decrypt(ciphertext, aad=_aad(user_id)))
        if (not isinstance(data, dict) or
                int(data.get("schema_version") or 0) != SCHEMA_VERSION or
                not isinstance(data.get("entries"), dict)):
            return _empty()
        return {str(fp): int(ts) for fp, ts in data["entries"].items()
                if isinstance(ts, int)}
    except Exception:
        return _empty()


def write_locked(user_id: str, mapping: dict[str, int]) -> str | None:
    """Write the checkpoint blob and unpin the previous version. No-op when
    the mapping is empty (avoids touching the sidecar when there's nothing
    to checkpoint yet). Caller must hold tech_profile._profile_lock."""
    memory._validate_id(user_id, kind="user_id")
    if not mapping:
        return None
    # Bound the stored map. The caller normally passes only active-alert
    # fingerprints so growth is naturally bounded by alert count.
    items = sorted(mapping.items(), key=lambda kv: int(kv[1]), reverse=True)
    entries = {fp: int(ts) for fp, ts in items[:MAX_ENTRIES]}
    blob = json.dumps({
        "schema_version": SCHEMA_VERSION,
        "user_id": user_id,
        "entries": entries,
    }, sort_keys=True, separators=(",", ":")).encode()
    previous = _matching_items(user_id)
    previous.sort(key=lambda item: int(item.get("ts") or 0), reverse=True)
    root_hash = storage_client.put(
        crypto_helpers.encrypt(blob, aad=_aad(user_id)),
        logical_key=_logical_key(user_id),
        content_type="application/octet-stream",
    )
    if previous:
        try:
            storage_client.delete(previous[0]["root_hash"])
        except Exception:
            pass
    return root_hash
