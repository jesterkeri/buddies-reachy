"""Two-phase OSV scan coordinator for P2.3."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
import uuid

import alerts
import channel
import dep_identity
import receipts
import scan_status
import tech_profile
import triggers
import watch_checkpoint
import watch_subscriptions
from watch_sources import osv
from watch_sources import registry as registry_source
from watch_sources import kev as kev_source

_STRIPED_LOCKS = [asyncio.Lock() for _ in range(64)]
_in_flight_lock = asyncio.Lock()
_in_flight_scans: set[str] = set()
_in_flight_source_scans: set[tuple[str, str]] = set()
_active_tasks: set[asyncio.Task] = set()
# Codex r2 M5 — keyed by (user_id, fingerprint) so common advisories across
# users can't contaminate one another's withdrawal-poll cursor. The
# operational checkpoint file (watch_checkpoint.py) is the durable record;
# this dict is a hot cache rebuilt from the file each phase A.
# v1 single-user — no LRU bound (Codex r4 MINOR-3). Multi-tenant v2+ will
# need per-user purge on opt-out + a global cap to avoid unbounded growth.
_withdrawal_check_log: dict[tuple[str, str], int] = {}
# When both locks are needed, acquire tech_profile._profile_lock first.
_withdrawal_check_log_lock = threading.Lock()

_SEVERITY_RANK = {"unknown": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_STATUS_RANK = {"active": 0, "resolved": 1, "withdrawn": 2}
_MIN_WATCH_INTERVAL_SEC = 60

# Bundle 3 r1 MAJOR — the OSV scan's resolve loop and withdrawal-check
# selection used to touch EVERY active alert, including REGISTRY-* and
# KEV-* rows owned by the other watch_sources modules. A registry-flagged
# react@16.0.0 could get resolved by an OSV success on that dep+version,
# and KEV rows could get their source_status flipped by an OSV vuln
# fetch. Gate both surfaces to OSV-owned rows only.
_NON_OSV_PREFIXES = ("REGISTRY-", "KEV-")


def _is_osv_row(row: dict) -> bool:
    primary = str(row.get("osv_primary_id") or "")
    return bool(primary) and not primary.startswith(_NON_OSV_PREFIXES)

# Codex r5 CRITICAL — dep identity normalization lives in dep_identity so
# every site (profile_queries, _fingerprint, _merge_existing_collisions,
# candidate-loop alias check) shares one contract. Local re-exports keep
# existing test imports working.
_normalize_dep_name = dep_identity.normalize_dep_name
_canonical_identity = dep_identity.canonical_identity


def purge_user_state(user_id: str) -> tuple[int, str | None]:
    """Drop a user's hot-cache entries AND their on-disk checkpoint file.
    Called from watch_subscriptions.durable_opt_out so re-opting in doesn't
    reuse stale withdrawal scheduling timestamps. Safe to call on a
    never-seen user_id.

    Returns (entries_dropped, checkpoint_error). checkpoint_error is the
    string form of any non-FileNotFoundError raised by the unlink, or None
    on success. Caller is responsible for logging / auditing the error.
    Codex r5 MINOR-1 + MINOR-2: hold _profile_lock around the checkpoint
    write (the contract write_locked documents) and surface failures
    instead of silently swallowing them.
    """
    entries_dropped = 0
    checkpoint_error: str | None = None
    with tech_profile._profile_lock:
        with _withdrawal_check_log_lock:
            keys = [key for key in _withdrawal_check_log if key[0] == user_id]
            for key in keys:
                _withdrawal_check_log.pop(key, None)
                entries_dropped += 1
        try:
            watch_checkpoint.write_locked(user_id, {})
        except Exception as exc:
            checkpoint_error = str(exc)[:240]
    return entries_dropped, checkpoint_error


class ScanAlreadyRunning(Exception):
    pass


class ScanConsentDrift(Exception):
    pass


def user_lock(user_id: str) -> asyncio.Lock:
    digest = hashlib.sha256(user_id.encode()).digest()
    return _STRIPED_LOCKS[int.from_bytes(digest[:4], "big") % len(_STRIPED_LOCKS)]


def _severity(vuln: dict) -> tuple[str, str]:
    vectors = []
    for affected in vuln.get("affected") or []:
        vectors.extend(affected.get("severity") or [])
    vectors.extend(vuln.get("severity") or [])
    textual = [
        str((vuln.get("database_specific") or {}).get("severity") or "").lower()
    ]
    for affected in vuln.get("affected") or []:
        textual.append(str(
            (affected.get("ecosystem_specific") or {}).get("severity") or "").lower())
    vector = ""
    score = 0.0
    for row in vectors:
        text = str(row.get("score") or "")
        vector = vector or text
        try:
            if text.upper().startswith("CVSS:"):
                import cvss
                for class_name in ("CVSS4", "CVSS3", "CVSS2"):
                    cls = getattr(cvss, class_name, None)
                    if cls is None:
                        continue
                    try:
                        score = max(score, float(cls(text).scores()[0]))
                        break
                    except Exception:
                        continue
        except Exception:
            pass
    text_scores = {
        "critical": 9, "high": 7, "medium": 4, "moderate": 4, "low": 0.1,
    }
    for label in textual:
        if label in text_scores:
            score = max(score, text_scores[label])
    if score >= 9:
        return "critical", vector
    if score >= 7:
        return "high", vector
    if score >= 4:
        return "medium", vector
    if score > 0:
        return "low", vector
    return "unknown", vector


def _fingerprint(vuln: dict, query: dict) -> str:
    identity = _canonical_identity(query.get("ecosystem"), query.get("name"))
    raw = "|".join((str(vuln.get("id") or ""), identity))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _normalize_alert(vuln: dict, query: dict, fetched_at_ms: int) -> dict:
    severity, vector = _severity(vuln)
    affected = vuln.get("affected") or []
    ranges = []
    for row in affected[:20]:
        candidate = {
            "package": row.get("package") or {},
            "ranges": row.get("ranges") or [],
            "versions": row.get("versions") or [],
        }
        if len(json.dumps(ranges + [candidate], separators=(",", ":"))) > 8192:
            break
        ranges.append(candidate)
    fingerprint = _fingerprint(vuln, query)
    return {
        "id": fingerprint,
        "fingerprint": fingerprint,
        "osv_primary_id": vuln["id"],
        "aliases": sorted(set(vuln.get("aliases") or []))[:256],
        "ecosystem": query["ecosystem"],
        "dep_name": query["name"],
        "status": "active",
        "source_status": "available",
        "severity": severity,
        "detected_at_ms": fetched_at_ms,
        "updated_at_ms": fetched_at_ms,
        # Cursor tracked separately in watch_checkpoint blob (Codex r2 M3).
        "acked": False,
        "dismissed": False,
        "affected_instances": [{
            "version": query["version"],
            "repo_full_names": query.get("repo_full_names") or [],
            "last_seen_ms": fetched_at_ms,
            "stale": False,
            "severity_per_instance": severity,
        }],
        "source_url": osv.source_url(vuln["id"]),
        "raw_evidence": {
            "advisory_summary": str(vuln.get("summary") or vuln.get("details") or "")[:4096],
            "affected_ranges": ranges,
            "range_count": len(affected),
            "severity_vector": vector,
            "modified": vuln.get("modified"),
        },
        "evidence_revisions": [],
        "merge_provenance": [{
            "osv_primary_id": vuln["id"],
            "first_seen_ms": fetched_at_ms,
            "merged_at_ms": fetched_at_ms,
        }],
        "redirected_from": [],
    }


def _evidence_signature(row: dict) -> str:
    payload = {
        "osv_primary_id": row.get("osv_primary_id"),
        "aliases": sorted(row.get("aliases") or []),
        "ecosystem": row.get("ecosystem"),
        "dep_name": row.get("dep_name"),
        "severity": row.get("severity"),
        "source_status": row.get("source_status"),
        "source_url": row.get("source_url"),
        "raw_evidence": row.get("raw_evidence") or {},
        "affected_instances": sorted(({
            "version": item.get("version"),
            "repo_full_names": sorted(item.get("repo_full_names") or []),
            "stale": bool(item.get("stale")),
            "severity_per_instance": item.get("severity_per_instance"),
        } for item in row.get("affected_instances") or []),
            key=lambda item: str(item.get("version") or "")),
    }
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _merge_alert(existing: dict, candidate: dict) -> tuple[dict, bool, bool]:
    if existing.get("status") == "withdrawn":
        return existing, False, False
    old_severity = str(existing.get("severity") or "unknown")
    reopened = existing.get("status") == "resolved"
    user_state = {
        key: existing.get(key) for key in
        ("acked", "acked_at_ms", "dismissed", "dismissed_at_ms")
    }
    merged = dict(existing)
    by_version = {
        row.get("version"): dict(row)
        for row in existing.get("affected_instances") or []
    }
    for row in candidate.get("affected_instances") or []:
        by_version[row.get("version")] = row
    merged.update(candidate)
    merged["detected_at_ms"] = existing.get("detected_at_ms") or candidate["detected_at_ms"]
    merged["affected_instances"] = list(by_version.values())
    merged["severity"] = max(
        (str(row.get("severity_per_instance") or "unknown")
         for row in merged["affected_instances"]),
        key=lambda value: _SEVERITY_RANK.get(value, 0),
        default="unknown",
    )
    merged["aliases"] = sorted(set((existing.get("aliases") or []) +
                                   (candidate.get("aliases") or [])))[:256]
    merged["redirected_from"] = sorted(set(
        (existing.get("redirected_from") or []) +
        (candidate.get("redirected_from") or [])))
    changed = _evidence_signature(existing) != _evidence_signature(merged)
    if not changed and not reopened:
        return existing, False, False
    revisions = list(existing.get("evidence_revisions") or [])
    if changed and existing.get("raw_evidence"):
        revisions.append({
            "fetched_at_ms": int(existing.get("updated_at_ms") or 0),
            "raw_evidence": existing.get("raw_evidence"),
        })
    merged["evidence_revisions"] = revisions[-8:]
    if reopened:
        merged["reopened_at_ms"] = candidate["updated_at_ms"]
        merged["reopen_count"] = int(existing.get("reopen_count") or 0) + 1
    escalated = _SEVERITY_RANK.get(candidate["severity"], 0) > _SEVERITY_RANK.get(old_severity, 0)
    if reopened or escalated:
        merged["acked"] = False
        merged["dismissed"] = False
    else:
        merged.update(user_state)
    provenance = {
        str(row.get("osv_primary_id") or ""): dict(row)
        for row in existing.get("merge_provenance") or []
        if row.get("osv_primary_id")
    }
    for row in candidate.get("merge_provenance") or []:
        advisory_id = str(row.get("osv_primary_id") or "")
        if not advisory_id:
            continue
        prior = provenance.get(advisory_id)
        if prior:
            row = dict(row)
            row["first_seen_ms"] = prior.get("first_seen_ms") or row.get("first_seen_ms")
        provenance[advisory_id] = dict(row)
    merged["merge_provenance"] = list(provenance.values())[-32:]
    return merged, changed, reopened or escalated


def _merge_existing_collisions(rows: dict) -> tuple[dict, list[dict]]:
    """Pre-pass merge of pre-existing alias-collision components.

    Two existing alerts under different advisory ids (e.g. one stored as
    GHSA-X, one as CVE-X) merge so a subsequent candidate hitting either id
    doesn't orphan the other. Codex r1 review M2 introduced this; Codex r2
    found three real bugs:
      - C1: union-find keys must be SCOPED to (ecosystem, dep_name).
        Otherwise different packages sharing a supply-chain CVE collapse.
      - C2: winner must reconcile lifecycle status. Picking the oldest
        detected_at_ms regardless of status can leave a withdrawn winner
        absorbing an active alias.
      - M2: status, source_status, raw_evidence, updated_at_ms, and
        evidence_revisions must merge; same-version instances must union
        repo_full_names rather than replace.
    """
    if not rows:
        return rows, []

    # Group by (ecosystem, normalized dep_name) FIRST; collisions only
    # form within a group. Two lodash alerts can collide; a lodash alert
    # and a different package's alert sharing a CVE id cannot. Codex r4
    # CRITICAL — normalization is ecosystem-aware so Go module case
    # sensitivity is preserved while PyPI PEP 503 equivalence is honored.
    by_dep: dict[str, dict] = {}
    for fp, row in rows.items():
        eco = str(row.get("ecosystem") or "")
        key = _canonical_identity(eco, str(row.get("dep_name") or ""))
        by_dep.setdefault(key, {})[fp] = row

    merged: dict[str, dict] = {}
    audit: list[dict] = []
    for group_rows in by_dep.values():
        if len(group_rows) == 1:
            fp = next(iter(group_rows))
            merged[fp] = group_rows[fp]
            continue
        seen_id_to_fps: dict[str, list[str]] = {}
        for fp, row in group_rows.items():
            candidate_ids = {str(row.get("osv_primary_id") or "")}
            candidate_ids.update(str(a) for a in (row.get("aliases") or []))
            candidate_ids.update(str(r) for r in (row.get("redirected_from") or []))
            candidate_ids.discard("")
            for advisory_id in candidate_ids:
                seen_id_to_fps.setdefault(advisory_id, []).append(fp)

        parent: dict[str, str] = {fp: fp for fp in group_rows}

        def find(fp: str) -> str:
            root = fp
            while parent[root] != root:
                root = parent[root]
            while parent[fp] != root:
                parent[fp], fp = root, parent[fp]
            return root

        for fps in seen_id_to_fps.values():
            first = fps[0]
            for other in fps[1:]:
                r1, r2 = find(first), find(other)
                if r1 != r2:
                    parent[r1] = r2

        components: dict[str, list[str]] = {}
        for fp in group_rows:
            components.setdefault(find(fp), []).append(fp)

        for fps in components.values():
            if len(fps) == 1:
                merged[fps[0]] = group_rows[fps[0]]
                continue
            # Winner selection (Codex r2 C2): the least-terminal status
            # wins so an active alert is never absorbed into a withdrawn
            # one. Within a status tier, the oldest detected_at_ms wins;
            # lex fingerprint breaks ties deterministically.
            ordered = sorted(
                (group_rows[fp] for fp in fps),
                key=lambda r: (
                    _STATUS_RANK.get(str(r.get("status") or "active"), 0),
                    int(r.get("detected_at_ms") or 0),
                    str(r.get("fingerprint") or "")))
            winner = dict(ordered[0])
            for loser in ordered[1:]:
                winner = _merge_winner_with_loser(winner, loser)
                audit.append({
                    "kind": "ALERT_ALIAS_COLLISION_MERGED",
                    "fingerprint": winner["fingerprint"],
                    "merged_loser": loser.get("fingerprint"),
                    "ts": int(winner.get("updated_at_ms") or 0),
                })
            merged[winner["fingerprint"]] = winner
    return merged, audit


def _merge_winner_with_loser(winner: dict, loser: dict) -> dict:
    """Union the loser's fields into the winner, preserving the winner's
    identity (fingerprint + osv_primary_id). Codex r2 M2 — reconcile
    lifecycle + evidence so the merge doesn't silently lose state."""
    # Same-version instances UNION their repo_full_names rather than
    # replace (Codex r2 M2 last bullet).
    by_version: dict[str, dict] = {}
    for source in (winner.get("affected_instances") or []) + (
            loser.get("affected_instances") or []):
        version = source.get("version")
        merged_instance = by_version.get(version)
        if merged_instance is None:
            by_version[version] = dict(source)
            continue
        merged_instance["repo_full_names"] = sorted(set(
            (merged_instance.get("repo_full_names") or []) +
            (source.get("repo_full_names") or [])))
        merged_instance["last_seen_ms"] = max(
            int(merged_instance.get("last_seen_ms") or 0),
            int(source.get("last_seen_ms") or 0))
        merged_instance["stale"] = bool(
            merged_instance.get("stale")) and bool(source.get("stale"))
        # Severity: keep the higher per-instance tier.
        if _SEVERITY_RANK.get(str(source.get("severity_per_instance") or ""), -1) > \
                _SEVERITY_RANK.get(str(merged_instance.get("severity_per_instance") or ""), -1):
            merged_instance["severity_per_instance"] = source.get("severity_per_instance")
    winner["affected_instances"] = list(by_version.values())
    winner["aliases"] = sorted(
        set((winner.get("aliases") or []) +
            (loser.get("aliases") or []) +
            [str(loser.get("osv_primary_id") or "")]) - {""})[:256]
    winner["redirected_from"] = sorted(
        set((winner.get("redirected_from") or []) +
            (loser.get("redirected_from") or []) +
            [str(loser.get("fingerprint") or "")]) - {""})[-32:]
    provenance = {str(r.get("osv_primary_id") or ""): dict(r)
                  for r in winner.get("merge_provenance") or []
                  if r.get("osv_primary_id")}
    for r in loser.get("merge_provenance") or []:
        advisory_id = str(r.get("osv_primary_id") or "")
        if advisory_id and advisory_id not in provenance:
            provenance[advisory_id] = dict(r)
    winner["merge_provenance"] = list(provenance.values())[-32:]
    # User state: least-suppressed wins so the user isn't silently bound
    # by a dismissed loser when a real alert resurfaces.
    winner["acked"] = bool(winner.get("acked")) and bool(loser.get("acked"))
    winner["dismissed"] = bool(winner.get("dismissed")) and bool(loser.get("dismissed"))
    # Codex r2 M2 — reconcile lifecycle and evidence freshness.
    # Status was already lowest-terminal by selection; defensive belt:
    if (_STATUS_RANK.get(str(loser.get("status") or "active"), 0) <
            _STATUS_RANK.get(str(winner.get("status") or "active"), 0)):
        winner["status"] = loser["status"]
    # source_status: prefer "available" over missing/check_incomplete.
    statuses = {str(winner.get("source_status") or "available"),
                str(loser.get("source_status") or "available")}
    if "available" in statuses:
        winner["source_status"] = "available"
    elif "check_incomplete" in statuses:
        winner["source_status"] = "check_incomplete"
    else:
        winner["source_status"] = "missing"
    # Codex r3 M1 — capture both timestamps BEFORE updating winner so the
    # evidence-comparison check has a meaningful answer. Previously the max
    # ran first, so loser.updated_at_ms > winner.updated_at_ms was always
    # false and the loser's newer evidence could never win.
    winner_updated = int(winner.get("updated_at_ms") or 0)
    loser_updated = int(loser.get("updated_at_ms") or 0)
    winner["updated_at_ms"] = max(winner_updated, loser_updated)
    # evidence_revisions: union the loser's history. If the loser supplies
    # the winning evidence we must also push the WINNER'S displaced current
    # evidence into the revisions list so it isn't silently lost.
    revisions = list(winner.get("evidence_revisions") or [])
    revisions.extend(loser.get("evidence_revisions") or [])
    if loser_updated > winner_updated:
        displaced = winner.get("raw_evidence") or {}
        winner["raw_evidence"] = loser.get("raw_evidence") or displaced
        if displaced:
            revisions.append({
                "fetched_at_ms": winner_updated,
                "raw_evidence": displaced,
            })
    else:
        loser_evidence = loser.get("raw_evidence") or {}
        if loser_evidence:
            revisions.append({
                "fetched_at_ms": loser_updated,
                "raw_evidence": loser_evidence,
            })
    # Drop any revision whose inline raw_evidence matches the winner's
    # current evidence. Hash-only revisions cannot be compared to current
    # evidence without a documented hash algorithm, so preserve them while
    # deduplicating equal explicit hashes against one another.
    current_signature = json.dumps(winner.get("raw_evidence") or {},
                                   sort_keys=True, separators=(",", ":"))
    seen_hashes: set[str] = {current_signature}
    deduped: list[dict] = []
    for rev in sorted(revisions, key=lambda r: int(r.get("fetched_at_ms") or 0),
                      reverse=True):
        rev_raw = rev.get("raw_evidence")
        if rev_raw is not None:
            rev_signature = json.dumps(rev_raw, sort_keys=True,
                                       separators=(",", ":"))
        else:
            rev_signature = str(rev.get("evidence_revision_hash") or
                                json.dumps(rev, sort_keys=True,
                                           separators=(",", ":")))
        explicit_hash = str(rev.get("evidence_revision_hash") or "")
        if rev_signature in seen_hashes or (
                explicit_hash and explicit_hash in seen_hashes):
            continue
        seen_hashes.add(rev_signature)
        if explicit_hash:
            seen_hashes.add(explicit_hash)
        deduped.append(rev)
    winner["evidence_revisions"] = deduped[:8]
    winner["severity"] = max(
        (str(instance.get("severity_per_instance") or "unknown")
         for instance in winner["affected_instances"]),
        key=lambda value: _SEVERITY_RANK.get(value, 0),
        default=str(winner.get("severity") or "unknown"),
    )
    return winner


