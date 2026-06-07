"""Phase 1 memory layer — local-authoritative journal + 0G snapshots (via the
storage sidecar) + durable tombstones with a retry queue.

Public surface used by P1.6 (END summarizer), P1.7 (START standup), and P1.8
(DELETE endpoint):

    write_session(session_id, user_id, plaintext_md, *, started_at, ended_at) -> root_hash
    read_window(user_id, *, days=7) -> list[SessionEntry]
    delete_session(session_id, user_id) -> dict        # local-authoritative; remote queued
    drain_pending_tombstones(user_id) -> dict          # background worker
    rebuild_index(user_id) -> dict                     # fold object listing under tombstones
    decrypt_failed_session_ids(user_id) -> list[str]   # for the START Buddy-notice path

Files (all under BUDDIES_HOME, default ~/.buddies/, all encrypted at rest):

    index/<user_id>.ndjson                AAD = b"index:<user_id>"
    tombstones/<user_id>.ndjson           AAD = b"tomb:<user_id>"
    pending_tombstones/<user_id>.ndjson   AAD = b"pendtomb:<user_id>"

Folding rule (plan v4 §6.4 simplified): tombstone set ALWAYS WINS. For sessions
NOT in the tombstone set, take the latest journal event by ts; live iff that
event is SESSION_WRITTEN.

Storage logical-key conventions (used for sidecar list/put):
    sessions/<user_id>/<session_id>.md
    forgotten/<user_id>/<session_id>.json
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from crypto_helpers import encrypt as _encrypt, decrypt as _decrypt, encrypt_b64, decrypt_b64
import wallet_key
from encryption_errors import MemoryLocked, WrongKey
import storage_client


SCHEMA_VERSION = 2

# ── Identifier validation (Codex CRITICAL) ───────────────────────────────
# user_id and session_id originate in the frontend and are composed into BOTH
# filesystem paths (index/<uid>.ndjson) and logical storage keys
# (sessions/<uid>/<sid>.md). A crafted value with "/", "\", "..", or stray
# separators could escape a namespace or collide across users. Allow only a
# conservative slug charset; pending_log._path guards session_id similarly.
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _validate_id(value: str, *, kind: str) -> str:
    if (not value or value in (".", "..") or "/" in value or "\\" in value
            or not _ID_RE.match(value)):
        raise ValueError(
            f"invalid {kind}: must be 1-128 chars of [A-Za-z0-9._-], "
            "no path separators")
    return value


# ── Filesystem layout ────────────────────────────────────────────────────

def _home() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies"))


def _index_path(user_id: str) -> Path:
    return _home() / "index" / f"{user_id}.ndjson"


def _tombstones_path(user_id: str) -> Path:
    return _home() / "tombstones" / f"{user_id}.ndjson"


def _pending_tombstones_path(user_id: str) -> Path:
    return _home() / "pending_tombstones" / f"{user_id}.ndjson"


def _aad_index(user_id: str) -> bytes:        return f"index:{user_id}".encode()
def _aad_tomb(user_id: str) -> bytes:         return f"tomb:{user_id}".encode()
def _aad_pendtomb(user_id: str) -> bytes:     return f"pendtomb:{user_id}".encode()
def _aad_session(user_id: str, session_id: str) -> bytes:
    return f"session:{user_id}:{session_id}".encode()
def _aad_remote_tomb(user_id: str, session_id: str) -> bytes:
    return f"tombstone:{user_id}:{session_id}".encode()


def _logical_session_key(user_id: str, session_id: str) -> str:
    return f"sessions/{user_id}/{session_id}.md"


def _logical_tombstone_key(user_id: str, session_id: str) -> str:
    return f"forgotten/{user_id}/{session_id}.json"


# ── Encrypted append-only NDJSON helpers ─────────────────────────────────

def _user_key(user_id: str) -> bytes:
    """#58 commit B — helper so every encrypted memory call site looks
    up the wallet-derived key the same way. Raises MemoryLocked if
    the user hasn't unlocked."""
    return wallet_key.get(user_id)


def _append_line(path: Path, record: dict, aad: bytes, *, key: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = encrypt_b64(
        json.dumps(record, separators=(",", ":")).encode(),
        key=key, aad=aad)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _read_all(path: Path, aad: bytes, *, key: bytes) -> list[dict]:
    """Commit B Codex r1 MAJOR — MemoryLocked and WrongKey MUST
    propagate; only genuinely corrupted lines (bad base64, bad json)
    are skipped. The per-line broad-except used to convert a wrong-
    wallet read into an "empty journal" result, which downstream
    callers like read_window would then surface as "no memory."
    """
    if not path.exists():
        return []
    out: list[dict] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(decrypt_b64(line, key=key, aad=aad)))
            except (MemoryLocked, WrongKey):
                raise
            except Exception:
                continue  # skip corrupted/foreign lines
    return out


