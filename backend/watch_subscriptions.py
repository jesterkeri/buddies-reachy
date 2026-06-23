"""Encrypted OSV-watch consent registry and single-use preview tokens."""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections import OrderedDict

import crypto_helpers
import demo_limits
import dep_identity
import memory
import wallet_key
import storage_client
import tech_profile

SCHEMA_VERSION = 1
_TOKEN_TTL_SECONDS = 15 * 60
_MAX_TOKENS = 5_000

_token_lock = threading.Lock()
_preview_tokens: "OrderedDict[str, dict]" = OrderedDict()
_deny_lock = threading.Lock()
_opt_out_deny_latch: set[str] = set()

_SAFE_PUBLIC_SCOPES = (
    "@angular/", "@aws-sdk/", "@babel/", "@nestjs/", "@react-", "@sveltejs/",
    "@supabase/", "@tanstack/", "@types/", "@vitejs/",
)


class PreviewTokenInvalid(Exception):
    pass


class PreviewStale(Exception):
    pass


class DurableOptOutFailed(Exception):
    pass


def _now_ms() -> int:
    return int(time.time() * 1000)


def _logical_key(user_id: str) -> str:
    return f"watch_subscriptions/{user_id}.json"


def _aad(user_id: str) -> bytes:
    return f"watchsub:{user_id}".encode()


def _matching_items(user_id: str) -> list[dict]:
    key = _logical_key(user_id)
    return [item for item in storage_client.list_prefix(key)
            if item.get("key") == key]


def _empty(user_id: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "user_id": user_id,
        "opted_in": False,
        "opted_out_at_ms": 0,
        "last_consented_fingerprint": "",
        "consented_private_deps": [],
        "consented_at_ms": 0,
    }


def _read_unlatched(user_id: str) -> dict:
    memory._validate_id(user_id, kind="user_id")
    try:
        matches = _matching_items(user_id)
    except storage_client.StorageError:
        return _empty(user_id)
    matches.sort(key=lambda item: int(item.get("ts") or 0), reverse=True)
    if not matches:
        return _empty(user_id)
    # #58 commit B: MemoryLocked / WrongKey propagate. Other failures
    # (corrupt JSON, schema mismatch) still degrade to "empty" because
    # those are legitimate not-decryptable-but-key-fine cases.
    ciphertext = storage_client.get(matches[0]["root_hash"])
    plaintext = crypto_helpers.decrypt(
        ciphertext, key=wallet_key.get(user_id), aad=_aad(user_id))
    try:
        data = json.loads(plaintext)
        if (not isinstance(data, dict) or data.get("user_id") != user_id or
                int(data.get("schema_version") or 0) != SCHEMA_VERSION):
            return _empty(user_id)
        return data
    except (json.JSONDecodeError, ValueError):
        return _empty(user_id)


def read(user_id: str) -> dict:
    sub = _read_unlatched(user_id)
    with _deny_lock:
        denied = user_id in _opt_out_deny_latch
    if denied:
        sub = dict(sub)
        sub["opted_in"] = False
        sub["deny_latched"] = True
    return sub


def is_denied(user_id: str) -> bool:
    with _deny_lock:
        return user_id in _opt_out_deny_latch


def _write_locked(user_id: str, sub: dict) -> dict:
    previous = _matching_items(user_id)
    previous.sort(key=lambda item: int(item.get("ts") or 0), reverse=True)
    plaintext = json.dumps(sub, separators=(",", ":"), sort_keys=True).encode()
    root_hash = storage_client.put(
        crypto_helpers.encrypt(plaintext, key=wallet_key.get(user_id),
                                 aad=_aad(user_id)),
        logical_key=_logical_key(user_id),
        content_type="application/octet-stream",
    )
    if previous:
        try:
            storage_client.delete(previous[0]["root_hash"])
        except Exception:
            pass
    return {"ok": True, "root_hash": root_hash}


