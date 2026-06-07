"""P2.3d — CISA KEV news watch tests."""

from __future__ import annotations

import json
import os
import sys
import tempfile

os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-kev-"))

sys.path.insert(0, os.path.dirname(__file__))

from _p23_test_helpers import install_storage

import alerts
import tech_profile
import watch_subscriptions
from watch_sources import kev


def _seed_profile_with_services(user_id: str, services: list[str]) -> None:
    profile = {
        "schema_version": tech_profile.SCHEMA_VERSION,
        "user_id": user_id,
        "updated_at": 0,
        "repos_seen": ["owner/test"],
        "deps": {},
        "services": {
            name: {
                "sources": [{
                    "repo": "owner/test",
                    "detected_via": "config-file",
                    "evidence": "config_file",
                    "last_seen": 0,
                    "first_seen": 0,
                }],
            }
            for name in services
        },
        "languages": {},
    }
    with tech_profile._profile_lock:
        tech_profile._write_profile(user_id, profile)


def _opt_in(user_id: str = "alice") -> None:
    profile = tech_profile.read_profile(user_id)
    queries = watch_subscriptions.profile_queries(profile)
    fingerprint = watch_subscriptions.identity_fingerprint(queries)
    watch_subscriptions.write_opt_in(
        user_id, fingerprint=fingerprint, private_opt_ins=[])


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload
        body = json.dumps(payload).encode()
        self.content = body
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, payload: dict | Exception):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, url, *args, **kwargs):
        if isinstance(self.payload, Exception):
            raise self.payload
        return _FakeResponse(self.payload)


def _kev_payload(entries: list[dict]) -> dict:
    return {
        "title": "CISA Catalog of Known Exploited Vulnerabilities",
        "vulnerabilities": entries,
    }


def test_tokenize_lowercase_split():
    assert kev._tokenize("Apache HTTPD") == {"apache", "httpd"}


def test_service_aliases_skips_invalid_entries():
    profile = {
        "services": {
            "vercel": {"sources": [{}]},
            "": {"sources": [{}]},  # blank name
            "openssl": "not a dict",
        }
    }
    out = kev._service_aliases(profile)
    assert "vercel" in out
    assert out["vercel"]["tokens"] == {"vercel"}
    assert "" not in out
    assert "openssl" not in out


def test_entry_matches_returns_overlapping_service_names():
    aliases = kev._service_aliases({
        "services": {
            "openssl": {"sources": [{}]},
            "nginx": {"sources": [{}]},
        }
    })
    entry = {"vendorProject": "OpenSSL", "product": "OpenSSL"}
    matches = kev._entry_matches(entry, aliases)
    assert matches == ["openssl"]


def test_entry_matches_returns_empty_when_no_overlap():
    aliases = kev._service_aliases({
        "services": {"vercel": {"sources": [{}]}}
    })
    entry = {"vendorProject": "Microsoft", "product": "Windows"}
    assert kev._entry_matches(entry, aliases) == []


def test_scan_user_opt_out_short_circuits(monkeypatch):
    install_storage(monkeypatch)
    kev.clear_for_tests()
    assert kev.scan_user("alice")["status"] == "opted_out"


def test_scan_user_no_services_short_circuits(monkeypatch):
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", [])
    _opt_in("alice")
    result = kev.scan_user("alice")
    assert result["status"] == "completed"
    assert result["feed_entries"] == 0
    assert result["matches"] == 0


def test_scan_user_matches_and_writes_alert(monkeypatch):
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl"])
    _opt_in("alice")
    payload = _kev_payload([
        {
            "cveID": "CVE-2026-1111",
            "vendorProject": "OpenSSL",
            "product": "OpenSSL",
            "vulnerabilityName": "OpenSSL Buffer Overflow",
            "dateAdded": "2026-05-01",
            "dueDate": "2026-05-15",
        },
        {
            "cveID": "CVE-2026-2222",
            "vendorProject": "Microsoft",
            "product": "Windows",
            "vulnerabilityName": "irrelevant",
            "dateAdded": "2026-05-01",
        },
    ])
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _FakeClient(payload))

    result = kev.scan_user("alice")
    assert result["status"] == "completed"
    assert result["feed_entries"] == 2
    assert result["matches"] == 1
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["ecosystem"] == "service"
    assert rows[0]["dep_name"] == "openssl"
    assert rows[0]["osv_primary_id"] == "KEV-CVE-2026-1111"
    assert rows[0]["severity"] == "high"
    assert "CVE-2026-1111" in rows[0]["aliases"]


def test_scan_user_resolves_kev_row_when_match_disappears(monkeypatch):
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl"])
    _opt_in("alice")
    payload = _kev_payload([{
        "cveID": "CVE-2026-1111",
        "vendorProject": "OpenSSL", "product": "OpenSSL",
        "vulnerabilityName": "x", "dateAdded": "2026-05-01",
    }])
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _FakeClient(payload))
    kev.scan_user("alice")
    assert (alerts.read("alice").get("alerts") or [])[0]["status"] == "active"

    # KEV CVE drops out of the feed → row resolves on next scan.
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _FakeClient(_kev_payload([])))
    kev.scan_user("alice")
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["status"] == "resolved"