def _rewrite_atomic(path: Path, records: list[dict], aad: bytes, *,
                    key: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in records:
            line = encrypt_b64(
                json.dumps(r, separators=(",", ":")).encode(),
                key=key, aad=aad)
            f.write(line + "\n")
    os.replace(tmp, path)


def _now_ms() -> int:
    return int(time.time() * 1000)


# ── Domain types ─────────────────────────────────────────────────────────

@dataclass
class SessionEntry:
    session_id: str
    user_id: str
    root_hash: str
    started_at: int
    ended_at: int
    md: str = ""                          # populated by read_window after decrypt
    front_matter: dict = field(default_factory=dict)


# ── Journal folding ──────────────────────────────────────────────────────

def _load_tombstone_session_ids(user_id: str) -> set[str]:
    """Local + remote tombstones merged. The remote set requires a sidecar
    round-trip but tolerates failure (best-effort). Local is authoritative."""
    local = _read_all(_tombstones_path(user_id), _aad_tomb(user_id),
                       key=_user_key(user_id))
    sids = {t["session_id"] for t in local if "session_id" in t}
    try:
        remote_items = storage_client.list_prefix(f"forgotten/{user_id}/")
        for it in remote_items:
            key = it.get("key") or ""
            # forgotten/<user_id>/<session_id>.json
            parts = key.split("/")
            if len(parts) >= 3 and parts[-1].endswith(".json"):
                sids.add(parts[-1][:-len(".json")])
    except storage_client.SidecarUnreachable:
        pass  # local set is enough to enforce no-resurrect during this call
    return sids


def _fold_journal(user_id: str) -> dict[str, dict]:
    """Per session_id, return the latest event. Tombstones filter callers."""
    events = _read_all(_index_path(user_id), _aad_index(user_id),
                       key=_user_key(user_id))
    latest_by_sid: dict[str, dict] = {}
    for ev in events:
        sid = ev.get("session_id")
        if not sid:
            continue
        cur = latest_by_sid.get(sid)
        if cur is None or ev.get("ts", 0) > cur.get("ts", 0):
            latest_by_sid[sid] = ev
    return latest_by_sid


def _live_session_entries(user_id: str) -> list[SessionEntry]:
    """Sessions whose latest journal event is SESSION_WRITTEN AND not tombstoned."""
    forbidden = _load_tombstone_session_ids(user_id)
    latest = _fold_journal(user_id)
    out: list[SessionEntry] = []
    for sid, ev in latest.items():
        if sid in forbidden:
            continue
        if ev.get("kind") != "SESSION_WRITTEN":
            continue
        out.append(SessionEntry(
            session_id=sid, user_id=user_id,
            root_hash=ev.get("root_hash", ""),
            started_at=int(ev.get("started_at") or 0),
            ended_at=int(ev.get("ended_at") or 0),
        ))
    return out


# ── Public API ───────────────────────────────────────────────────────────

def write_session(session_id: str, user_id: str, plaintext_md: str, *,
                  started_at: int | None = None,
                  ended_at: int | None = None) -> str:
    """Encrypt + upload the session Markdown; append SESSION_WRITTEN; return root_hash.
    The .md plaintext should already have the YAML front matter (P1.6 generates it)."""
    if not session_id or not user_id:
        raise ValueError("session_id and user_id required")
    _validate_id(user_id, kind="user_id")
    _validate_id(session_id, kind="session_id")
    if started_at is None:
        started_at = _now_ms()
    if ended_at is None:
        ended_at = _now_ms()
    user_key = _user_key(user_id)
    ct = _encrypt(
        plaintext_md.encode("utf-8"),
        key=user_key,
        aad=_aad_session(user_id, session_id),
    )
    root_hash = storage_client.put(
        ct, logical_key=_logical_session_key(user_id, session_id),
        content_type="application/octet-stream",
    )
    _append_line(_index_path(user_id), {
        "ts": _now_ms(),
        "kind": "SESSION_WRITTEN",
        "session_id": session_id,
        "user_id": user_id,
        "root_hash": root_hash,
        "started_at": started_at,
        "ended_at": ended_at,
        "schema_version": SCHEMA_VERSION,
    }, _aad_index(user_id), key=user_key)
    return root_hash


def read_window(user_id: str, *, days: int = 7,
                now_ms: int | None = None) -> tuple[list[SessionEntry], list[str]]:
    """Return (sessions, decrypt_failed_session_ids).

    Sessions are those with `ended_at >= now - days*86400000`, not tombstoned,
    decrypted successfully. failed_ids is the list whose ciphertext came back
    but decryption failed (corruption / key rotation). P1.7 publishes a
    System/Buddy notice when this is non-empty.
    """
    _validate_id(user_id, kind="user_id")
    if now_ms is None:
        now_ms = _now_ms()
    cutoff = now_ms - days * 86_400_000
    live = [e for e in _live_session_entries(user_id) if e.ended_at >= cutoff]
    live.sort(key=lambda e: e.ended_at, reverse=True)  # newest first

    out: list[SessionEntry] = []
    failed: list[str] = []
    user_key = _user_key(user_id)  # raises MemoryLocked early if locked
    for e in live:
        try:
            ct = storage_client.get(e.root_hash)
            if ct is None:
                failed.append(e.session_id)
                continue
            pt = _decrypt(
                ct, key=user_key,
                aad=_aad_session(user_id, e.session_id),
            ).decode("utf-8")
            e.md = pt
            e.front_matter = _parse_front_matter(pt)
            out.append(e)
        except (MemoryLocked, WrongKey):
            # Commit B Codex r1 MAJOR — wrong-key on a single session
            # means the user is reading with the wrong wallet (or the
            # row was encrypted under a now-rotated key). Surface to
            # the API as 409 rather than silently flagging the session
            # as "failed" alongside genuine corruption.
            raise
        except Exception:
            failed.append(e.session_id)
    return out, failed


def delete_session(session_id: str, user_id: str) -> dict:
    """Local-authoritative: append SESSION_FORGOTTEN + tombstone + pending-queue
    entry. Returns immediately; the remote tombstone is drained by
    `drain_pending_tombstones`. Idempotent: deleting an already-forgotten
    session is a no-op."""
    if not session_id or not user_id:
        raise ValueError("session_id and user_id required")
    _validate_id(user_id, kind="user_id")
    _validate_id(session_id, kind="session_id")

    # Find the most recent SESSION_WRITTEN for this session_id
    user_key = _user_key(user_id)
    journal = _read_all(_index_path(user_id), _aad_index(user_id),
                        key=user_key)
    root_hash = None
    for ev in reversed(journal):
        if (ev.get("kind") == "SESSION_WRITTEN" and
                ev.get("session_id") == session_id):
            root_hash = ev.get("root_hash")
            break
    if root_hash is None:
        # Already forgotten or never written — still safe to record tombstone.
        root_hash = ""

    ts = _now_ms()
    _append_line(_index_path(user_id), {
        "ts": ts, "kind": "SESSION_FORGOTTEN",
        "session_id": session_id, "user_id": user_id, "root_hash": root_hash,
    }, _aad_index(user_id), key=user_key)
    _append_line(_tombstones_path(user_id), {
        "session_id": session_id, "user_id": user_id,
        "root_hash": root_hash, "forgotten_at": ts,
    }, _aad_tomb(user_id), key=user_key)
    if root_hash:
        _append_line(_pending_tombstones_path(user_id), {
            "session_id": session_id, "user_id": user_id,
            "root_hash": root_hash, "queued_at": ts, "attempts": 0,
        }, _aad_pendtomb(user_id), key=user_key)

    return {
        "status": "removed_from_active_memory",
        "session_id": session_id,
        "pending_remote_takedown": bool(root_hash),
    }


def drain_pending_tombstones(user_id: str, *, max_per_call: int = 50) -> dict:
    """Try to fulfil each queued tombstone. Successful entries are removed;
    failed entries stay queued with incremented `attempts` + last_error."""
    _validate_id(user_id, kind="user_id")
    user_key = _user_key(user_id)
    queue = _read_all(_pending_tombstones_path(user_id), _aad_pendtomb(user_id),
                      key=user_key)
    if not queue:
        return {"drained": 0, "remaining": 0}

    survivors: list[dict] = []
    drained = 0
    for entry in queue[:max_per_call]:
        sid = entry.get("session_id")
        rh = entry.get("root_hash")
        try:
            storage_client.delete(rh)  # delete or unpin
            # Encrypt the tombstone marker (Codex MAJOR): the body is ciphertext
            # so storage never learns user/session deletion metadata. Resurrection
            # logic only reads the KEY name from list_prefix, never the body, so
            # encrypting the payload is transparent to the fold.
            tomb_bytes = _encrypt(
                json.dumps({
                    "session_id": sid, "user_id": user_id, "forgotten_at": _now_ms(),
                }).encode(),
                key=user_key,
                aad=_aad_remote_tomb(user_id, sid),
            )
            storage_client.put(
                tomb_bytes,
                logical_key=_logical_tombstone_key(user_id, sid),
                content_type="application/octet-stream",
            )
            drained += 1
        except Exception as e:
            entry["attempts"] = int(entry.get("attempts", 0)) + 1
            entry["last_error"] = str(e)[:200]
            survivors.append(entry)
    # Anything past max_per_call is still pending for this call.
    survivors.extend(queue[max_per_call:])
    _rewrite_atomic(_pending_tombstones_path(user_id), survivors,
                    _aad_pendtomb(user_id), key=user_key)
    return {"drained": drained, "remaining": len(survivors)}


def rebuild_index(user_id: str) -> dict:
    """Fold the journal from object listing under the tombstone set. Plan v4
    §6.3 rule: tombstones ALWAYS WIN, regardless of object existence on
    storage. Called only when the local journal is missing/corrupted."""
    _validate_id(user_id, kind="user_id")
    forbidden = _load_tombstone_session_ids(user_id)
    try:
        items = storage_client.list_prefix(f"sessions/{user_id}/")
    except storage_client.SidecarUnreachable:
        items = []

    rebuilt: list[dict] = []
    ts = _now_ms()
    skipped = 0
    for it in items:
        key = it.get("key") or ""
        if not key.startswith(f"sessions/{user_id}/") or not key.endswith(".md"):
            continue
        sid = key[len(f"sessions/{user_id}/"):-3]
        if sid in forbidden:
            skipped += 1
            continue
        # We don't know started/ended_at from the listing alone; populate 0
        # and let read_window's days filter use only journals from now-on.
        rebuilt.append({
            "ts": ts, "kind": "SESSION_WRITTEN",
            "session_id": sid, "user_id": user_id,
            "root_hash": it.get("root_hash", ""),
            "started_at": int(it.get("ts") or 0),
            "ended_at": int(it.get("ts") or 0),
            "schema_version": SCHEMA_VERSION,
            "rebuilt": True,
        })
    rebuilt.append({"ts": ts, "kind": "INDEX_REBUILT", "watermark_ts": ts,
                    "from_listing": len(items), "skipped_tombstoned": skipped})
    _rewrite_atomic(_index_path(user_id), rebuilt, _aad_index(user_id),
                    key=_user_key(user_id))
    return {"sessions": len(rebuilt) - 1, "skipped_tombstoned": skipped}


# ── YAML front matter (minimal subset; we control the producer) ──────────

def _parse_front_matter(md: str) -> dict:
    """Best-effort YAML-front-matter parser for OUR own output (P1.6 produces
    a strict schema). Returns {} on any malformed input. Avoids a yaml dep."""
    if not md.startswith("---"):
        return {}
    end = md.find("\n---", 3)
    if end < 0:
        return {}
    block = md[3:end].strip("\n")
    out: dict = {}
    current_list_key: str | None = None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if line.startswith("  - ") and current_list_key:
            out[current_list_key].append(line[4:].strip().strip('"'))
            continue
        if line.startswith("- ") and current_list_key:
            out[current_list_key].append(line[2:].strip().strip('"'))
            continue
        if ":" in line and not line.startswith(" "):
            key, _, val = line.partition(":")
            key = key.strip()
            val = val.strip()
            if val == "":
                out[key] = []
                current_list_key = key
            else:
                current_list_key = None
                # crude scalar parse
                if val.startswith("[") and val.endswith("]"):
                    out[key] = [s.strip().strip('"') for s in val[1:-1].split(",") if s.strip()]
                elif val.lstrip("-").isdigit():
                    out[key] = int(val)
                else:
                    out[key] = val.strip('"')
    return out


def decrypt_failed_session_ids(user_id: str) -> list[str]:
    """Sugar used by P1.7 — re-runs read_window and returns just the failed
    list, without the success payload. (read_window itself returns both.)"""
    _, failed = read_window(user_id)
    return failed