def durable_opt_out(user_id: str) -> dict:
    memory._validate_id(user_id, kind="user_id")
    with _deny_lock:
        _opt_out_deny_latch.add(user_id)
    with tech_profile._profile_lock:
        sub = _read_unlatched(user_id)
        sub.update({
            "opted_in": False,
            "opted_out_at_ms": _now_ms(),
            "updated_at_ms": _now_ms(),
        })
        try:
            result = _write_locked(user_id, sub)
        except Exception as exc:
            raise DurableOptOutFailed(str(exc)) from exc
    with _deny_lock:
        _opt_out_deny_latch.discard(user_id)
    invalidate_tokens(user_id)
    # Codex r4 MINOR-2 + r5 MINOR-1 — clear the local checkpoint file + hot
    # cache so re-opting in later doesn't reuse stale withdrawal scheduling
    # timestamps. Deferred import avoids the watch_loop ↔ watch_subscriptions
    # cycle. Failure to delete the checkpoint file is surfaced (best-effort
    # diagnostic) instead of being silently swallowed.
    purge_status: dict[str, object] = {}
    try:
        import watch_loop
        entries_dropped, checkpoint_error = watch_loop.purge_user_state(user_id)
        purge_status = {
            "purged_hot_cache_entries": entries_dropped,
            "checkpoint_unlink_error": checkpoint_error,
        }
    except Exception as exc:
        purge_status = {"purge_failed": str(exc)[:240]}
    return result | {"opted_in": False, "purge": purge_status}


def write_opt_in(user_id: str, *, fingerprint: str,
                 private_opt_ins: list[str]) -> dict:
    memory._validate_id(user_id, kind="user_id")
    with tech_profile._profile_lock:
        current_queries = profile_queries(tech_profile.read_profile(user_id))
        if identity_fingerprint(current_queries) != fingerprint:
            raise PreviewStale("dependency identities changed since preview")
        sub = _read_unlatched(user_id)
        sub.update({
            "opted_in": True,
            "opted_out_at_ms": 0,
            "last_consented_fingerprint": fingerprint,
            "consented_private_deps": sorted(set(private_opt_ins)),
            "consented_at_ms": _now_ms(),
            "updated_at_ms": _now_ms(),
        })
        result = _write_locked(user_id, sub)
    with _deny_lock:
        _opt_out_deny_latch.discard(user_id)
    return result | {
        "opted_in": True,
        "last_consented_fingerprint": fingerprint,
    }


def _dep_identity(ecosystem: str, name: str) -> str:
    # Codex r5 CRITICAL — share the one ecosystem-aware canonicalization
    # function so Go module case sensitivity is preserved at query-build
    # time and PyPI PEP 503 equivalence is honored before OSV ever sees
    # the request. Earlier blanket lowercase collapsed distinct Go modules.
    return dep_identity.canonical_identity(ecosystem, name)


def likely_private(ecosystem: str, name: str) -> bool:
    if ecosystem.lower() != "npm" or not name.startswith("@"):
        return False
    return not any(name.lower().startswith(scope) for scope in _SAFE_PUBLIC_SCOPES)


def profile_queries(profile: dict | None,
                     exclude_repos: set[str] | None = None) -> list[dict]:
    # OSV/dependency alerts are about the USER's project. In the public demo the
    # tech profile is SEEDED with Buddies' own stack (to power dev news), so we
    # must NOT raise alerts for it — drop any dep whose ONLY source repo is the
    # excluded (Buddies) repo. A judge's connected repo brings its own source, so
    # a dep they share with Buddies still gets scanned. Default is demo-aware;
    # callers/tests may pass an explicit set. (See demo_limits.BUDDIES_STACK_SNAPSHOT.)
    if exclude_repos is None:
        exclude_repos = ({demo_limits.DEMO_SEED_REPO}
                         if demo_limits.demo_mode() else set())
    queries: list[dict] = []
    for entry in (profile or {}).get("deps", {}).values():
        ecosystem = str(entry.get("ecosystem") or "")
        name = str(entry.get("name") or "")
        if not ecosystem or not name:
            continue
        identity = _dep_identity(ecosystem, name)
        for source in entry.get("sources") or []:
            version = str(source.get("version") or "").strip()
            repo = str(source.get("repo") or "").strip()
            if not version:
                continue
            queries.append({
                "ecosystem": ecosystem,
                "name": name,
                "version": version,
                "identity": identity,
                "repo_full_name": repo,
                "likely_private": likely_private(ecosystem, name),
            })
    unique: dict[tuple[str, str], dict] = {}
    for query in queries:
        key = (query["identity"], query["version"])
        row = unique.setdefault(key, dict(query, repo_full_names=[]))
        if query["repo_full_name"] and query["repo_full_name"] not in row["repo_full_names"]:
            row["repo_full_names"].append(query["repo_full_name"])
        row.pop("repo_full_name", None)
    rows = list(unique.values())
    if exclude_repos:
        # Drop a dep only when EVERY source repo is excluded (a dep also seen in
        # a non-excluded repo is kept). The `repos` non-empty guard avoids
        # excluding a repo-less query (defensive — seed/connect always set a repo).
        rows = [q for q in rows
                if not (q["repo_full_names"]
                        and set(q["repo_full_names"]) <= exclude_repos)]
    return sorted(rows, key=lambda q: (q["identity"], q["version"]))