def _select_withdrawal_checks(envelope: dict, checkpoint: dict[str, int],
                              now_ms: int) -> list[dict]:
    """Pick the 25 oldest-checked active alerts. Checkpoint is the per-user
    {fingerprint: last_checked_ms} map loaded in phase A. Codex r2 M3 + M5:
    no row-level timestamp consulted; cache is per-user via the checkpoint."""
    # Bundle 3 r1 MAJOR — exclude REGISTRY-/KEV- rows so an OSV
    # withdrawal fetch can't flip a non-OSV row's source_status.
    active = [row for row in envelope.get("alerts") or []
              if row.get("status") == "active" and _is_osv_row(row)]
    active.sort(key=lambda row: int(checkpoint.get(row.get("fingerprint"), 0)))
    old = [row for row in active
           if now_ms - int(checkpoint.get(row.get("fingerprint"), 0))
           > 7 * 86_400_000]
    selected = old[:5]
    seen = {row.get("fingerprint") for row in selected}
    selected.extend(row for row in active if row.get("fingerprint") not in seen)
    return selected[:25]


def _phase_a(user_id: str, frozen_queries: list[dict]) -> dict:
    fetched_at = alerts.now_ms()
    current = alerts.read(user_id)
    # Load the per-user withdrawal cursor from its dedicated checkpoint
    # file. Codex r3 M3 — only seed entries MISSING from the hot cache so
    # a failed prior checkpoint write doesn't undo fairness on the next
    # scan. Hot cache always wins for keys present in both.
    checkpoint = watch_checkpoint.read(user_id)
    with _withdrawal_check_log_lock:
        for fp, ts in checkpoint.items():
            key = (user_id, fp)
            _withdrawal_check_log.setdefault(key, ts)
        user_cache = {fp: ts for (uid, fp), ts in _withdrawal_check_log.items()
                      if uid == user_id}
    query_results = osv.query_batch(frozen_queries)
    candidates = []
    successful = set()
    for result in query_results:
        query = result["query"]
        triple = (query["identity"], query["version"])
        if result["status"] == "SUCCESS":
            successful.add(triple)
        for vuln in result.get("vulns") or []:
            if not vuln.get("withdrawn"):
                candidates.append(_normalize_alert(vuln, query, fetched_at))
    withdrawals = {}
    for row in _select_withdrawal_checks(current, user_cache, fetched_at):
        advisory_id = str(row.get("osv_primary_id") or "")
        if advisory_id:
            withdrawals[row["fingerprint"]] = osv.fetch_for_withdrawal_check(advisory_id)
    return {
        "fetched_at_ms": fetched_at,
        "query_results": query_results,
        "successful": successful,
        "candidates": candidates,
        "withdrawals": withdrawals,
        "checkpoint": checkpoint,
    }


