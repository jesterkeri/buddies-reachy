"""P2.3b — npm + PyPI registry adapter tests.

Covers fetch shape, severity classification, and the full scan_user
write loop (upsert + resolve missing) using install_storage and the
existing tech_profile / watch_subscriptions seeding.
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-registry-"))

sys.path.insert(0, os.path.dirname(__file__))

from _p23_test_helpers import install_storage

import alerts
import tech_profile
import watch_subscriptions
from watch_sources import registry


def _opt_in(user_id: str = "alice") -> None:
    """Match what watch_subscriptions.write_opt_in expects: a frozen
    identity fingerprint that matches the profile we seeded."""
    profile = tech_profile.read_profile(user_id)
    queries = watch_subscriptions.profile_queries(profile)
    fingerprint = watch_subscriptions.identity_fingerprint(queries)
    watch_subscriptions.write_opt_in(
        user_id, fingerprint=fingerprint, private_opt_ins=[])


def _seed_profile(user_id: str, deps: list[tuple[str, str, str]]) -> None:
    """deps = list of (ecosystem, name, version). Match the on-disk
    schema (v3 — versions are {version, last_seen} records, plus the
    P2.4 v2 cross-device fields)."""
    profile = {
        "schema_version": tech_profile.SCHEMA_VERSION,
        "user_id": user_id,
        "updated_at": 0,
        "clear_epoch": 0,
        "repos_seen": ["owner/test"],
        "deps": {
            f"{eco}:{name}": {
                "ecosystem": eco,
                "name": name,
                "versions": [{"version": version, "last_seen": 0}],
                "sources": [{
                    "version": version,
                    "repo": "owner/test",
                    "last_seen": 0,
                    "first_seen": 0,
                }],
            }
            for eco, name, version in deps
        },
        "services": {},
        "languages": {},
        "_profile_cleared_at": None,
        "tombstones": {},
    }
    with tech_profile._profile_lock:
        tech_profile._write_profile(user_id, profile)


def test_severity_critical_for_deprecated():
    sev, reason = registry._severity_for_outdated(
        "npm", "1.0.0", "1.0.5", "this package is no longer maintained", False)
    assert sev == "critical"
    assert "deprecated" in reason


def test_severity_critical_for_yanked():
    sev, reason = registry._severity_for_outdated(
        "pypi", "1.0.0", "1.0.0", "", True)
    assert sev == "critical"
    assert "yanked" in reason


def test_severity_high_for_two_majors_behind():
    sev, reason = registry._severity_for_outdated(
        "npm", "13.0.0", "15.2.0", "", False)
    assert sev == "high"
    assert "2 major" in reason


def test_severity_medium_for_one_major_behind():
    sev, _ = registry._severity_for_outdated(
        "npm", "14.0.0", "15.0.0", "", False)
    assert sev == "medium"


def test_severity_unknown_when_current():
    sev, _ = registry._severity_for_outdated(
        "npm", "15.0.0", "15.1.0", "", False)
    assert sev == "unknown"


def test_severity_unknown_when_version_unparseable():
    sev, _ = registry._severity_for_outdated(
        "pypi", "garbage", "1.0.0", "", False)
    assert sev == "unknown"


def test_severity_handles_v_prefix():
    sev, _ = registry._severity_for_outdated(
        "npm", "v13.0.0", "v15.0.0", "", False)
    assert sev == "high"


class _FakeClient:
    def __init__(self, npm_responses=None, pypi_responses=None):
        self.npm_responses = dict(npm_responses or {})
        self.pypi_responses = dict(pypi_responses or {})

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, url, *args, **kwargs):
        if "registry.npmjs.org" in url:
            name = url.rsplit("/", 1)[-1].replace("%2F", "/")
            return _FakeResponse(self.npm_responses.get(name) or {})
        if "pypi.org" in url:
            # url = .../pypi/<name>/json
            name = url.rsplit("/json", 1)[0].rsplit("/", 1)[-1]
            return _FakeResponse(self.pypi_responses.get(name) or {})
        raise AssertionError(f"unexpected url {url}")


class _FakeResponse:
    def __init__(self, data: dict):
        import json as _json
        self._data = data
        self.status_code = 200
        self.content = _json.dumps(data).encode()

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def test_scan_user_opt_out_short_circuits(monkeypatch):
    install_storage(monkeypatch)
    registry.clear_for_tests()
    # No opt-in written → opted_out.
    result = registry.scan_user("alice")
    assert result["status"] == "opted_out"


def test_scan_user_flags_majorly_behind_and_resolves(monkeypatch):
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "react", "16.0.0")])
    _opt_in("alice")

    npm_data = {
        "dist-tags": {"latest": "18.2.0"},
        "versions": {"18.2.0": {}},
    }
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": npm_data}))

    result = registry.scan_user("alice")
    assert result["status"] == "completed"
    assert result["queries"] == 1
    assert result["alerts_total"] == 1

    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["severity"] == "high"
    assert rows[0]["status"] == "active"
    assert rows[0]["ecosystem"] == "npm"
    assert rows[0]["dep_name"] == "react"
    assert rows[0]["osv_primary_id"].startswith("REGISTRY-NPM-")

    # Second scan with current version → previous alert resolves.
    _seed_profile("alice", [("npm", "react", "18.2.0")])
    _opt_in("alice")
    result2 = registry.scan_user("alice")
    assert result2["status"] == "completed"
    rows2 = alerts.read("alice").get("alerts") or []
    assert len(rows2) == 1
    assert rows2[0]["status"] == "resolved"


def test_scan_user_flags_deprecated_as_critical(monkeypatch):
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "request", "2.88.0")])
    _opt_in("alice")

    npm_data = {
        "dist-tags": {"latest": "2.88.2"},
        "versions": {"2.88.2": {
            "deprecated": "request has been deprecated, see https://...",
        }},
    }
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"request": npm_data}))

    result = registry.scan_user("alice")
    assert result["status"] == "completed"
    assert result["new_critical"] == 1
    rows = alerts.read("alice").get("alerts") or []
    assert rows[0]["severity"] == "critical"


def test_scan_user_flags_yanked_pypi(monkeypatch):
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("pypi", "broken-pkg", "1.0.0")])
    _opt_in("alice")

    pypi_data = {
        "info": {"version": "1.0.0"},
        "releases": {"1.0.0": [
            {"yanked": True, "yanked_reason": "critical CVE-2026-1"},
        ]},
    }
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(pypi_responses={"broken-pkg": pypi_data}))

    result = registry.scan_user("alice")
    assert result["status"] == "completed"
    rows = alerts.read("alice").get("alerts") or []
    assert rows[0]["severity"] == "critical"
    assert "yanked" in rows[0]["raw_evidence"]["advisory_summary"]
    assert rows[0]["raw_evidence"]["yanked_reason"] == "critical CVE-2026-1"


def test_scan_user_does_not_touch_osv_rows(monkeypatch):
    """Registry scan must only resolve REGISTRY-prefixed rows; an
    existing OSV row with status=active must survive."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "lodash", "4.17.21")])
    _opt_in("alice")

    # Seed an OSV-shape alert directly into the envelope.
    envelope = alerts._empty("alice")
    envelope["alerts"] = [{
        "id": "fake-osv-1",
        "fingerprint": "fake-osv-1",
        "osv_primary_id": "GHSA-fake-1",
        "aliases": [],
        "ecosystem": "npm",
        "dep_name": "lodash",
        "status": "active",
        "source_status": "available",
        "severity": "high",
        "detected_at_ms": alerts.now_ms(),
        "updated_at_ms": alerts.now_ms(),
        "acked": False,
        "dismissed": False,
        "affected_instances": [{
            "version": "4.17.21", "repo_full_names": [],
            "last_seen_ms": alerts.now_ms(),
            "stale": False, "severity_per_instance": "high",
        }],
        "source_url": "https://osv.dev/vulnerability/GHSA-fake-1",
        "raw_evidence": {},
        "evidence_revisions": [],
        "merge_provenance": [],
        "redirected_from": [],
    }]
    with tech_profile._profile_lock:
        envelope_meta, prev_root = alerts._read_with_meta("alice")
        alerts.commit_locked(
            "alice", envelope, "seed-osv",
            prev_root=prev_root,
            prev_hash=alerts.semantic_hash(envelope_meta),
            prev_commit_id=envelope_meta.get("commit_id") or "")

    # lodash up-to-date in registry → no new registry alert.
    npm_data = {"dist-tags": {"latest": "4.17.21"}, "versions": {"4.17.21": {}}}
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"lodash": npm_data}))

    registry.scan_user("alice")
    rows = alerts.read("alice").get("alerts") or []
    osv_rows = [r for r in rows if r["osv_primary_id"].startswith("GHSA-")]
    assert len(osv_rows) == 1
    assert osv_rows[0]["status"] == "active"


