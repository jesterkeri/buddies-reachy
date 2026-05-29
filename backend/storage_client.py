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