def _phase_b_sync(user_id: str, scan_id: str, expected_identity_fp: str,
                  phase_a: dict) -> dict:
    audit_events = []
    with tech_profile._profile_lock:
        profile = tech_profile.read_profile(user_id)
        queries = watch_subscriptions.profile_queries(profile)
        sub = watch_subscriptions.read(user_id)
        if (watch_subscriptions.is_denied(user_id) or not sub.get("opted_in")):
            return {"status": "opted_out", "new_critical": 0, "audit_events": []}
        if watch_subscriptions.identity_fingerprint(queries) != expected_identity_fp:
            return {"status": "consent_drift", "new_critical": 0, "audit_events": []}

        # Bundle 3 r4 MAJOR — identity-fingerprint drift check is
        # version-blind. If react@16 changed to react@18 during the
        # scan, the scan can still commit a stale react@16 advisory
        # (and a later react@18 success won't resolve the old react@16
        # instance). Build (identity, version) triples from the CURRENT
        # profile under the lock and use them to:
        #   1. filter phase-A candidate affected_instances so we never
        #      commit a candidate for a version the user no longer has
        #   2. drop existing OSV alert instances whose triple is no
        #      longer in the profile (so they resolve naturally)
        # Bundle 3 r5 MAJOR — apply the SAME private-opt-in filter that
        # `run_scan` applies before phase A, otherwise a user who
        # withdrew private consent during the scan window has their
        # private-dep candidates kept (and existing private-dep
        # instances retained) here in phase B.
        private_opt_ins = set(sub.get("consented_private_deps") or [])
        current_queries = [
            q for q in queries
            if not q.get("likely_private")
            or q["identity"] in private_opt_ins
        ]
        current_triples: set[tuple[str, str]] = {
            (str(q.get("identity") or ""), str(q.get("version") or ""))
            for q in current_queries
        }

        envelope, prev_root = alerts._read_with_meta(user_id)
        if envelope.get("_read_error"):
            return {"status": "failed", "new_critical": 0, "audit_events": [],
                    "error": envelope["_read_error"]}
        prev_hash = alerts.semantic_hash(envelope)
        prev_commit_id = envelope.get("commit_id") or ""
        # Capture existing-alert fingerprints from the AUTHORITATIVE initial
        # read so the over-capacity fallback below (Codex r2 C3) doesn't
        # depend on a transient re-read that could return an empty envelope
        # on storage error and wipe the user's state.
        original_fps = {row["fingerprint"]
                        for row in envelope.get("alerts") or []
                        if row.get("fingerprint")}
        envelope, pruned = alerts.prune(envelope, at_ms=phase_a["fetched_at_ms"])
        rows = {row["fingerprint"]: row for row in envelope.get("alerts") or []}
        # Claude r1 review M2: pre-merge any pre-existing alias-collision
        # components BEFORE processing this scan's candidates so a candidate
        # hitting the loser's id doesn't leave the winner orphaned.
        rows, collision_events = _merge_existing_collisions(rows)
        audit_events.extend(collision_events)
        pruned_set = set((envelope.get("pruned_fingerprints") or {}).keys())
        critical_to_surface: set[str] = set()
        # Bundle 3 r4 MAJOR — filter candidates to (identity, version)
        # still in the current profile. Each phase-A candidate has
        # exactly one affected_instance (one per query), so drop the
        # whole candidate when its triple is gone.
        filtered_candidates: list[dict] = []
        for candidate in phase_a["candidates"]:
            canon = _canonical_identity(
                candidate.get("ecosystem"), candidate.get("dep_name"))
            instances = candidate.get("affected_instances") or []
            if not instances:
                continue
            version = str(instances[0].get("version") or "")
            if (canon, version) not in current_triples:
                continue
            filtered_candidates.append(candidate)
        for candidate in filtered_candidates:
            fp = candidate["fingerprint"]
            candidate_ids = set(candidate.get("aliases") or []) | {
                str(candidate.get("osv_primary_id") or "")}
            # Codex r5 MAJOR — compare on CANONICAL identity so a stored
            # zope.interface alert and an incoming zope-interface candidate
            # carrying the same advisory merge into one row instead of
            # creating a duplicate that gets re-merged every scan.
            candidate_canon = _canonical_identity(
                candidate.get("ecosystem"), candidate.get("dep_name"))
            for existing_fp, existing in rows.items():
                existing_ids = set(existing.get("aliases") or []) | {
                    str(existing.get("osv_primary_id") or "")}
                existing_canon = _canonical_identity(
                    existing.get("ecosystem"), existing.get("dep_name"))
                if (existing_canon == candidate_canon
                        and candidate_ids & existing_ids):
                    if existing_fp != fp:
                        candidate["redirected_from"] = sorted(set(
                            (candidate.get("redirected_from") or []) + [fp]))
                    candidate["fingerprint"] = existing_fp
                    candidate["id"] = existing_fp
                    fp = existing_fp
                    break
            if fp in pruned_set:
                continue
            prior = rows.get(fp)
            if prior:
                merged, changed, resurfaced = _merge_alert(prior, candidate)
                rows[fp] = merged
                if changed:
                    audit_events.append({"kind": "ALERT_UPDATED", "fingerprint": fp,
                                         "ts": phase_a["fetched_at_ms"]})
                if resurfaced and merged["severity"] == "critical":
                    critical_to_surface.add(fp)
            else:
                rows[fp] = candidate
                audit_events.append({"kind": "ALERT_CREATED", "fingerprint": fp,
                                     "ts": phase_a["fetched_at_ms"]})
                if candidate["severity"] == "critical":
                    critical_to_surface.add(fp)

        successful = phase_a["successful"]
        # Bundle 3 r4 MAJOR — `seen` and the candidate-has-instance
        # lookup must consult the FILTERED candidates so resolution
        # of stale-version instances isn't blocked by a candidate
        # that no longer represents the user's profile.
        seen = {candidate["fingerprint"] for candidate in filtered_candidates}
        for fp, row in list(rows.items()):
            # Bundle 3 r1 MAJOR — OSV's resolve logic must NOT touch
            # rows owned by other watch_sources (REGISTRY-* / KEV-*).
            # Each source owns the resolve lifecycle for its own rows.
            if not _is_osv_row(row):
                continue
            # A conclusive OSV result for one exact dependency version may remove
            # that version while another version remains affected. Reconcile at
            # affected-instance granularity before deciding alert lifecycle.
            kept_instances = []
            for instance in row.get("affected_instances") or []:
                triple = (
                    _canonical_identity(row.get("ecosystem"), row.get("dep_name")),
                    str(instance.get("version") or ""),
                )
                # Bundle 3 r4 MAJOR — drop instances whose (identity,
                # version) is no longer in the user's profile. Without
                # this, a stale react@16 instance survives forever
                # because the dep@16 query never runs again.
                if triple not in current_triples:
                    continue
                candidate_has_instance = any(
                    candidate.get("fingerprint") == fp
                    and any(i.get("version") == instance.get("version")
                            for i in candidate.get("affected_instances") or [])
                    for candidate in filtered_candidates
                )
                if triple in successful and not candidate_has_instance:
                    continue
                kept_instances.append(instance)
            row["affected_instances"] = kept_instances
            row["severity"] = max(
                (str(instance.get("severity_per_instance") or "unknown")
                 for instance in kept_instances),
                key=lambda value: _SEVERITY_RANK.get(value, 0),
                default="unknown",
            )
            triple_rows = {
                (_canonical_identity(row.get("ecosystem"), row.get("dep_name")),
                 instance.get("version"))
                for instance in row.get("affected_instances") or []
            }
            if row.get("status") == "active" and not kept_instances and fp not in seen:
                row["status"] = "resolved"
                row["resolved_at_ms"] = phase_a["fetched_at_ms"]
                audit_events.append({"kind": "ALERT_RESOLVED", "fingerprint": fp,
                                     "ts": phase_a["fetched_at_ms"]})

        for fp, result in phase_a["withdrawals"].items():
            row = rows.get(fp)
            if not row:
                continue
            fetched = phase_a["fetched_at_ms"]
            # Codex r2 M3 + M5 — cursor lives in watch_checkpoint, keyed by
            # (user_id, fingerprint) so it can't contaminate other users.
            # Updated unconditionally so non-successful outcomes still
            # advance the cursor (avoids stuck-on-flapping-OSV starvation).
            with _withdrawal_check_log_lock:
                _withdrawal_check_log[(user_id, fp)] = fetched
            if result.get("status") == "SUCCESS":
                prior_source = row.get("source_status")
                row["source_status"] = "available"
                if (result.get("vuln") or {}).get("withdrawn"):
                    row["status"] = "withdrawn"
                    row["withdrawn_at_ms"] = fetched
                    audit_events.append({"kind": "ALERT_WITHDRAWN", "fingerprint": fp,
                                         "ts": fetched})
                elif prior_source != "available":
                    audit_events.append({"kind": "ALERT_SOURCE_AVAILABLE",
                                         "fingerprint": fp,
                                         "ts": fetched})
            elif result.get("status") == "MISSING":
                row["source_status"] = "missing"
            else:
                row["source_status"] = "check_incomplete"

        envelope["alerts"] = [alerts._cap_alert(row) for row in rows.values()]
        envelope["incomplete_capacity_dropped_recent"] = 0
        try:
            commit = alerts.commit_locked(
                user_id, envelope, f"scan-{scan_id}",
                prev_root=prev_root, prev_hash=prev_hash,
                prev_commit_id=prev_commit_id)
        except ValueError:
            # Codex r2 C3 — use fingerprints from the AUTHORITATIVE pre-mutation
            # read, not a fresh re-read. alerts.read returns an empty envelope on
            # storage error, which would have wiped the user's entire alert state
            # during a transient sidecar blip.
            envelope["alerts"] = [row for row in envelope["alerts"]
                                  if row["fingerprint"] in original_fps]
            envelope["incomplete_capacity_dropped_recent"] = len(rows) - len(envelope["alerts"])
            commit = alerts.commit_locked(
                user_id, envelope, f"scan-{scan_id}-bounded",
                prev_root=prev_root, prev_hash=prev_hash,
                prev_commit_id=prev_commit_id)
        # Codex r2 M3 — persist the withdrawal-check cursor in its own blob.
        # Only fingerprints for ACTIVE alerts we just committed; resolved
        # or withdrawn alerts don't need a cursor entry. Failure is
        # best-effort: the in-memory cache still holds the cursor for this
        # process's lifetime.
        stored_fps = {row["fingerprint"] for row in envelope["alerts"]}
        active_fps = {row["fingerprint"] for row in envelope["alerts"]
                      if row.get("status") == "active"}
        with _withdrawal_check_log_lock:
            active_checkpoint = {
                fp: int(_withdrawal_check_log.get((user_id, fp), 0))
                for fp in active_fps
                if (user_id, fp) in _withdrawal_check_log
            }
        # Codex r4 MINOR-1 — call write_locked unconditionally. An empty
        # mapping deletes the file so stale checkpoint state can't survive
        # after every active alert disappears.
        try:
            watch_checkpoint.write_locked(user_id, active_checkpoint)
        except Exception as exc:
            audit_events.append({
                "kind": "WATCH_CHECKPOINT_WRITE_FAILED",
                "ts": phase_a["fetched_at_ms"],
                "error": str(exc)[:240],
            })
        audit_events = [
            event for event in audit_events
            if event.get("fingerprint") in stored_fps
            or event.get("kind") not in {"ALERT_CREATED", "ALERT_UPDATED"}
        ]
        status_counts: dict[str, int] = {}
        for query_result in phase_a["query_results"]:
            status = str(query_result.get("status") or "UNKNOWN")
            status_counts[status] = status_counts.get(status, 0) + 1
        return {
            "status": "completed",
            "new_critical": len(critical_to_surface & stored_fps),
            "alerts_total": len(envelope["alerts"]),
            "pruned": len(pruned),
            "commit": commit,
            "query_status_counts": status_counts,
            "audit_events": audit_events,
        }