def test_scan_user_single_flight_per_user(monkeypatch):
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "react", "16.0.0")])
    _opt_in("alice")
    # Manually mark scan as already running.
    with registry._scan_lock:
        registry._active_users.add("alice")
    try:
        result = registry.scan_user("alice")
        assert result["status"] == "already_running"
    finally:
        registry.clear_for_tests()


# --- Bundle 3 Codex r1 MAJOR coverage ---

def test_fetch_failure_does_not_resolve_prior_alert(monkeypatch):
    """r1 MAJOR — a registry fetch error must NOT resolve the prior
    REGISTRY-* row. Resolution requires a successful re-check that
    confirms the dep is no longer flagged."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "react", "16.0.0")])
    _opt_in("alice")

    # First scan: succeeds, flags react@16 as outdated.
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": {
            "dist-tags": {"latest": "18.0.0"},
            "versions": {"18.0.0": {}},
        }}))
    registry.scan_user("alice")
    assert (alerts.read("alice").get("alerts") or [])[0]["status"] == "active"

    # Second scan: registry returns nothing for react → fetch error.
    class _ErrClient(_FakeClient):
        def get(self, url, *args, **kwargs):
            raise RuntimeError("simulated 502")
    monkeypatch.setattr(
        registry.httpx, "Client", lambda **kw: _ErrClient())
    registry.scan_user("alice")
    rows = alerts.read("alice").get("alerts") or []
    assert rows[0]["status"] == "active", \
        "fetch failure must not flip status to resolved"


def test_coalesce_two_versions_same_dep_unions_instances(monkeypatch):
    """r1 MAJOR — react@16 and react@17 produce candidates with the
    same dep-level fingerprint. Without coalesce, second overwrites
    first. With coalesce, both versions land in affected_instances."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    # Two sources for react, two versions.
    profile = {
        "schema_version": tech_profile.SCHEMA_VERSION,
        "user_id": "alice",
        "updated_at": 0,
        "repos_seen": ["owner/test"],
        "deps": {
            "npm:react": {
                "ecosystem": "npm",
                "name": "react",
                "versions": [{"version": "16.0.0", "last_seen": 0}, {"version": "17.0.0", "last_seen": 0}],
                "sources": [
                    {"version": "16.0.0", "repo": "owner/app1",
                     "last_seen": 0, "first_seen": 0},
                    {"version": "17.0.0", "repo": "owner/app2",
                     "last_seen": 0, "first_seen": 0},
                ],
            },
        },
        "services": {},
        "languages": {},
    }
    with tech_profile._profile_lock:
        tech_profile._write_profile("alice", profile)
    _opt_in("alice")

    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": {
            "dist-tags": {"latest": "19.0.0"},
            "versions": {"19.0.0": {}},
        }}))

    result = registry.scan_user("alice")
    assert result["status"] == "completed"
    assert result["queries"] == 2
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1, "two versions must coalesce to one row"
    versions = sorted(
        i.get("version") for i in rows[0]["affected_instances"])
    assert versions == ["16.0.0", "17.0.0"], \
        "both versions must appear in affected_instances"