def identity_fingerprint(queries: list[dict]) -> str:
    identities = sorted({str(q.get("identity") or "") for q in queries})
    return hashlib.sha256(json.dumps(identities, separators=(",", ":")).encode()).hexdigest()[:24]


def execution_fingerprint(queries: list[dict]) -> str:
    rows = sorted((str(q.get("identity") or ""), str(q.get("version") or ""))
                  for q in queries)
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()[:24]


def preview(user_id: str) -> dict:
    memory._validate_id(user_id, kind="user_id")
    queries = profile_queries(tech_profile.read_profile(user_id))
    token = secrets.token_urlsafe(24)
    entry = {
        "user_id": user_id,
        "queries": queries,
        "identity_fingerprint": identity_fingerprint(queries),
        "execution_fingerprint": execution_fingerprint(queries),
        "created_at": time.time(),
    }
    with _token_lock:
        _evict_tokens_locked()
        _preview_tokens[token] = entry
        _preview_tokens.move_to_end(token)
        while len(_preview_tokens) > _MAX_TOKENS:
            _preview_tokens.popitem(last=False)
    sub = read(user_id)
    return {
        "queries": queries,
        "preview_token": token,
        "identity_fingerprint": entry["identity_fingerprint"],
        "execution_fingerprint": entry["execution_fingerprint"],
        "expires_in_seconds": _TOKEN_TTL_SECONDS,
        "opted_in": bool(sub.get("opted_in")),
        "consented_private_deps": sub.get("consented_private_deps") or [],
    }


def _evict_tokens_locked() -> None:
    now = time.time()
    expired = [token for token, entry in _preview_tokens.items()
               if now - float(entry.get("created_at") or 0) > _TOKEN_TTL_SECONDS]
    for token in expired:
        _preview_tokens.pop(token, None)


def consume_preview(user_id: str, token: str) -> dict:
    memory._validate_id(user_id, kind="user_id")
    with _token_lock:
        _evict_tokens_locked()
        entry = _preview_tokens.pop(token, None)
    if entry is None:
        raise PreviewTokenInvalid("unknown, expired, or already-consumed preview_token")
    if entry.get("user_id") != user_id:
        raise PreviewTokenInvalid("preview_token user_id mismatch")
    current = profile_queries(tech_profile.read_profile(user_id))
    if identity_fingerprint(current) != entry.get("identity_fingerprint"):
        raise PreviewStale("dependency identities changed since preview")
    return entry


def invalidate_tokens(user_id: str) -> None:
    with _token_lock:
        for token in [t for t, e in _preview_tokens.items()
                      if e.get("user_id") == user_id]:
            _preview_tokens.pop(token, None)


def opted_in_user_ids() -> list[str]:
    try:
        items = storage_client.list_prefix("watch_subscriptions/")
    except storage_client.StorageError:
        return []
    users = set()
    checked = set()
    for item in items:
        key = str(item.get("key") or "")
        if key.startswith("watch_subscriptions/") and key.endswith(".json"):
            uid = key[len("watch_subscriptions/"):-5]
            try:
                memory._validate_id(uid, kind="user_id")
            except ValueError:
                continue
            if uid in checked:
                continue
            checked.add(uid)
            if read(uid).get("opted_in"):
                users.add(uid)
    return sorted(users)


def clear_for_tests() -> None:
    with _token_lock:
        _preview_tokens.clear()
    with _deny_lock:
        _opt_out_deny_latch.clear()