async def run_scan(user_id: str, scan_id: str, frozen_queries: list[dict],
                   expected_identity_fp: str, resolve_model) -> dict:
    scan_status.update(scan_id, status="running", started=True)
    try:
        sub = await asyncio.to_thread(watch_subscriptions.read, user_id)
        if watch_subscriptions.is_denied(user_id) or not sub.get("opted_in"):
            result = {"status": "opted_out"}
        elif sub.get("last_consented_fingerprint") != expected_identity_fp:
            # Scheduled scans must stop before outbound OSV calls when a new
            # dependency identity appeared since the user's consent.
            result = {"status": "consent_drift"}
        else:
            private_opt_ins = set(sub.get("consented_private_deps") or [])
            allowed = [q for q in frozen_queries
                       if not q.get("likely_private") or q["identity"] in private_opt_ins]
            phase_a = await asyncio.to_thread(_phase_a, user_id, allowed)
            async with user_lock(user_id):
                result = await asyncio.to_thread(
                    _phase_b_sync, user_id, scan_id, expected_identity_fp, phase_a)
            await asyncio.to_thread(alerts.append_audit, user_id,
                                    result.pop("audit_events", []))
            if result.get("new_critical", 0):
                msg = channel.publish(
                    user_id, "Hawk", "Team",
                    f"CRITICAL: {result['new_critical']} new OSV advisories require review in the ALERTS tab.")
                await triggers.evaluate(user_id, msg, resolve_model)
        scan_status.update(scan_id, status=result["status"], summary=result, finished=True)
        # #109 Part A — Radar did real background work; light its #106 activity
        # badge WITHOUT touching the 0G LEDGER (a scan makes no inference call).
        # Only on "completed": opted_out / consent_drift / failed must not read
        # as a healthy green. Placed here, after the user_lock block has exited
        # (:858-860) and after audit + scan_status bookkeeping, so the receipts
        # leaf-lock is never taken while holding user_lock / _profile_lock.
        if result.get("status") == "completed":
            receipts.health_ping(
                user_id, "Radar", kind="watch", activity="osv",
                detail=f"{result.get('alerts_total', 0)} advisories, "
                       f"{result.get('new_critical', 0)} new critical")
        return result
    except Exception as exc:
        scan_status.update(scan_id, status="failed", error=str(exc), finished=True)
        return {"status": "failed", "error": str(exc)[:500]}
    finally:
        async with _in_flight_lock:
            _in_flight_scans.discard(user_id)