def test_fetch_npm_returns_error_on_non_dict_body(monkeypatch):
    """Bundle 3 r2 MINOR — a 200 returning a JSON list must NOT abort
    the scan with AttributeError. fetch_npm should return {"error":...}."""
    class _ListClient:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, url, *a, **kw):
            class _R:
                status_code = 200
                content = b"[1,2,3]"
                def raise_for_status(self): pass
                def json(self): return [1, 2, 3]
            return _R()
    result = registry.fetch_npm(_ListClient(), "weird-package")
    assert "error" in result
    assert "not a JSON object" in result["error"]


def test_fetch_pypi_returns_error_on_non_dict_body(monkeypatch):
    class _ListClient:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, url, *a, **kw):
            class _R:
                status_code = 200
                content = b"[1,2,3]"
                def raise_for_status(self): pass
                def json(self): return [1, 2, 3]
            return _R()
    result = registry.fetch_pypi(_ListClient(), "weird-package")
    assert "error" in result
    assert "not a JSON object" in result["error"]


def test_partial_fetch_failure_preserves_prior_versions(monkeypatch):
    """Bundle 3 r2 MAJOR — fetch is now ONCE per (eco, name) instead of
    per (eco, name, version). If the single fetch fails, the WHOLE dep
    stays preserved — both v16 and v17 of a prior react alert must
    survive intact."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    # Seed a profile with react@16 + react@17.
    profile = {
        "schema_version": tech_profile.SCHEMA_VERSION,
        "user_id": "alice",
        "updated_at": 0,
        "repos_seen": ["owner/test"],
        "deps": {
            "npm:react": {
                "ecosystem": "npm", "name": "react",
                "versions": [{"version": "16.0.0", "last_seen": 0}, {"version": "17.0.0", "last_seen": 0}],
                "sources": [
                    {"version": "16.0.0", "repo": "owner/app1",
                     "last_seen": 0, "first_seen": 0},
                    {"version": "17.0.0", "repo": "owner/app2",
                     "last_seen": 0, "first_seen": 0},
                ],
            },
        },
        "services": {},
        "languages": {},
    }
    with tech_profile._profile_lock:
        tech_profile._write_profile("alice", profile)
    _opt_in("alice")

    # First scan succeeds; both versions land in one row.
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": {
            "dist-tags": {"latest": "19.0.0"},
            "versions": {"19.0.0": {}},
        }}))
    registry.scan_user("alice")
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    versions_before = sorted(
        i.get("version") for i in rows[0]["affected_instances"])
    assert versions_before == ["16.0.0", "17.0.0"]

    # Second scan: registry errors → no successful fp → no resolve, no
    # mutation. Prior row's both versions must be intact.
    class _ErrClient(_FakeClient):
        def get(self, url, *a, **kw):
            raise RuntimeError("registry rate-limited")
    monkeypatch.setattr(
        registry.httpx, "Client", lambda **kw: _ErrClient())
    registry.scan_user("alice")
    rows_after = alerts.read("alice").get("alerts") or []
    assert len(rows_after) == 1
    versions_after = sorted(
        i.get("version") for i in rows_after[0]["affected_instances"])
    assert versions_after == ["16.0.0", "17.0.0"], \
        "partial-fetch must not narrow affected_instances"
    assert rows_after[0]["status"] == "active"


def test_consent_drift_aborts_commit(monkeypatch):
    """r1 MAJOR — if the user's dependency set changes between fetch
    and commit, scan_user must abort with consent_drift instead of
    committing stale data. r3 MAJOR — execution_fingerprint includes
    versions so a same-identity version upgrade also counts as drift."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "react", "16.0.0")])
    _opt_in("alice")

    # Patch execution_fingerprint so the recheck under the lock returns
    # a different fingerprint than the one captured at fetch time.
    real_fingerprint = watch_subscriptions.execution_fingerprint
    calls = {"n": 0}
    def _drift_fp(queries):
        calls["n"] += 1
        if calls["n"] == 1:
            return "INITIAL"
        return "DRIFTED"
    monkeypatch.setattr(
        watch_subscriptions, "execution_fingerprint", _drift_fp)

    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": {
            "dist-tags": {"latest": "18.0.0"},
            "versions": {"18.0.0": {}},
        }}))

    result = registry.scan_user("alice")
    assert result["status"] == "consent_drift"
    # State unchanged.
    assert (alerts.read("alice").get("alerts") or []) == []
    # Restore.
    monkeypatch.setattr(
        watch_subscriptions, "execution_fingerprint", real_fingerprint)


