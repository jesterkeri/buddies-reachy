"""P2.3b — npm + PyPI registry adapter.

Flags deprecated / yanked / majorly-behind deps against the user's tech
profile. Writes into the same alerts envelope used by P2.3 (OSV) so the
existing ALERTS tab UI surfaces these without UI changes.

Synthetic advisory IDs use the `REGISTRY-<eco>-<dep>` shape so the row's
osv_primary_id field stays unique against real CVE/GHSA ids. Severity:
deprecated/yanked = critical, >=2 major behind = high, 1 major behind =
medium, else no alert.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

import httpx

import alerts
import dep_identity
import scan_status
import tech_profile
import watch_subscriptions
from rate_limit import SlidingWindowLimiter

NPM_BASE = "https://registry.npmjs.org"
PYPI_BASE = "https://pypi.org/pypi"
TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_QUERIES = 500
SOURCE_ID_NPM = "npm-registry"
SOURCE_ID_PYPI = "pypi-registry"

# Self-protection limits. Neither registry documents a hard rate limit at
# this query volume, but bounded fetch keeps us a polite client.
_npm_limiter = SlidingWindowLimiter(120, 60)
_pypi_limiter = SlidingWindowLimiter(120, 60)
_scan_lock = threading.Lock()
_active_users: set[str] = set()

# semver-ish: leading "v" stripped, only major.minor.patch considered. We
# treat PEP 440 versions the same way for the "majors-behind" check; epoch
# / prerelease tags don't change the major number we compare against.
_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def _read_json(response: httpx.Response) -> Any:
    response.raise_for_status()
    body = response.content
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("registry response exceeded 4 MB cap")
    return response.json()


def _parse_major(version: str | None) -> int | None:
    if not version:
        return None
    match = _VERSION_RE.match(str(version).strip())
    if not match:
        return None
    return int(match.group(1))


def fetch_npm(client: httpx.Client, name: str) -> dict:
    """Return {latest, deprecated, error}. Never raises; errors surface
    via the error field so a single bad package can't fail the batch.

    Bundle 3 r2 MINOR — parsing the response shape lives INSIDE the try
    so a malformed body (e.g. a 200 returning a JSON list) returns an
    error instead of aborting the whole scan with an AttributeError.
    """
    if not _npm_limiter.acquire(time.monotonic() + TIMEOUT_SECONDS):
        return {"error": "rate-limit"}
    try:
        # url-quote the package name; scoped packages (@scope/name) need
        # the @ kept literal but the / must encode to %2F per npm spec.
        encoded = name.replace("/", "%2F")
        data = _read_json(client.get(f"{NPM_BASE}/{encoded}"))
        if not isinstance(data, dict):
            return {"error": "npm response not a JSON object"}
        dist_tags = data.get("dist-tags") or {}
        if not isinstance(dist_tags, dict):
            return {"error": "npm dist-tags not a JSON object"}
        latest = str(dist_tags.get("latest") or "")
        versions = data.get("versions") or {}
        if not isinstance(versions, dict):
            return {"error": "npm versions not a JSON object"}
        latest_meta = versions.get(latest) or {}
        if not isinstance(latest_meta, dict):
            latest_meta = {}
        deprecated = latest_meta.get("deprecated")
    except Exception as exc:
        return {"error": str(exc)[:240]}
    return {
        "latest": latest,
        "deprecated": str(deprecated) if deprecated else "",
    }


def fetch_pypi(client: httpx.Client, name: str) -> dict:
    """Return {latest, yanked, yanked_reason, error}. Never raises.

    Bundle 3 r2 MINOR — parsing inside the try; type-check the response
    shape so a malformed PyPI body doesn't escape as AttributeError.
    """
    if not _pypi_limiter.acquire(time.monotonic() + TIMEOUT_SECONDS):
        return {"error": "rate-limit"}
    try:
        data = _read_json(client.get(f"{PYPI_BASE}/{name}/json"))
        if not isinstance(data, dict):
            return {"error": "pypi response not a JSON object"}
        info = data.get("info") or {}
        if not isinstance(info, dict):
            return {"error": "pypi info not a JSON object"}
        latest = str(info.get("version") or "")
        releases = data.get("releases") or {}
        if not isinstance(releases, dict):
            return {"error": "pypi releases not a JSON object"}
        release_files = releases.get(latest) or []
        if not isinstance(release_files, list):
            release_files = []
        # Coerce each entry — a non-dict entry shouldn't break the
        # yanked-all check.
        release_files = [f for f in release_files if isinstance(f, dict)]
        yanked = bool(release_files) and all(
            bool(f.get("yanked")) for f in release_files)
        yanked_reason = ""
        if yanked:
            # Prefer an explicit reason if any file carries one; PEP 592
            # makes this per-file but reasons usually match within a
            # release.
            for entry in release_files:
                if entry.get("yanked_reason"):
                    yanked_reason = str(entry["yanked_reason"])[:240]
                    break
    except Exception as exc:
        return {"error": str(exc)[:240]}
    return {
        "latest": latest,
        "yanked": yanked,
        "yanked_reason": yanked_reason,
    }


def _severity_for_outdated(eco: str, current: str, latest: str,
                            deprecated: str, yanked: bool) -> tuple[str, str]:
    """Return (severity, reason). 'unknown' severity = no alert."""
    if deprecated:
        return "critical", f"deprecated upstream: {deprecated[:160]}"
    if yanked:
        return "critical", "yanked from PyPI"
    cur_major = _parse_major(current)
    new_major = _parse_major(latest)
    if cur_major is None or new_major is None:
        return "unknown", ""
    diff = new_major - cur_major
    if diff >= 2:
        return "high", f"{diff} major versions behind ({current} -> {latest})"
    if diff == 1:
        return "medium", f"1 major version behind ({current} -> {latest})"
    return "unknown", ""


def _fingerprint(ecosystem: str, name: str) -> str:
    """Deterministic id-per-dep so a re-scan upserts the same row instead
    of creating duplicates. Matches the canonical-identity contract the
    OSV path uses."""
    identity = dep_identity.canonical_identity(ecosystem, name)
    raw = f"REGISTRY|{identity}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _normalize_alert(query: dict, lookup: dict, fetched_at_ms: int,
                     severity: str, reason: str) -> dict:
    fingerprint = _fingerprint(query["ecosystem"], query["name"])
    eco_upper = query["ecosystem"].upper()
    synthetic_id = f"REGISTRY-{eco_upper}-{query['name']}".replace(" ", "_")
    source_url = (
        f"{NPM_BASE}/{query['name'].replace('/', '%2F')}"
        if query["ecosystem"] == "npm"
        else f"https://pypi.org/project/{query['name']}/"
    )
    return {
        "id": fingerprint,
        "fingerprint": fingerprint,
        "osv_primary_id": synthetic_id,
        "aliases": [],
        "ecosystem": query["ecosystem"],
        "dep_name": query["name"],
        "status": "active",
        "source_status": "available",
        "severity": severity,
        "detected_at_ms": fetched_at_ms,
        "updated_at_ms": fetched_at_ms,
        "acked": False,
        "dismissed": False,
        "affected_instances": [{
            "version": query["version"],
            "repo_full_names": query.get("repo_full_names") or [],
            "last_seen_ms": fetched_at_ms,
            "stale": False,
            "severity_per_instance": severity,
        }],
        "source_url": source_url,
        "raw_evidence": {
            "advisory_summary": reason[:4096],
            "latest_upstream": str(lookup.get("latest") or ""),
            "deprecated": str(lookup.get("deprecated") or ""),
            "yanked": bool(lookup.get("yanked")),
            "yanked_reason": str(lookup.get("yanked_reason") or ""),
        },
        "evidence_revisions": [],
        "merge_provenance": [{
            "osv_primary_id": synthetic_id,
            "first_seen_ms": fetched_at_ms,
            "merged_at_ms": fetched_at_ms,
        }],
        "redirected_from": [],
    }


def _coalesce_by_fingerprint(new_rows: list[dict]) -> list[dict]:
    """Bundle 3 r1 MAJOR — _fingerprint is dep-level; if a user has
    react@16 and react@17 the second normalized row would replace the
    first. Coalesce candidates with the same fingerprint by unioning
    affected_instances (one per version) and keeping the highest
    overall severity."""
    by_fp: dict[str, dict] = {}
    for candidate in new_rows:
        fp = candidate["fingerprint"]
        prior = by_fp.get(fp)
        if not prior:
            by_fp[fp] = dict(candidate)
            continue
        # Union affected_instances by version (keep highest per-instance
        # severity if both supply the same version).
        merged_instances: dict[str, dict] = {}
        for instance in (prior.get("affected_instances") or []
                          ) + (candidate.get("affected_instances") or []):
            version = instance.get("version")
            existing = merged_instances.get(version)
            if existing is None:
                merged_instances[version] = dict(instance)
                continue
            existing["repo_full_names"] = sorted(set(
                (existing.get("repo_full_names") or []) +
                (instance.get("repo_full_names") or [])))
            sev_a = str(existing.get("severity_per_instance") or "unknown")
            sev_b = str(instance.get("severity_per_instance") or "unknown")
            if (_SEVERITY_RANK_LOCAL.get(sev_b, 0) >
                    _SEVERITY_RANK_LOCAL.get(sev_a, 0)):
                existing["severity_per_instance"] = sev_b
        prior["affected_instances"] = list(merged_instances.values())
        # Overall severity = max across instances.
        prior_overall = str(prior.get("severity") or "unknown")
        cand_overall = str(candidate.get("severity") or "unknown")
        if (_SEVERITY_RANK_LOCAL.get(cand_overall, 0) >
                _SEVERITY_RANK_LOCAL.get(prior_overall, 0)):
            prior["severity"] = cand_overall
        # Evidence: keep whichever is the higher-severity candidate's.
        if (_SEVERITY_RANK_LOCAL.get(cand_overall, 0) >=
                _SEVERITY_RANK_LOCAL.get(prior_overall, 0)):
            prior["raw_evidence"] = candidate["raw_evidence"]
    return list(by_fp.values())


# Mirror the OSV severity rank locally so we don't import a private from
# watch_loop.
_SEVERITY_RANK_LOCAL = {
    "unknown": 0, "low": 1, "medium": 2, "high": 3, "critical": 4,
}


def scan_user(user_id: str) -> dict:
    """Run a registry scan for one user. Honors the watch_subscriptions
    opt-in / consent contract AND rechecks it under _profile_lock before
    commit (Bundle 3 r1 MAJOR — consent/profile can change between fetch
    and commit; OSV's _phase_b_sync does this and we mirror the pattern).

    NOT single-flight against itself across threads at the source-module
    level — the caller (api.py) is responsible for that. We DO guard
    against the same user_id running two registry scans concurrently in
    one process via _active_users.
    """
    with _scan_lock:
        if user_id in _active_users:
            return {"status": "already_running"}
        _active_users.add(user_id)
    try:
        sub = watch_subscriptions.read(user_id)
        if (watch_subscriptions.is_denied(user_id)
                or not sub.get("opted_in")):
            return {"status": "opted_out"}
        profile = tech_profile.read_profile(user_id)
        all_queries = watch_subscriptions.profile_queries(profile)
        private_opt_ins = set(sub.get("consented_private_deps") or [])
        queries = [
            q for q in all_queries
            if q["ecosystem"] in ("npm", "pypi")
            and (not q.get("likely_private")
                 or q["identity"] in private_opt_ins)
        ][:MAX_QUERIES]
        # Bundle 3 r3 MAJOR — use execution_fingerprint (includes
        # versions) on the FILTERED query set so a same-identity version
        # drift (e.g. react@16 → react@18) is caught. The r1 fix used
        # identity_fingerprint which ignores versions; a user upgrading
        # a dep during the fetch window would still see a stale
        # "react@16 outdated" alert committed.
        expected_execution_fp = watch_subscriptions.execution_fingerprint(
            queries)
        # Bundle 3 r4 MAJOR — DO NOT early-return on empty queries. A
        # user who removed every npm/pypi dep (or withdrew the private-
        # opt-in for all remaining ones) needs prior REGISTRY-* rows to
        # RESOLVE. Skipping the commit block left them active forever.
        # Mirror the KEV r2 fix: when queries is empty, skip the network
        # fetch (no chance of a match) but still enter the commit block
        # below so the resolve loop runs.
        fetched_at = alerts.now_ms()
        npm_ok = pypi_ok = True
        new_rows: list[dict] = []
        # Bundle 3 r1 MAJOR — track which lookups SUCCEEDED. A
        # rate-limited / 5xx / network-error lookup must NOT be allowed
        # to resolve a prior alert; only a successful lookup that
        # returns "no longer flagged" counts as resolution evidence.
        # Bundle 3 r2 MAJOR — fetch ONCE per (ecosystem, name) and expand
        # across all versions of that dep. Previously a per-version loop
        # could see fp marked successful from one version's success while
        # another version's fetch failed, dropping the failed version's
        # affected_instance entry from the upsert. One fetch per dep
        # means a dep is either fully refreshed OR fully preserved.
        by_dep: dict[tuple[str, str], list[dict]] = {}
        for query in queries:
            by_dep.setdefault(
                (query["ecosystem"], query["name"]), []).append(query)
        successful_fps: set[str] = set()
        try:
            with httpx.Client(timeout=TIMEOUT_SECONDS,
                              follow_redirects=False) as client:
                for (eco, name), version_queries in by_dep.items():
                    if eco == "npm":
                        lookup = fetch_npm(client, name)
                        if lookup.get("error"):
                            npm_ok = False
                            continue
                    else:  # pypi
                        lookup = fetch_pypi(client, name)
                        if lookup.get("error"):
                            pypi_ok = False
                            continue
                    successful_fps.add(_fingerprint(eco, name))
                    for query in version_queries:
                        severity, reason = _severity_for_outdated(
                            eco, query["version"],
                            lookup.get("latest") or "",
                            lookup.get("deprecated") or "",
                            bool(lookup.get("yanked")))
                        if severity == "unknown":
                            continue
                        new_rows.append(_normalize_alert(
                            query, lookup, fetched_at, severity, reason))
        finally:
            scan_status.set_source(SOURCE_ID_NPM, available=npm_ok)
            scan_status.set_source(SOURCE_ID_PYPI, available=pypi_ok)

        # Bundle 3 r1 MAJOR — coalesce multi-version-of-same-dep
        # candidates before commit so react@16 + react@17 land as one
        # row with both versions in affected_instances.
        new_rows = _coalesce_by_fingerprint(new_rows)

        # Commit: upsert by fingerprint, leave OSV / KEV rows untouched.
        with tech_profile._profile_lock:
            # Bundle 3 r1 + r3 MAJOR — recheck consent + EXECUTION
            # (identity + version) drift under the lock. Rebuild the
            # filtered query set from the current profile + opt-in to
            # match what `expected_execution_fp` was computed against
            # at fetch time. If the user opted out OR any dep's version
            # changed, abort the commit.
            sub_now = watch_subscriptions.read(user_id)
            if (watch_subscriptions.is_denied(user_id)
                    or not sub_now.get("opted_in")):
                return {"status": "opted_out"}
            profile_now = tech_profile.read_profile(user_id)
            private_opt_ins_now = set(
                sub_now.get("consented_private_deps") or [])
            queries_now = [
                q for q in watch_subscriptions.profile_queries(profile_now)
                if q["ecosystem"] in ("npm", "pypi")
                and (not q.get("likely_private")
                     or q["identity"] in private_opt_ins_now)
            ][:MAX_QUERIES]
            current_execution_fp = watch_subscriptions.execution_fingerprint(
                queries_now)
            if current_execution_fp != expected_execution_fp:
                return {"status": "consent_drift",
                        "expected": expected_execution_fp,
                        "current": current_execution_fp}

            envelope, prev_root = alerts._read_with_meta(user_id)
            if envelope.get("_read_error"):
                return {"status": "failed",
                        "error": envelope["_read_error"]}
            prev_hash = alerts.semantic_hash(envelope)
            prev_commit_id = envelope.get("commit_id") or ""
            rows = {row["fingerprint"]: row
                    for row in envelope.get("alerts") or []}
            new_critical = 0
            added_or_updated = 0
            for candidate in new_rows:
                fp = candidate["fingerprint"]
                prior = rows.get(fp)
                if prior:
                    # Preserve user state; refresh evidence + severity.
                    keep = {k: prior.get(k) for k in (
                        "acked", "acked_at_ms", "dismissed",
                        "dismissed_at_ms", "detected_at_ms")}
                    merged = dict(candidate)
                    merged.update({k: v for k, v in keep.items()
                                   if v is not None})
                    if (prior.get("severity") != candidate["severity"]
                            or prior.get("raw_evidence")
                            != candidate["raw_evidence"]):
                        added_or_updated += 1
                    rows[fp] = merged
                else:
                    rows[fp] = candidate
                    added_or_updated += 1
                    if candidate["severity"] == "critical":
                        new_critical += 1
            # Resolve rows whose dep was successfully re-checked and is
            # no longer flagged. Only touch REGISTRY-prefixed rows.
            # Bundle 3 r1 MAJOR — a row whose dep failed to look up this
            # scan MUST stay active; we have no evidence it's resolved.
            # Bundle 3 r4 MAJOR — if the dep is no longer in the user's
            # CURRENT profile at all (removed dep / withdrew private
            # opt-in), that's stronger evidence than a query success:
            # resolve regardless of successful_fps membership.
            current_dep_fps = {
                _fingerprint(eco, name) for (eco, name) in by_dep.keys()
            }
            seen_fps = {row["fingerprint"] for row in new_rows}
            for fp, row in list(rows.items()):
                synthetic = str(row.get("osv_primary_id") or "")
                if not synthetic.startswith("REGISTRY-"):
                    continue
                if (fp not in current_dep_fps
                        and row.get("status") == "active"):
                    row["status"] = "resolved"
                    row["resolved_at_ms"] = fetched_at
                    continue
                if (fp in successful_fps and fp not in seen_fps
                        and row.get("status") == "active"):
                    row["status"] = "resolved"
                    row["resolved_at_ms"] = fetched_at
            envelope["alerts"] = [alerts._cap_alert(r)
                                   for r in rows.values()]
            commit = alerts.commit_locked(
                user_id, envelope, f"registry-scan-{fetched_at}",
                prev_root=prev_root, prev_hash=prev_hash,
                prev_commit_id=prev_commit_id)
        return {
            "status": "completed",
            "alerts_added": added_or_updated,
            "alerts_total": len(envelope["alerts"]),
            "queries": len(queries),
            "successful_lookups": len(successful_fps),
            "new_critical": new_critical,
            "commit": commit,
        }
    finally:
        with _scan_lock:
            _active_users.discard(user_id)


def clear_for_tests() -> None:
    with _scan_lock:
        _active_users.clear()