async def start_manual_scan(user_id: str, preview_token: str, resolve_model) -> dict:
    # Claude r1 review C1: acquire the single-flight lease BEFORE consuming
    # the preview token. Otherwise a double-click consumes the user's only
    # token while a scan is already running, leaving them unable to retry
    # without re-previewing.
    async with _in_flight_lock:
        if user_id in _in_flight_scans:
            raise ScanAlreadyRunning("a scan is already running for this user")
        _in_flight_scans.add(user_id)
    # Codex r2 M1 — every exception path between here and task hand-off must
    # release the lease, otherwise scan_status.create / create_task failures
    # strand the user. Once the task is running, its own finally discards.
    try:
        entry = await asyncio.to_thread(
            watch_subscriptions.consume_preview, user_id, preview_token)
        sub = await asyncio.to_thread(watch_subscriptions.read, user_id)
        if not sub.get("opted_in"):
            raise ScanConsentDrift("OSV watch is not opted in")
        if sub.get("last_consented_fingerprint") != entry["identity_fingerprint"]:
            raise ScanConsentDrift("dependency identities changed since consent")
        scan_id = f"scan-{uuid.uuid4().hex[:16]}"
        scan_status.create(scan_id, user_id)
        try:
            task = asyncio.create_task(run_scan(
                user_id, scan_id, entry["queries"], entry["identity_fingerprint"],
                resolve_model))
        except Exception as task_exc:
            # Codex r3 MINOR-4 + r4 MINOR-5 — don't leave a permanently-queued
            # scan_status entry, and preserve the original task-creation error
            # as __cause__ so the caller sees the real reason.
            try:
                scan_status.update(scan_id, status="failed",
                                   error="task creation failed", finished=True)
            except Exception:
                pass
            raise task_exc from None
        _active_tasks.add(task)
        task.add_done_callback(_active_tasks.discard)
        return {"status": "accepted", "scan_id": scan_id}
    except Exception:
        async with _in_flight_lock:
            _in_flight_scans.discard(user_id)
        raise


