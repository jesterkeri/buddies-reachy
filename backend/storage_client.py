"""HTTP client for the storage sidecar (P1.4).

Everything that needs persistence (memory.py / DELETE endpoint / END summarizer)
goes through this module. The sidecar hides whether the backend is local-FS
(Phase 1) or real 0G Storage (Phase 1.4b), so callers never branch.

Ciphertext in / ciphertext out — encryption is upstream (memory.py owns the
root key per plan v4 §4.1). The sidecar moves bytes; it doesn't peek.

Errors raise `StorageError`. Network unreachable surfaces as a distinct
`SidecarUnreachable` so callers can degrade gracefully ("memory layer offline").
"""

import base64
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request

SIDECAR_URL = os.environ.get("BUDDIES_SIDECAR_URL", "http://localhost:3007")


class StorageError(Exception):
    pass


class SidecarUnreachable(StorageError):
    pass


class NotFound(StorageError):
    pass


class StaleVersion(StorageError):
    """P2.4 v2 — /cas-put precondition failed. The current pointer's
    root_hash doesn't match expected_root_hash. Caller should re-read +
    re-merge + retry."""

    def __init__(self, current_root_hash: str | None):
        super().__init__(f"stale (current={current_root_hash})")
        self.current_root_hash = current_root_hash


class AmbiguousCommitError(StorageError):
    """P2.4 v2 — /cas-put HTTP failed AFTER the rename may have succeeded.
    The caller MUST re-read the current pointer and disambiguate:

      current == candidate_root_hash → commit succeeded, response lost.
      current == previous_root_hash  → nothing committed; safe to retry.
      else                           → another writer raced ahead; stale.

    Carries the candidate_root_hash so the caller can compare without
    re-encrypting (which would produce different bytes under AES-GCM's
    fresh-nonce contract).
    """

    def __init__(self, candidate_root_hash: str, detail: str = ""):
        super().__init__(
            f"ambiguous commit (candidate={candidate_root_hash}): {detail}"
        )
        self.candidate_root_hash = candidate_root_hash
        self.detail = detail


class PointerCorrupt(StorageError):
    """P2.4 v2 — sidecar refused to read/write the pointer file because it
    fails shape validation. Manual recovery required (see
    docs/SIDECAR_RECOVERY.md)."""

    pass


