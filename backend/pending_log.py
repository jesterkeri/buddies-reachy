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
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator

from crypto_helpers import encrypt_b64, decrypt_b64


def _dir() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies")) / "pending"


def _path(session_id: str) -> Path:
    if not session_id or "/" in session_id or "\\" in session_id or session_id.startswith("."):
        # defense in depth — session_id comes from the frontend
        raise ValueError(f"invalid session_id for pending log: {session_id!r}")
    return _dir() / f"{session_id}.ndjson"


def append(session_id: str, kind: str, payload: dict, *, ts_ms: int | None = None) -> None:
    """Append one event. Safe to call from sync hot paths — single line write,
    single fsync-free append. AAD = b'pending:<session_id>'."""
    if not session_id:
        return  # no active session → no-op (e.g. lifecycle 'start' hasn't fired yet)
    _dir().mkdir(parents=True, exist_ok=True)
    import time
    event = {
        "ts": ts_ms if ts_ms is not None else int(time.time() * 1000),
        "kind": kind,
        "payload": payload,
    }
    line = encrypt_b64(
        json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode(),
        aad=f"pending:{session_id}".encode(),
    )
    with open(_path(session_id), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def read(session_id: str) -> list[dict]:
    """Decrypt + parse all events for a session. Malformed/undecryptable lines
    are skipped silently (logged via return-tuple-of-failures is overkill for
    Phase 1)."""
    p = _path(session_id)
    if not p.exists():
        return []
    events: list[dict] = []
    aad = f"pending:{session_id}".encode()
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                plaintext = decrypt_b64(line, aad=aad)
                events.append(json.loads(plaintext))
            except Exception:
                continue
    return events


def iter_events(session_id: str) -> Iterator[dict]:
    """Streaming version of `read` — useful when logs grow large."""
    p = _path(session_id)
    if not p.exists():
        return
    aad = f"pending:{session_id}".encode()
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(decrypt_b64(line, aad=aad))
            except Exception:
                continue


def delete(session_id: str) -> None:
    """Remove the pending log. Call after a successful END memory-write."""
    p = _path(session_id)
    try:
        p.unlink()
    except FileNotFoundError:
        pass


_CURRENT: str | None = None


def set_current(session_id: str | None) -> None:
    """Set the in-process active session. Called by api.py on lifecycle 'start',
    cleared on 'end'. Hot paths (channel.publish, send_message) read this via
    `append_current` so they don't need an explicit session_id."""
    global _CURRENT
    _CURRENT = session_id or None


def current() -> str | None:
    return _CURRENT


def append_current(kind: str, payload: dict) -> None:
    """Append to whichever session is currently active. No-op if none."""
    sid = _CURRENT
    if sid:
        append(sid, kind, payload)


def active_sessions() -> list[str]:
    """List session_ids whose pending logs still exist on disk — survivors of
    a crash or unexpected shutdown. The boot path uses this to drive retry."""
    d = _dir()
    if not d.exists():
        return []
    out: list[str] = []
    for f in d.iterdir():
        if f.suffix == ".ndjson":
            out.append(f.stem)
    return out