_SOURCE_SCAN_FNS = {
    "registry": registry_source.scan_user,
    "kev": kev_source.scan_user,
}


async def _run_source_scan(source: str, user_id: str, scan_id: str) -> dict:
    fn = _SOURCE_SCAN_FNS[source]
    scan_status.update(scan_id, status="running", started=True)
    try:
        result = await asyncio.to_thread(fn, user_id)
        if not isinstance(result, dict):
            result = {"status": "completed"}
        scan_status.update(scan_id, status=result.get("status") or "completed",
                           summary=result, finished=True)
        return result
    except Exception as exc:
        scan_status.update(scan_id, status="failed", error=str(exc),
                           finished=True)
        return {"status": "failed", "error": str(exc)[:500]}
    finally:
        async with _in_flight_lock:
            _in_flight_source_scans.discard((source, user_id))


async def start_manual_source_scan(user_id: str, source: str) -> dict:
    """Mirror of start_manual_scan for the non-OSV sub-sources (registry
    + KEV). These sources' scan_user functions are synchronous and self-
    guard consent + opt-in, so we just need single-flight + scan_status
    tracking + background dispatch. Returns the accepted envelope; the
    caller polls /api/alerts/scan/{scan_id} for the result.
    """
    if source not in _SOURCE_SCAN_FNS:
        raise ValueError(f"unknown source: {source!r}")
    key = (source, user_id)
    async with _in_flight_lock:
        if key in _in_flight_source_scans:
            raise ScanAlreadyRunning(
                f"a {source} scan is already running for this user")
        _in_flight_source_scans.add(key)
    try:
        scan_id = f"scan-{source}-{uuid.uuid4().hex[:16]}"
        scan_status.create(scan_id, user_id)
        try:
            task = asyncio.create_task(
                _run_source_scan(source, user_id, scan_id))
        except Exception as task_exc:
            try:
                scan_status.update(scan_id, status="failed",
                                   error="task creation failed",
                                   finished=True)
            except Exception:
                pass
            raise task_exc from None
        _active_tasks.add(task)
        task.add_done_callback(_active_tasks.discard)
        return {"status": "accepted", "scan_id": scan_id}
    except Exception:
        async with _in_flight_lock:
            _in_flight_source_scans.discard(key)
        raise