def test_empty_filtered_queries_resolves_prior_registry_rows(monkeypatch):
    """Bundle 3 r4 MAJOR — if the user removes all npm/pypi deps (or
    withdraws private-opt-in for all remaining ones), prior REGISTRY-*
    rows must RESOLVE. The previous early-return-on-empty-queries kept
    them active forever."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    # First scan with a dep present: produces a REGISTRY alert.
    _seed_profile("alice", [("npm", "react", "16.0.0")])
    _opt_in("alice")
    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": {
            "dist-tags": {"latest": "18.0.0"},
            "versions": {"18.0.0": {}},
        }}))
    registry.scan_user("alice")
    assert (alerts.read("alice").get("alerts") or [])[0]["status"] == "active"

    # User now removes all npm/pypi deps; re-opt-in to refresh the
    # consent fingerprint to the empty set.
    _seed_profile("alice", [])
    _opt_in("alice")
    # Asserting client to confirm no fetch happens for an empty query set.
    class _NoCallClient:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, *a, **kw):
            raise AssertionError("registry must not be fetched when queries empty")
    monkeypatch.setattr(
        registry.httpx, "Client", lambda **kw: _NoCallClient())

    result = registry.scan_user("alice")
    assert result["status"] == "completed"
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["status"] == "resolved", \
        "removing all npm/pypi deps must resolve prior REGISTRY rows"


def test_version_only_drift_during_fetch_aborts_commit(monkeypatch):
    """Bundle 3 r3 MAJOR — same-identity version drift. Profile starts
    react@16, fetch finds latest=18, profile changes to react@18 BEFORE
    the commit lock. Identity fingerprint matches (still 'react'),
    EXECUTION fingerprint differs (versions changed). Commit must
    abort; user must NOT see a stale react@16 alert."""
    install_storage(monkeypatch)
    registry.clear_for_tests()
    _seed_profile("alice", [("npm", "react", "16.0.0")])
    _opt_in("alice")

    # Patch read_profile so the SECOND call (under lock) returns the
    # upgraded profile.
    real_read_profile = tech_profile.read_profile
    call_count = {"n": 0}
    def _switch_profile(user_id):
        call_count["n"] += 1
        if call_count["n"] >= 2:
            # Under-lock read: react upgraded to 18.0.0.
            return {
                "schema_version": tech_profile.SCHEMA_VERSION,
                "user_id": user_id,
                "updated_at": 0,
                "repos_seen": ["owner/test"],
                "deps": {
                    "npm:react": {
                        "ecosystem": "npm", "name": "react",
                        "versions": [{"version": "18.0.0", "last_seen": 0}],
                        "sources": [{
                            "version": "18.0.0", "repo": "owner/test",
                            "last_seen": 0, "first_seen": 0,
                        }],
                    },
                },
                "services": {}, "languages": {},
            }
        return real_read_profile(user_id)
    monkeypatch.setattr(tech_profile, "read_profile", _switch_profile)

    monkeypatch.setattr(
        registry.httpx, "Client",
        lambda **kw: _FakeClient(npm_responses={"react": {
            "dist-tags": {"latest": "18.0.0"},
            "versions": {"18.0.0": {}},
        }}))

    result = registry.scan_user("alice")
    assert result["status"] == "consent_drift"
    # No stale alert committed.
    assert (alerts.read("alice").get("alerts") or []) == []
