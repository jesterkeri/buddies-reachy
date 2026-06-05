"""Bounded OSV API adapter. Returns source data, never agent prose."""

from __future__ import annotations

import threading
import time
import urllib.parse
from collections import OrderedDict
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import scan_status
from rate_limit import SlidingWindowLimiter

BASE_URL = "https://api.osv.dev"
MAX_QUERIES = 1_000
MAX_PAGES = 5
MAX_DETAIL_FETCHES = 1_000
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
TIMEOUT_SECONDS = 20.0
DETAIL_TTL_SECONDS = 24 * 60 * 60
DETAIL_CACHE_MAX = 500

# Buddies self-protection, not an OSV quota. OSV currently documents no API
# rate limit. The withdrawal lane is separate so detail hydration cannot starve
# lifecycle checks.
_query_limiter = SlidingWindowLimiter(60, 60)
_detail_limiter = SlidingWindowLimiter(120, 60)
_withdrawal_limiter = SlidingWindowLimiter(30, 60)
_detail_lock = threading.Lock()
_detail_cache: "OrderedDict[tuple[str, str], tuple[float, dict]]" = OrderedDict()

_ECOSYSTEMS = {
    "npm": "npm",
    "pypi": "PyPI",
    "crates": "crates.io",
    "gomod": "Go",
}


class OsvVulnerability(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    modified: str | None = None
    withdrawn: str | None = None
    aliases: list[str] = Field(default_factory=list)
    summary: str | None = None
    details: str | None = None
    affected: list[dict[str, Any]] = Field(default_factory=list)
    severity: list[dict[str, Any]] = Field(default_factory=list)
    references: list[dict[str, Any]] = Field(default_factory=list)


def _read_json(response: httpx.Response) -> Any:
    response.raise_for_status()
    body = response.content
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("OSV response exceeded 10 MB cap")
    return response.json()


def _query_payload(query: dict, page_token: str = "") -> dict:
    ecosystem = _ECOSYSTEMS.get(str(query.get("ecosystem") or "").lower())
    if not ecosystem:
        raise ValueError(f"unsupported ecosystem: {query.get('ecosystem')}")
    payload = {
        "package": {"ecosystem": ecosystem, "name": query["name"]},
        "version": query["version"],
    }
    if page_token:
        payload["page_token"] = page_token
    return payload


def _get_detail(client: httpx.Client, advisory_id: str, modified: str) -> dict:
    key = (advisory_id, modified)
    now = time.time()
    with _detail_lock:
        cached = _detail_cache.get(key)
        if cached and now - cached[0] <= DETAIL_TTL_SECONDS:
            _detail_cache.move_to_end(key)
            return dict(cached[1])
    if not _detail_limiter.acquire(time.monotonic() + TIMEOUT_SECONDS):
        raise TimeoutError("OSV detail self-protection deadline hit")
    quoted = urllib.parse.quote(advisory_id, safe="")
    data = OsvVulnerability.model_validate(
        _read_json(client.get(f"{BASE_URL}/v1/vulns/{quoted}"))).model_dump()
    with _detail_lock:
        _detail_cache[key] = (now, data)
        _detail_cache.move_to_end(key)
        while len(_detail_cache) > DETAIL_CACHE_MAX:
            _detail_cache.popitem(last=False)
    return dict(data)


def query_batch(queries: list[dict]) -> list[dict]:
    """Return one aligned result per query with an explicit conclusive status."""
    if len(queries) > MAX_QUERIES:
        return [dict(query=q, status="EXCEEDS_CAP", vulns=[]) for q in queries]

    output = [dict(query=q, status="MALFORMED", vulns=[]) for q in queries]
    active: list[tuple[int, dict, str]] = []
    for idx, query in enumerate(queries):
        try:
            active.append((idx, _query_payload(query), ""))
            output[idx]["status"] = "SUCCESS"
        except (KeyError, ValueError):
            pass
    if not active:
        return output

    refs_by_index: dict[int, dict[str, str]] = {idx: {} for idx, _, _ in active}
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            for page in range(MAX_PAGES):
                if not active:
                    break
                if not _query_limiter.acquire(time.monotonic() + TIMEOUT_SECONDS):
                    for idx, _, _ in active:
                        output[idx]["status"] = "TIMEOUT"
                    break
                raw = _read_json(client.post(
                    f"{BASE_URL}/v1/querybatch",
                    json={"queries": [payload for _, payload, _ in active]}))
                results = raw.get("results") if isinstance(raw, dict) else None
                if not isinstance(results, list) or len(results) != len(active):
                    raise ValueError("OSV querybatch result count mismatch")
                next_active = []
                for (idx, _, _), result in zip(active, results):
                    if not isinstance(result, dict):
                        output[idx]["status"] = "MALFORMED"
                        continue
                    for ref in result.get("vulns") or []:
                        if isinstance(ref, dict) and ref.get("id"):
                            refs_by_index[idx][str(ref["id"])] = str(ref.get("modified") or "")
                        else:
                            output[idx]["status"] = "MALFORMED"
                    token = str(result.get("next_page_token") or "")
                    if token:
                        if page + 1 >= MAX_PAGES:
                            output[idx]["status"] = "INCOMPLETE_PAGINATION"
                        else:
                            next_active.append((idx, _query_payload(queries[idx], token), token))
                active = next_active

            detail_count = 0
            detail_results: dict[tuple[str, str], dict | None] = {}
            for idx, refs in refs_by_index.items():
                if output[idx]["status"] not in {"SUCCESS", "INCOMPLETE_PAGINATION"}:
                    continue
                for advisory_id, modified in refs.items():
                    key = (advisory_id, modified)
                    if key not in detail_results:
                        detail_count += 1
                        if detail_count > MAX_DETAIL_FETCHES:
                            output[idx]["status"] = "DETAIL_FETCH_FAILED"
                            break
                        try:
                            detail_results[key] = _get_detail(client, advisory_id, modified)
                        except Exception:
                            detail_results[key] = None
                    detail = detail_results[key]
                    if detail is None:
                        output[idx]["status"] = "DETAIL_FETCH_FAILED"
                        break
                    output[idx]["vulns"].append(dict(detail))
        scan_status.set_source("osv", available=True)
        return output
    except Exception as exc:
        scan_status.set_source("osv", available=False, error=str(exc))
        for row in output:
            if row["status"] == "SUCCESS":
                row["status"] = "UNAVAILABLE"
                row["vulns"] = []
        return output


def fetch_for_withdrawal_check(advisory_id: str) -> dict:
    """Always hit OSV. A 404 is diagnostic only and never means withdrawn."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    if not _withdrawal_limiter.acquire(deadline):
        return {"status": "TIMEOUT"}
    quoted = urllib.parse.quote(advisory_id, safe="")
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = client.get(f"{BASE_URL}/v1/vulns/{quoted}")
        if response.status_code == 404:
            return {"status": "MISSING"}
        data = OsvVulnerability.model_validate(_read_json(response)).model_dump()
        return {"status": "SUCCESS", "vuln": data}
    except Exception as exc:
        return {"status": "UNAVAILABLE", "error": str(exc)[:240]}


def source_url(advisory_id: str) -> str:
    return "https://osv.dev/vulnerability/" + urllib.parse.quote(advisory_id, safe="")