async def scheduled_loop(stop: asyncio.Event, resolve_model) -> None:
    # Claude r1 review M3: two-flag gating so a user can run the ambient
    # war-room loop without paying outbound OSV cost / privacy surface.
    if (os.environ.get("BUDDIES_AUTONOMOUS", "0") != "1"
            or os.environ.get("BUDDIES_WATCH", "0") != "1"):
        return
    # Claude r1 review M6: env-tunable cadence. Default 2h; lower for testing.
    # Codex r2 M4 — clamp to a positive minimum so a 0 or negative value
    # can't busy-loop the scheduler.
    try:
        interval = int(os.environ.get("BUDDIES_WATCH_INTERVAL_SEC", "7200"))
    except ValueError:
        interval = 7200
    interval = max(_MIN_WATCH_INTERVAL_SEC, interval)
    while not stop.is_set():
        for user_id in await asyncio.to_thread(watch_subscriptions.opted_in_user_ids):
            if stop.is_set():
                return
            # Codex r2 MINOR — keep the lease tied to setup success. We
            # only enter _in_flight_scans once preview+consume succeed AND
            # the asyncio.Task is registered. Anything that raises before
            # that lets the next user run.
            try:
                preview = await asyncio.to_thread(watch_subscriptions.preview, user_id)
                token_entry = await asyncio.to_thread(
                    watch_subscriptions.consume_preview, user_id, preview["preview_token"])
            except Exception:
                continue
            async with _in_flight_lock:
                if user_id in _in_flight_scans:
                    continue
                _in_flight_scans.add(user_id)
            try:
                scan_id = f"scan-{uuid.uuid4().hex[:16]}"
                scan_status.create(scan_id, user_id)
                task = asyncio.create_task(run_scan(
                    user_id, scan_id, token_entry["queries"],
                    token_entry["identity_fingerprint"], resolve_model))
                _active_tasks.add(task)
                task.add_done_callback(_active_tasks.discard)
            except Exception:
                async with _in_flight_lock:
                    _in_flight_scans.discard(user_id)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def start_scheduler(stop: asyncio.Event, resolve_model) -> asyncio.Task:
    task = asyncio.create_task(scheduled_loop(stop, resolve_model))
    _active_tasks.add(task)
    task.add_done_callback(_active_tasks.discard)
    return task