def test_scan_user_does_not_touch_osv_or_registry_rows(monkeypatch):
    """KEV resolve loop must only touch KEV-prefixed rows."""
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl"])
    _opt_in("alice")

    envelope = alerts._empty("alice")
    envelope["alerts"] = [
        {
            "id": "osv-1", "fingerprint": "osv-1",
            "osv_primary_id": "GHSA-fake",
            "aliases": [], "ecosystem": "npm", "dep_name": "lodash",
            "status": "active", "source_status": "available",
            "severity": "high",
            "detected_at_ms": alerts.now_ms(),
            "updated_at_ms": alerts.now_ms(),
            "acked": False, "dismissed": False,
            "affected_instances": [{
                "version": "4.17.21", "repo_full_names": [],
                "last_seen_ms": alerts.now_ms(),
                "stale": False, "severity_per_instance": "high",
            }],
            "source_url": "https://osv.dev/...",
            "raw_evidence": {}, "evidence_revisions": [],
            "merge_provenance": [], "redirected_from": [],
        },
        {
            "id": "reg-1", "fingerprint": "reg-1",
            "osv_primary_id": "REGISTRY-NPM-react",
            "aliases": [], "ecosystem": "npm", "dep_name": "react",
            "status": "active", "source_status": "available",
            "severity": "medium",
            "detected_at_ms": alerts.now_ms(),
            "updated_at_ms": alerts.now_ms(),
            "acked": False, "dismissed": False,
            "affected_instances": [{
                "version": "16.0.0", "repo_full_names": [],
                "last_seen_ms": alerts.now_ms(),
                "stale": False, "severity_per_instance": "medium",
            }],
            "source_url": "https://registry.npmjs.org/react",
            "raw_evidence": {}, "evidence_revisions": [],
            "merge_provenance": [], "redirected_from": [],
        },
    ]
    with tech_profile._profile_lock:
        envelope_meta, prev_root = alerts._read_with_meta("alice")
        alerts.commit_locked(
            "alice", envelope, "seed-mixed",
            prev_root=prev_root,
            prev_hash=alerts.semantic_hash(envelope_meta),
            prev_commit_id=envelope_meta.get("commit_id") or "")

    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _FakeClient(_kev_payload([])))
    kev.scan_user("alice")
    rows = alerts.read("alice").get("alerts") or []
    by_kind = {row["osv_primary_id"]: row for row in rows}
    assert by_kind["GHSA-fake"]["status"] == "active"
    assert by_kind["REGISTRY-NPM-react"]["status"] == "active"


def test_scan_user_handles_feed_error(monkeypatch):
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl"])
    _opt_in("alice")
    monkeypatch.setattr(
        kev.httpx, "Client",
        lambda **kw: _FakeClient(RuntimeError("network down")))
    result = kev.scan_user("alice")
    assert result["status"] == "failed"
    assert "network down" in result["error"]


def test_scan_user_single_flight_per_user(monkeypatch):
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl"])
    _opt_in("alice")
    with kev._scan_lock:
        kev._active_users.add("alice")
    try:
        result = kev.scan_user("alice")
        assert result["status"] == "already_running"
    finally:
        kev.clear_for_tests()


def test_empty_aliases_resolves_prior_kev_rows(monkeypatch):
    """Bundle 3 r2 MAJOR — if the user removes all services, prior KEV
    rows must RESOLVE. The previous early-return-on-empty-aliases
    silently kept stale active rows forever."""
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl"])
    _opt_in("alice")
    payload = _kev_payload([{
        "cveID": "CVE-2026-1111",
        "vendorProject": "OpenSSL", "product": "OpenSSL",
        "vulnerabilityName": "x", "dateAdded": "2026-05-01",
    }])
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _FakeClient(payload))
    kev.scan_user("alice")
    assert (alerts.read("alice").get("alerts") or [])[0]["status"] == "active"

    # User now removes all services; re-opt-in to refresh the consent
    # fingerprint.
    _seed_profile_with_services("alice", [])
    _opt_in("alice")
    # No feed call expected when initial_aliases is empty; pass a
    # raise-on-call client to confirm.
    class _NoCallClient:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, *a, **kw):
            raise AssertionError("feed must not be fetched when no aliases")
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _NoCallClient())
    result = kev.scan_user("alice")
    assert result["status"] == "completed"
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["status"] == "resolved", \
        "removing all services must resolve prior KEV rows"


