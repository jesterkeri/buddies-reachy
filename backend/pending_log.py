"""Per-session write-ahead event log (P1.3, plan v4 §5).

While a session is active, every channel publish + chat turn + state change is
appended to `~/.buddies/pending/<session_id>.ndjson`. Each line is
`base64(aes_gcm(nonce || json_bytes))` — plaintext only ever exists in process
memory. AAD binds each line to the session_id, so a swapped-in line from a
different session refuses to decrypt.

On END, the summarizer reads the log line-by-line, generates the .md (P1.6),
uploads it via the sidecar, and `delete(session_id)` removes the pending log.
If the process crashes mid-flight, the next boot's pending-log scan
(`active_sessions()`) finds the survivor and retries.

#58 commit B — every encrypted op now takes the user's entity_id and
looks up the wallet-derived key via wallet_key.get(entity_id). If the
user isn't unlocked, MemoryLocked propagates. set_current now records
both session_id and entity_id so hot-path `append_current` doesn't need
to thread the id everywhere.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator

from crypto_helpers import encrypt_b64, decrypt_b64
import wallet_key
from encryption_errors import MemoryLocked, WrongKey


def _dir() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies")) / "pending"


def _safe_id(value: str, *, kind: str) -> str:
    if (not value or "/" in value or "\\" in value or value.startswith(".")):
        raise ValueError(f"invalid {kind} for pending log: {value!r}")
    return value


def _path(session_id: str, entity_id: str) -> Path:
    """#58 commit B — pending logs live under `pending/<entity_id>/
    <session_id>.ndjson` so the boot orphan-recovery path can identify
    the owning user from the filesystem layout (without decrypting),
    then wait for that user to unlock before replaying.

    Defense in depth: session_id AND entity_id are slug-validated."""
    _safe_id(session_id, kind="session_id")
    _safe_id(entity_id, kind="entity_id")
    return _dir() / entity_id / f"{session_id}.ndjson"


def append(session_id: str, entity_id: str, kind: str, payload: dict, *,
           ts_ms: int | None = None) -> None:
    """Append one event. Safe to call from sync hot paths — single line write,
    single fsync-free append. AAD = b'pending:<session_id>'.

    Raises MemoryLocked if the entity_id's key isn't cached.
    """
    if not session_id:
        return  # no active session → no-op (e.g. lifecycle 'start' hasn't fired yet)
    path = _path(session_id, entity_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    import time
    event = {
        "ts": ts_ms if ts_ms is not None else int(time.time() * 1000),
        "kind": kind,
        "payload": payload,
    }
    line = encrypt_b64(
        json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode(),
        key=wallet_key.get(entity_id),
        aad=f"pending:{session_id}".encode(),
    )
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def read(session_id: str, entity_id: str) -> list[dict]:
    """Decrypt + parse all events for a session. Malformed/undecryptable lines
    are skipped silently. Raises MemoryLocked if the entity_id's key isn't
    cached; the boot replay worker catches and queues per-user."""
    p = _path(session_id, entity_id)
    if not p.exists():
        return []
    events: list[dict] = []
    aad = f"pending:{session_id}".encode()
    key = wallet_key.get(entity_id)
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                plaintext = decrypt_b64(line, key=key, aad=aad)
                events.append(json.loads(plaintext))
            except (MemoryLocked, WrongKey):
                # Commit B Codex r1 MAJOR — broad continue used to
                # swallow WrongKey, after which finalize_session saw
                # "empty content" and deleted the pending log,
                # losing an undecryptable session forever. Surface
                # the failure to the caller (replay worker queues
                # per-user OR marks orphan as wrong-key error).
                raise
            except Exception:
                continue
    return events


def iter_events(session_id: str, entity_id: str) -> Iterator[dict]:
    """Streaming version of `read` — useful when logs grow large.
    Raises MemoryLocked / WrongKey if the entity's key can't decrypt
    the log; other parse errors are skipped per-line."""
    p = _path(session_id, entity_id)
    if not p.exists():
        return
    aad = f"pending:{session_id}".encode()
    key = wallet_key.get(entity_id)
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(decrypt_b64(line, key=key, aad=aad))
            except (MemoryLocked, WrongKey):
                raise
            except Exception:
                continue


def delete(session_id: str, entity_id: str) -> None:
    """Remove the pending log. Call after a successful END memory-write."""
    p = _path(session_id, entity_id)
    try:
        p.unlink()
    except FileNotFoundError:
        pass
    # Best-effort cleanup of the now-empty entity_id dir.
    try:
        p.parent.rmdir()
    except (OSError, FileNotFoundError):
        pass


_CURRENT_SESSION: str | None = None
_CURRENT_ENTITY: str | None = None


def set_current(session_id: str | None, entity_id: str | None = None) -> None:
    """Set the in-process active session + its owning entity. Called by
    api.py on lifecycle 'start', cleared on 'end'. Hot paths
    (channel.publish, send_message) read both via `append_current` so
    they don't need to thread session_id/entity_id explicitly.

    #58 commit B — entity_id is required for the encrypted append to
    resolve the wallet-derived key. Backwards-compat: if entity_id is
    None and session_id is None, both clear.
    """
    global _CURRENT_SESSION, _CURRENT_ENTITY
    _CURRENT_SESSION = session_id or None
    _CURRENT_ENTITY = entity_id or None


def current() -> str | None:
    return _CURRENT_SESSION


def current_entity() -> str | None:
    return _CURRENT_ENTITY


def append_current(kind: str, payload: dict) -> None:
    """Append to whichever session is currently active. No-op if none
    or if the active session has no entity bound (which would mean
    set_current was called legacy-style; the boot path catches that)."""
    sid = _CURRENT_SESSION
    eid = _CURRENT_ENTITY
    if sid and eid:
        append(sid, eid, kind, payload)


def active_sessions() -> list[tuple[str, str]]:
    """List (entity_id, session_id) pairs whose pending logs still exist
    on disk — survivors of a crash or unexpected shutdown.

    #58 commit B — layout is `pending/<entity_id>/<session_id>.ndjson`
    so the boot path can identify the owning entity from the FS without
    decrypting. Caller waits for that entity's key to unlock before
    replaying. Defensive: any malformed paths are skipped.
    """
    d = _dir()
    if not d.exists():
        return []
    out: list[tuple[str, str]] = []
    for entity_dir in d.iterdir():
        if not entity_dir.is_dir():
            continue
        entity_id = entity_dir.name
        if entity_id.startswith("."):
            continue
        for f in entity_dir.iterdir():
            if f.is_file() and f.suffix == ".ndjson":
                out.append((entity_id, f.stem))
    return out
