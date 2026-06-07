"""P2.3d — CISA KEV (Known Exploited Vulnerabilities) news watch.

Pulls the full KEV JSON feed (no outbound profile terms — privacy-safe)
and alias-matches each entry's vendorProject + product against the
user's tech_profile.services. Writes alerts into the same envelope as
the OSV + registry sources so the existing ALERTS tab surfaces them.

Synthetic id format: `KEV-<cveID>`. Severity: always "high" by default
because the KEV list itself is the curation — these are known exploited.
Critical only if the CVE is also in the user's OSV alerts (deferred to
v2). v1 keeps it simple: KEV match = high.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Any

import httpx

import alerts
import scan_status
import tech_profile
import watch_subscriptions
from rate_limit import SlidingWindowLimiter

KEV_URL = ("https://www.cisa.gov/sites/default/files/feeds/"
           "known_exploited_vulnerabilities.json")
SOURCE_ID = "cisa-kev"
TIMEOUT_SECONDS = 20.0
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_KEV_ENTRIES = 5_000
MAX_MATCHES_PER_USER = 200

# CISA refreshes KEV daily. Our self-protection limit is per-process, not
# a CISA-imposed rate limit.
_feed_limiter = SlidingWindowLimiter(10, 60)
_scan_lock = threading.Lock()
_active_users: set[str] = set()

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def fetch_feed(client: httpx.Client) -> tuple[list[dict], str | None]:
    """Return (entries, error). On error, entries=[]; caller marks the
    scan_status as unavailable."""
    if not _feed_limiter.acquire(time.monotonic() + TIMEOUT_SECONDS):
        return [], "rate-limit"
    try:
        response = client.get(KEV_URL)
        response.raise_for_status()
        body = response.content
        if len(body) > MAX_RESPONSE_BYTES:
            return [], "feed exceeded 10 MB cap"
        data = response.json()
    except Exception as exc:
        return [], str(exc)[:240]
    if not isinstance(data, dict):
        return [], "feed not a JSON object"
    raw = data.get("vulnerabilities") or []
    if not isinstance(raw, list):
        return [], "feed vulnerabilities not a list"
    return raw[:MAX_KEV_ENTRIES], None


def _service_aliases(profile: dict | None) -> dict[str, dict]:
    """{service_name: {tokens: set[str], inferred: bool}}. v1 just uses
    the service name itself as a token. Curated alias maps (e.g. 'pg' →
    'postgres') can land in v1.1."""
    out: dict[str, dict] = {}
    for name, entry in ((profile or {}).get("services") or {}).items():
        if not isinstance(entry, dict):
            continue
        clean = str(name or "").strip().lower()
        if not clean:
            continue
        tokens = _tokenize(clean)
        if not tokens:
            continue
        out[clean] = {"tokens": tokens, "inferred": bool(entry.get("inferred"))}
    return out


def _entry_matches(entry: dict, aliases: dict[str, dict]) -> list[str]:
    """Return the list of profile-service names that this KEV entry
    matches. Match = any service token appears in the tokenized
    vendorProject + product. Case-insensitive."""
    if not aliases:
        return []
    haystack = _tokenize(
        f"{entry.get('vendorProject') or ''} {entry.get('product') or ''}")
    if not haystack:
        return []
    return [name for name, meta in aliases.items()
            if meta["tokens"] & haystack]


def _fingerprint(cve_id: str, service_name: str) -> str:
    raw = f"KEV|{cve_id}|{service_name}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _normalize_alert(entry: dict, service_name: str,
                     fetched_at_ms: int) -> dict:
    cve = str(entry.get("cveID") or "").strip()
    fingerprint = _fingerprint(cve, service_name)
    return {
        "id": fingerprint,
        "fingerprint": fingerprint,
        "osv_primary_id": f"KEV-{cve}",
        "aliases": [cve],
        "ecosystem": "service",
        "dep_name": service_name,
        "status": "active",
        "source_status": "available",
        "severity": "high",
        "detected_at_ms": fetched_at_ms,
        "updated_at_ms": fetched_at_ms,
        "acked": False,
        "dismissed": False,
        "affected_instances": [{
            "version": "n/a",
            "repo_full_names": [],
            "last_seen_ms": fetched_at_ms,
            "stale": False,
            "severity_per_instance": "high",
        }],
        "source_url": f"https://nvd.nist.gov/vuln/detail/{cve}",
        "raw_evidence": {
            "advisory_summary": str(
                entry.get("vulnerabilityName")
                or entry.get("shortDescription") or "")[:4096],
            "vendor_project": str(entry.get("vendorProject") or ""),
            "product": str(entry.get("product") or ""),
            "date_added": str(entry.get("dateAdded") or ""),
            "due_date": str(entry.get("dueDate") or ""),
        },
        "evidence_revisions": [],
        "merge_provenance": [{
            "osv_primary_id": f"KEV-{cve}",
            "first_seen_ms": fetched_at_ms,
            "merged_at_ms": fetched_at_ms,
        }],
        "redirected_from": [],
    }


def scan_user(user_id: str) -> dict:
    """Run a KEV scan for one user. Honors opt-in; if not opted in,
    short-circuits. Does NOT send the profile terms outbound — the feed
    is fetched whole and matched in-process."""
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
        initial_aliases = _service_aliases(profile)
        # Bundle 3 r2 MAJOR — DO NOT early-return on empty aliases.
        # A user who removed all services should have prior KEV rows
        # RESOLVED, which only happens if we proceed to the commit
        # block. Skip the network fetch when initial_aliases is empty
        # (no chance of a match anyway) but still enter the commit
        # block.

        fetched_at = alerts.now_ms()
        entries: list[dict] = []
        error: str | None = None
        if initial_aliases:
            try:
                with httpx.Client(timeout=TIMEOUT_SECONDS,
                                  follow_redirects=False) as client:
                    entries, error = fetch_feed(client)
            except Exception as exc:
                entries, error = [], str(exc)[:240]
        scan_status.set_source(SOURCE_ID, available=error is None,
                               error=error or "")
        if error:
            return {"status": "failed", "error": error,
                    "feed_entries": 0, "matches": 0}

        with tech_profile._profile_lock:
            # Bundle 3 r1 MAJOR — recheck consent under the lock.
            sub_now = watch_subscriptions.read(user_id)
            if (watch_subscriptions.is_denied(user_id)
                    or not sub_now.get("opted_in")):
                return {"status": "opted_out"}
            # Bundle 3 r2 MAJOR — rebuild the alias set from the CURRENT
            # profile under the lock and match the feed against it. The
            # previous design fingerprinted dep_queries, missing
            # service-only changes; matching against the current alias
            # set inside the lock makes that drift impossible.
            profile_now = tech_profile.read_profile(user_id)
            aliases_now = _service_aliases(profile_now)
            # Bundle 3 r3 MAJOR — empty-to-nonempty service drift. If we
            # SKIPPED the feed fetch because initial_aliases was empty
            # but the user added services before we acquired the lock,
            # `entries` is empty AND `aliases_now` is non-empty. The
            # resolve loop would then mark every prior KEV row resolved
            # WITHOUT any feed evidence. Abort instead; the next
            # scheduled scan will fetch the feed and catch up.
            if aliases_now and not initial_aliases:
                return {"status": "consent_drift",
                        "reason": "services added during fetch window; "
                                  "no feed evidence available this scan"}
            matches: list[tuple[str, dict]] = []
            if aliases_now:
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    cve = str(entry.get("cveID") or "").strip()
                    if not cve:
                        continue
                    matched = _entry_matches(entry, aliases_now)
                    for service_name in matched:
                        matches.append((service_name, entry))
                        if len(matches) >= MAX_MATCHES_PER_USER:
                            break
                    if len(matches) >= MAX_MATCHES_PER_USER:
                        break
            new_rows = [_normalize_alert(entry, service, fetched_at)
                        for service, entry in matches]

            envelope, prev_root = alerts._read_with_meta(user_id)
            if envelope.get("_read_error"):
                return {"status": "failed",
                        "error": envelope["_read_error"]}
            prev_hash = alerts.semantic_hash(envelope)
            prev_commit_id = envelope.get("commit_id") or ""
            rows = {row["fingerprint"]: row
                    for row in envelope.get("alerts") or []}
            added_or_updated = 0
            new_critical = 0
            for candidate in new_rows:
                fp = candidate["fingerprint"]
                prior = rows.get(fp)
                if prior:
                    keep = {k: prior.get(k) for k in (
                        "acked", "acked_at_ms", "dismissed",
                        "dismissed_at_ms", "detected_at_ms")}
                    merged = dict(candidate)
                    merged.update({k: v for k, v in keep.items()
                                   if v is not None})
                    if prior.get("raw_evidence") != candidate["raw_evidence"]:
                        added_or_updated += 1
                    rows[fp] = merged
                else:
                    rows[fp] = candidate
                    added_or_updated += 1
                    if candidate["severity"] == "critical":
                        new_critical += 1
            # Resolve KEV rows whose CVE no longer matches the profile.
            seen_fps = {row["fingerprint"] for row in new_rows}
            for fp, row in list(rows.items()):
                synthetic = str(row.get("osv_primary_id") or "")
                if not synthetic.startswith("KEV-"):
                    continue
                if fp not in seen_fps and row.get("status") == "active":
                    row["status"] = "resolved"
                    row["resolved_at_ms"] = fetched_at
            envelope["alerts"] = [alerts._cap_alert(r)
                                   for r in rows.values()]
            commit = alerts.commit_locked(
                user_id, envelope, f"kev-scan-{fetched_at}",
                prev_root=prev_root, prev_hash=prev_hash,
                prev_commit_id=prev_commit_id)
        return {
            "status": "completed",
            "feed_entries": len(entries),
            "matches": len(matches),
            "alerts_added": added_or_updated,
            "new_critical": new_critical,
            "commit": commit,
        }
    finally:
        with _scan_lock:
            _active_users.discard(user_id)


def clear_for_tests() -> None:
    with _scan_lock:
        _active_users.clear()