def _post(path: str, body: dict, *, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(
        f"{SIDECAR_URL}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("error", "")
        except Exception:
            detail = ""
        if e.code == 404:
            raise NotFound(detail or "not found") from e
        raise StorageError(f"HTTP {e.code} {path}: {detail}") from e
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise SidecarUnreachable(f"{SIDECAR_URL} unreachable: {e}") from e


def _get(path: str, *, timeout: float = 30.0) -> dict | list:
    try:
        with urllib.request.urlopen(f"{SIDECAR_URL}{path}", timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("error", "")
        except Exception:
            detail = ""
        if e.code == 404:
            raise NotFound(detail or "not found") from e
        raise StorageError(f"HTTP {e.code} {path}: {detail}") from e
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise SidecarUnreachable(f"{SIDECAR_URL} unreachable: {e}") from e


# ── Public API (same shape as the future 0G backend) ─────────────────────

def put(ciphertext: bytes, *, logical_key: str | None = None,
        content_type: str = "application/octet-stream") -> str:
    """Upload bytes. Returns root_hash."""
    res = _post("/put", {
        "ciphertext_b64": base64.b64encode(ciphertext).decode(),
        "content_type": content_type,
        "logical_key": logical_key,
    })
    return res["root_hash"]


def get(root_hash: str) -> bytes | None:
    """Fetch bytes by root_hash. Returns None if not found."""
    try:
        res = _get(f"/get/{root_hash}")
    except NotFound:
        return None
    return base64.b64decode(res["ciphertext_b64"])


def delete(root_hash: str) -> str:
    """Delete or unpin. Returns the status string ('deleted' or 'unpinned')."""
    req = urllib.request.Request(
        f"{SIDECAR_URL}/delete-or-unpin/{root_hash}", method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())["status"]
    except urllib.error.HTTPError as e:
        raise StorageError(f"delete HTTP {e.code}") from e
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise SidecarUnreachable(f"{SIDECAR_URL} unreachable: {e}") from e


def head(root_hash: str) -> bool:
    req = urllib.request.Request(
        f"{SIDECAR_URL}/head/{root_hash}", method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status == 200
    except urllib.error.HTTPError as e:
        return e.code == 200
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise SidecarUnreachable(f"{SIDECAR_URL} unreachable: {e}") from e


def list_prefix(prefix: str) -> list[dict]:
    """Return objects whose logical_key starts with `prefix`. Newest first."""
    qs = urllib.parse.urlencode({"prefix": prefix})
    res = _get(f"/list?{qs}")
    return res if isinstance(res, list) else []


def health() -> dict:
    return _get("/health")


# ── P2.4 v2: CAS layer ───────────────────────────────────────────────────

def compute_root_hash(ciphertext: bytes) -> str:
    """Compute the root_hash the sidecar will assign to these exact bytes.

    The sidecar's local backend hashes raw decoded ciphertext with sha256
    (see sidecar/backends/local.mjs put()). AES-GCM's fresh-nonce contract
    means the caller can't recover the candidate hash by re-encrypting,
    so Python computes the hash from the bytes IT sends and stashes it
    for AmbiguousCommitError disambiguation.

    Pinned by test_compute_root_hash_matches_sidecar.
    """
    return hashlib.sha256(ciphertext).hexdigest()


def get_current(logical_key: str) -> str | None:
    """Read the sidecar's current pointer for logical_key. Returns the
    root_hash, or None if no prior version. Raises PointerCorrupt on a
    corrupt pointer file (operator must repair before next CAS)."""
    try:
        res = _post("/current", {"logical_key": logical_key})
    except StorageError as exc:
        msg = str(exc)
        if "pointer_corrupt" in msg:
            raise PointerCorrupt(msg) from exc
        raise
    if not isinstance(res, dict):
        raise StorageError(f"/current returned non-object: {res!r}")
    return res.get("root_hash")


def cas_put(
    logical_key: str,
    ciphertext: bytes,
    *,
    expected_root_hash: str | None,
    content_type: str = "application/octet-stream",
) -> str:
    """Compare-and-swap PUT against the sidecar pointer.

    On precondition success, returns the new root_hash. The caller can
    verify it equals compute_root_hash(ciphertext); they must match by
    construction (content-addressed storage + deterministic sidecar hash).

    Raises:
        StaleVersion(current_root_hash) on 409 — pointer moved since read.
        AmbiguousCommitError on 500 ambiguous_commit — pointer write may
            or may not have committed; caller re-reads to disambiguate.
        PointerCorrupt on 500 pointer_corrupt — operator repair required.
        StorageError on other failures.
    """
    body = {
        "logical_key": logical_key,
        "expected_root_hash": expected_root_hash,
        "content_type": content_type,
        "ciphertext_b64": base64.b64encode(ciphertext).decode(),
    }
    req = urllib.request.Request(
        f"{SIDECAR_URL}/cas-put",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as r:
            res = json.loads(r.read())
            return res["root_hash"]
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read())
        except Exception:
            payload = {}
        code = (payload.get("error") or "").strip()
        if exc.code == 409 and code == "stale":
            raise StaleVersion(payload.get("current_root_hash")) from exc
        if exc.code == 500 and code == "ambiguous_commit":
            raise AmbiguousCommitError(
                compute_root_hash(ciphertext),
                payload.get("detail", ""),
            ) from exc
        if exc.code == 500 and code == "pointer_corrupt":
            raise PointerCorrupt(payload.get("detail", "")) from exc
        raise StorageError(
            f"HTTP {exc.code} /cas-put: {payload.get('error') or ''}"
        ) from exc
    except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
        raise SidecarUnreachable(f"{SIDECAR_URL} unreachable: {exc}") from exc