def test_service_change_during_fetch_uses_current_aliases(monkeypatch):
    """Bundle 3 r2 MAJOR — KEV must match the feed against the CURRENT
    profile's aliases under the commit lock. Service-only changes don't
    bump the dep fingerprint, so the previous fix only caught dep drift.
    Here: scan starts with services [openssl, vercel], profile changes
    to [vercel] before commit, KEV match must reflect [vercel] only.

    Simulated via the read_profile call order: the initial read sees
    [openssl, vercel], then the commit-lock read_profile sees [vercel].
    """
    install_storage(monkeypatch)
    kev.clear_for_tests()
    _seed_profile_with_services("alice", ["openssl", "vercel"])
    _opt_in("alice")

    # Patch read_profile so the SECOND call (under lock) sees [vercel]
    # only. profile_queries is unaffected (deps unchanged), so the dep
    # fingerprint is identical and the old r1-style check would pass.
    real_read_profile = tech_profile.read_profile
    call_count = {"n": 0}
    def _switch_profile(user_id):
        call_count["n"] += 1
        if call_count["n"] >= 2:
            # Under-lock read: drop openssl.
            p = real_read_profile(user_id)
            if p and "openssl" in (p.get("services") or {}):
                p = dict(p)
                p["services"] = {
                    k: v for k, v in p["services"].items()
                    if k != "openssl"
                }
            return p
        return real_read_profile(user_id)
    monkeypatch.setattr(tech_profile, "read_profile", _switch_profile)

    payload = _kev_payload([
        {"cveID": "CVE-OPENSSL", "vendorProject": "OpenSSL",
         "product": "OpenSSL", "vulnerabilityName": "x",
         "dateAdded": "2026-05-01"},
        {"cveID": "CVE-VERCEL", "vendorProject": "Vercel",
         "product": "Vercel", "vulnerabilityName": "x",
         "dateAdded": "2026-05-01"},
    ])
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _FakeClient(payload))

    result = kev.scan_user("alice")
    assert result["status"] == "completed"
    rows = alerts.read("alice").get("alerts") or []
    matched_services = sorted(r["dep_name"] for r in rows)
    assert matched_services == ["vercel"], \
        "KEV must match against current (under-lock) aliases, not stale"


# Bundle 3 r1 had a `test_consent_drift_aborts_commit` here that
# fingerprinted dep_queries. Codex r2 MAJOR pointed out the dep
# fingerprint misses service-only changes (KEV is service-driven), and
# the fix replaced fingerprint comparison with under-lock alias rebuild
# (see `test_service_change_during_fetch_uses_current_aliases` above).
# The dep-fingerprint drift assertion no longer applies — KEV uses
# current aliases regardless of dep-fp state.


def test_empty_to_nonempty_service_drift_aborts(monkeypatch):
    """Bundle 3 r3 MAJOR — if initial_aliases is empty we skip the feed
    fetch. But if the user adds a service before we acquire the lock,
    aliases_now is non-empty AND entries is empty → the resolve loop
    would mark every prior KEV row resolved without ANY feed evidence.
    Abort with consent_drift instead; next scheduled scan will catch up.
    """
    install_storage(monkeypatch)
    kev.clear_for_tests()
    # Seed a prior active KEV row directly into the envelope; profile
    # starts EMPTY (no services).
    _seed_profile_with_services("alice", [])
    _opt_in("alice")
    envelope = alerts._empty("alice")
    envelope["alerts"] = [{
        "id": "kev-prior", "fingerprint": "kev-prior",
        "osv_primary_id": "KEV-CVE-PRIOR",
        "aliases": ["CVE-PRIOR"], "ecosystem": "service",
        "dep_name": "openssl",
        "status": "active", "source_status": "available",
        "severity": "high",
        "detected_at_ms": alerts.now_ms(),
        "updated_at_ms": alerts.now_ms(),
        "acked": False, "dismissed": False,
        "affected_instances": [{
            "version": "n/a", "repo_full_names": [],
            "last_seen_ms": alerts.now_ms(),
            "stale": False, "severity_per_instance": "high",
        }],
        "source_url": "https://nvd.nist.gov/...",
        "raw_evidence": {}, "evidence_revisions": [],
        "merge_provenance": [], "redirected_from": [],
    }]
    with tech_profile._profile_lock:
        envelope_meta, prev_root = alerts._read_with_meta("alice")
        alerts.commit_locked(
            "alice", envelope, "seed-kev",
            prev_root=prev_root,
            prev_hash=alerts.semantic_hash(envelope_meta),
            prev_commit_id=envelope_meta.get("commit_id") or "")

    # Simulate the race: under-lock profile gets openssl added.
    real_read_profile = tech_profile.read_profile
    call_count = {"n": 0}
    def _switch_profile(user_id):
        call_count["n"] += 1
        if call_count["n"] >= 2:
            p = real_read_profile(user_id) or {}
            p = dict(p)
            p["services"] = {
                "openssl": {"sources": [{
                    "repo": "owner/test",
                    "detected_via": "config-file",
                    "evidence": "config_file",
                    "last_seen": 0, "first_seen": 0,
                }]},
            }
            return p
        return real_read_profile(user_id)
    monkeypatch.setattr(tech_profile, "read_profile", _switch_profile)

    # Feed must NOT be fetched (initial aliases were empty).
    class _NoCallClient:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, *a, **kw):
            raise AssertionError("feed must not be fetched")
    monkeypatch.setattr(
        kev.httpx, "Client", lambda **kw: _NoCallClient())

    result = kev.scan_user("alice")
    assert result["status"] == "consent_drift"
    # Prior KEV row UNCHANGED — no false-resolve without evidence.
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["status"] == "active", \
        "prior KEV row must NOT resolve without feed evidence"
