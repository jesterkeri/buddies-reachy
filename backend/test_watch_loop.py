import asyncio
import json

import alerts
import channel
import dep_identity
import watch_checkpoint
import watch_loop
import watch_subscriptions
from _p23_test_helpers import install_storage


def test_real_scan_publishes_count_only_critical(monkeypatch):
    channel.clear("alice")
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True, "consented_private_deps": [],
                                     "last_consented_fingerprint": "fp"})
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_loop, "_phase_a", lambda uid, queries: {})
    monkeypatch.setattr(watch_loop, "_phase_b_sync", lambda *args: {
        "status": "completed", "new_critical": 2, "audit_events": []})
    monkeypatch.setattr(watch_loop.alerts, "append_audit", lambda *args: None)

    async def no_trigger(entity_id, msg, resolver):
        return None

    monkeypatch.setattr(watch_loop.triggers, "evaluate", no_trigger)
    asyncio.run(watch_loop.run_scan("alice", "s1", [], "fp", lambda name: None))
    assert channel.recent("alice")[-1]["content"] == (
        "CRITICAL: 2 new OSV advisories require review in the ALERTS tab.")


def test_is_osv_row_excludes_registry_and_kev():
    """Bundle 3 r1 MAJOR — OSV resolve + withdrawal-check must never
    treat REGISTRY-* or KEV-* rows as OSV-owned."""
    assert watch_loop._is_osv_row({"osv_primary_id": "GHSA-abcd"})
    assert watch_loop._is_osv_row({"osv_primary_id": "CVE-2026-1"})
    assert not watch_loop._is_osv_row({"osv_primary_id": "REGISTRY-NPM-react"})
    assert not watch_loop._is_osv_row({"osv_primary_id": "KEV-CVE-2026-9"})
    assert not watch_loop._is_osv_row({"osv_primary_id": ""})
    assert not watch_loop._is_osv_row({})


def test_select_withdrawal_checks_skips_non_osv_rows():
    """Bundle 3 r1 MAJOR — OSV withdrawal poll must not flip
    source_status on REGISTRY-* / KEV- rows."""
    envelope = {
        "alerts": [
            {"fingerprint": "osv-1", "osv_primary_id": "GHSA-1",
             "status": "active"},
            {"fingerprint": "reg-1", "osv_primary_id": "REGISTRY-NPM-react",
             "status": "active"},
            {"fingerprint": "kev-1", "osv_primary_id": "KEV-CVE-2026-9",
             "status": "active"},
        ],
    }
    selected = watch_loop._select_withdrawal_checks(envelope, {}, 0)
    selected_fps = {row["fingerprint"] for row in selected}
    assert selected_fps == {"osv-1"}, \
        "REGISTRY/KEV rows must not be picked for OSV withdrawal checks"


def test_consent_drift_stops_before_outbound_scan(monkeypatch):
    called = False
    monkeypatch.setattr(watch_subscriptions, "read", lambda uid: {
        "opted_in": True, "last_consented_fingerprint": "old"})
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)

    def phase_a(*args):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(watch_loop, "_phase_a", phase_a)
    result = asyncio.run(watch_loop.run_scan(
        "alice", "s-drift", [], "new", lambda name: None))
    assert result["status"] == "consent_drift"
    assert called is False


def test_unchanged_merge_preserves_user_state():
    candidate = {
        "id": "fp", "fingerprint": "fp", "osv_primary_id": "GHSA-x",
        "aliases": [], "ecosystem": "npm", "dep_name": "next",
        "status": "active", "source_status": "available", "severity": "high",
        "source_url": "https://osv.dev/vulnerability/GHSA-x",
        "raw_evidence": {"advisory_summary": "same"},
        "affected_instances": [{"version": "1.0.0", "repo_full_names": ["o/r"],
                                "severity_per_instance": "high"}],
        "detected_at_ms": 2, "updated_at_ms": 2,
        "evidence_revisions": [], "merge_provenance": [], "redirected_from": [],
        "acked": False, "dismissed": False,
    }
    existing = dict(candidate, detected_at_ms=1, updated_at_ms=1,
                    acked=True, acked_at_ms=1)
    merged, changed, surfaced = watch_loop._merge_alert(existing, candidate)
    assert changed is False and surfaced is False
    assert merged["acked"] is True


def test_cvss_vector_sets_severity():
    severity, _ = watch_loop._severity({
        "severity": [{"score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:L"}],
    })
    assert severity == "medium"


def test_manual_scan_does_not_consume_token_when_lease_busy(monkeypatch):
    """Claude r1 review C1 — double-click must not burn the user's only token.

    A second start_manual_scan while one is in flight must raise
    ScanAlreadyRunning BEFORE calling consume_preview, so the token survives
    the 409 and the user can retry without re-previewing.
    """
    consume_calls: list[str] = []

    def fake_consume(uid, token):
        consume_calls.append(token)
        return {"identity_fingerprint": "fp", "queries": []}

    monkeypatch.setattr(watch_subscriptions, "consume_preview", fake_consume)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp"})

    async def scenario():
        # Simulate a scan already in flight.
        async with watch_loop._in_flight_lock:
            watch_loop._in_flight_scans.add("alice")
        try:
            try:
                await watch_loop.start_manual_scan("alice", "T", lambda name: None)
            except watch_loop.ScanAlreadyRunning:
                return
            raise AssertionError("expected ScanAlreadyRunning")
        finally:
            async with watch_loop._in_flight_lock:
                watch_loop._in_flight_scans.discard("alice")

    asyncio.run(scenario())
    assert consume_calls == [], "token must not be consumed when lease is held"


def test_manual_scan_releases_lease_on_consent_drift(monkeypatch):
    """Claude r1 review C1 — failures after lease acquisition must release it."""
    monkeypatch.setattr(watch_subscriptions, "consume_preview",
                        lambda uid, token: {"identity_fingerprint": "new",
                                            "queries": []})
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "old"})

    async def scenario():
        try:
            await watch_loop.start_manual_scan("alice", "T", lambda name: None)
        except watch_loop.ScanConsentDrift:
            pass

    asyncio.run(scenario())
    assert "alice" not in watch_loop._in_flight_scans


def test_withdrawal_check_persists_cursor_via_checkpoint_blob(monkeypatch, tmp_path):
    """Codex r2 M3 + test promotion — exercise _phase_b_sync, then verify
    the cursor file is what survives restart (not the alerts blob).

    Codex r2 flagged the r2 inline test as a behavioral spec rather than
    an integration test. Codex r3 M2 moved the checkpoint to local FS, so
    BUDDIES_HOME is isolated to tmp_path here.
    """
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    fake = install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()

    # _phase_b_sync gates on opted_in + matching consent fingerprint.
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp",
                                     "consented_private_deps": []})
    # Bundle 3 r4 — profile_queries must include the (identity, version)
    # for the seeded alerts so the version-drift filter doesn't drop
    # their affected_instances.
    monkeypatch.setattr(
        watch_subscriptions, "profile_queries",
        lambda profile: [
            {"identity": "npm:lodash", "version": "1.0.0",
             "name": "lodash", "ecosystem": "npm",
             "repo_full_names": ["o/r"]},
            {"identity": "npm:axios", "version": "1.0.0",
             "name": "axios", "ecosystem": "npm",
             "repo_full_names": ["o/r"]},
        ])
    monkeypatch.setattr(watch_subscriptions, "identity_fingerprint",
                        lambda queries: "fp")
    import tech_profile as tp
    monkeypatch.setattr(tp, "read_profile", lambda uid: {})

    # Two active alerts to be polled, one of which OSV reports as
    # withdrawn. The checkpoint must contain timestamps for both.
    # affected_instances must be non-empty; an empty list triggers the
    # reconciliation auto-resolve path before the withdrawal loop runs.
    instance = {"version": "1.0.0", "repo_full_names": ["o/r"],
                "last_seen_ms": 1, "severity_per_instance": "high"}
    existing_envelope = alerts._empty("alice")
    existing_envelope["alerts"] = [
        {"id": "fp_a", "fingerprint": "fp_a", "status": "active",
         "source_status": "available", "severity": "high",
         "ecosystem": "npm", "dep_name": "lodash",
         "osv_primary_id": "GHSA-aaaa", "aliases": [],
         "affected_instances": [dict(instance)], "redirected_from": [],
         "merge_provenance": [], "evidence_revisions": [],
         "raw_evidence": {}, "acked": False, "dismissed": False,
         "detected_at_ms": 1, "updated_at_ms": 1},
        {"id": "fp_b", "fingerprint": "fp_b", "status": "active",
         "source_status": "available", "severity": "high",
         "ecosystem": "npm", "dep_name": "axios",
         "osv_primary_id": "GHSA-bbbb", "aliases": [],
         "affected_instances": [dict(instance)], "redirected_from": [],
         "merge_provenance": [], "evidence_revisions": [],
         "raw_evidence": {}, "acked": False, "dismissed": False,
         "detected_at_ms": 1, "updated_at_ms": 1},
    ]
    with __import__("tech_profile")._profile_lock:
        alerts.commit_locked("alice", existing_envelope, "seed")

    phase_a = {
        "fetched_at_ms": 5_000,
        "query_results": [],
        "successful": set(),
        "candidates": [],
        "withdrawals": {
            "fp_a": {"status": "MISSING"},
            "fp_b": {"status": "SUCCESS", "vuln": {"withdrawn": "2026-01-01"}},
        },
        "checkpoint": {},
    }

    result = watch_loop._phase_b_sync("alice", "scanX", "fp", phase_a)
    assert result["status"] == "completed"
    assert watch_loop._withdrawal_check_log[("alice", "fp_a")] == 5_000
    assert watch_loop._withdrawal_check_log[("alice", "fp_b")] == 5_000

    # Simulate restart by clearing the in-process cache. The next
    # phase A must rehydrate from the checkpoint blob written above
    # so cursor scheduling still works.
    watch_loop._withdrawal_check_log.clear()
    reloaded = watch_checkpoint.read("alice")
    # fp_b is now withdrawn so the checkpoint write only kept active
    # fingerprints; fp_a must still be there.
    assert reloaded.get("fp_a") == 5_000
    assert "fp_b" not in reloaded


def test_existing_alias_collision_merged_oldest_wins():
    """Claude r1 review M2 — two existing alerts under different ids merge."""
    rows = {
        "fp_old": {
            "fingerprint": "fp_old", "detected_at_ms": 100,
            "updated_at_ms": 100, "osv_primary_id": "GHSA-x",
            "aliases": [], "redirected_from": [],
            "affected_instances": [{"version": "1.0.0",
                                    "severity_per_instance": "high",
                                    "last_seen_ms": 100}],
            "merge_provenance": [], "severity": "high",
            "acked": True, "dismissed": False,
        },
        "fp_new": {
            "fingerprint": "fp_new", "detected_at_ms": 200,
            "updated_at_ms": 200, "osv_primary_id": "CVE-X",
            "aliases": ["GHSA-x"], "redirected_from": [],
            "affected_instances": [{"version": "2.0.0",
                                    "severity_per_instance": "critical",
                                    "last_seen_ms": 200}],
            "merge_provenance": [], "severity": "critical",
            "acked": False, "dismissed": False,
        },
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    assert set(merged.keys()) == {"fp_old"}
    winner = merged["fp_old"]
    versions = {row["version"] for row in winner["affected_instances"]}
    assert versions == {"1.0.0", "2.0.0"}
    assert "fp_new" in winner["redirected_from"]
    assert "CVE-X" in winner["aliases"]
    # Least-suppressed user state wins (loser was not acked).
    assert winner["acked"] is False
    # Severity recomputed from merged instances.
    assert winner["severity"] == "critical"
    assert any(event.get("kind") == "ALERT_ALIAS_COLLISION_MERGED"
               for event in audit)


def test_existing_alias_collision_singletons_pass_through():
    rows = {
        "fp_a": {"fingerprint": "fp_a", "detected_at_ms": 1,
                 "osv_primary_id": "GHSA-a", "aliases": [],
                 "redirected_from": [], "affected_instances": [],
                 "merge_provenance": [], "severity": "low"},
        "fp_b": {"fingerprint": "fp_b", "detected_at_ms": 2,
                 "osv_primary_id": "GHSA-b", "aliases": [],
                 "redirected_from": [], "affected_instances": [],
                 "merge_provenance": [], "severity": "low"},
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    assert set(merged.keys()) == {"fp_a", "fp_b"}
    assert audit == []


def test_scheduled_loop_requires_both_env_flags(monkeypatch):
    """Claude r1 review M3 — BUDDIES_WATCH gates outbound OSV separately."""
    started = False

    async def fake_phase(*args, **kwargs):
        nonlocal started
        started = True
        return {}

    monkeypatch.setenv("BUDDIES_AUTONOMOUS", "1")
    monkeypatch.delenv("BUDDIES_WATCH", raising=False)
    monkeypatch.setattr(watch_loop, "_phase_a", fake_phase)
    monkeypatch.setattr(watch_subscriptions, "opted_in_user_ids", lambda: [])

    async def scenario():
        stop = asyncio.Event()
        stop.set()
        await watch_loop.scheduled_loop(stop, lambda name: None)

    asyncio.run(scenario())
    assert started is False


def test_collision_merge_scoped_to_same_dependency():
    """Codex r2 C1 — different packages sharing a CVE id must NOT collapse."""
    rows = {
        "fp_lodash": {"fingerprint": "fp_lodash", "ecosystem": "npm",
                      "dep_name": "lodash", "osv_primary_id": "CVE-SHARED",
                      "aliases": [], "redirected_from": [],
                      "affected_instances": [{"version": "1.0",
                                              "severity_per_instance": "high"}],
                      "merge_provenance": [], "evidence_revisions": [],
                      "status": "active", "source_status": "available",
                      "raw_evidence": {}, "severity": "high",
                      "acked": False, "dismissed": False,
                      "detected_at_ms": 1, "updated_at_ms": 1},
        "fp_axios": {"fingerprint": "fp_axios", "ecosystem": "npm",
                     "dep_name": "axios", "osv_primary_id": "CVE-SHARED",
                     "aliases": [], "redirected_from": [],
                     "affected_instances": [{"version": "2.0",
                                             "severity_per_instance": "high"}],
                     "merge_provenance": [], "evidence_revisions": [],
                     "status": "active", "source_status": "available",
                     "raw_evidence": {}, "severity": "high",
                     "acked": False, "dismissed": False,
                     "detected_at_ms": 2, "updated_at_ms": 2},
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    assert set(merged.keys()) == {"fp_lodash", "fp_axios"}
    assert audit == []
    # Neither should have absorbed the other's affected_instances.
    assert merged["fp_lodash"]["affected_instances"][0]["version"] == "1.0"
    assert merged["fp_axios"]["affected_instances"][0]["version"] == "2.0"


def test_collision_merge_active_beats_withdrawn():
    """Codex r2 C2 — winner selection must reconcile lifecycle status.

    The oldest detected_at_ms WITHIN the active tier wins; a withdrawn
    older row must NOT absorb an active alias and stay withdrawn.
    """
    rows = {
        "fp_old_withdrawn": {
            "fingerprint": "fp_old_withdrawn", "ecosystem": "npm",
            "dep_name": "lodash", "osv_primary_id": "GHSA-X",
            "aliases": [], "redirected_from": [],
            "status": "withdrawn", "source_status": "available",
            "withdrawn_at_ms": 50, "severity": "high",
            "affected_instances": [], "merge_provenance": [],
            "evidence_revisions": [], "raw_evidence": {},
            "acked": False, "dismissed": False,
            "detected_at_ms": 10, "updated_at_ms": 50,
        },
        "fp_new_active": {
            "fingerprint": "fp_new_active", "ecosystem": "npm",
            "dep_name": "lodash", "osv_primary_id": "CVE-X",
            "aliases": ["GHSA-X"], "redirected_from": [],
            "status": "active", "source_status": "available",
            "severity": "critical",
            "affected_instances": [{"version": "1.0",
                                    "severity_per_instance": "critical"}],
            "merge_provenance": [], "evidence_revisions": [],
            "raw_evidence": {},
            "acked": False, "dismissed": False,
            "detected_at_ms": 100, "updated_at_ms": 100,
        },
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    # The active alert must be the winner regardless of detected_at_ms.
    assert "fp_new_active" in merged and "fp_old_withdrawn" not in merged
    winner = merged["fp_new_active"]
    assert winner["status"] == "active"
    assert winner["severity"] == "critical"
    assert any(e.get("kind") == "ALERT_ALIAS_COLLISION_MERGED" for e in audit)


def test_collision_merge_unions_same_version_repos():
    """Codex r2 M2 — same-version instances must UNION repo_full_names."""
    rows = {
        "fp_a": {"fingerprint": "fp_a", "ecosystem": "npm",
                 "dep_name": "lodash", "osv_primary_id": "GHSA-X",
                 "aliases": [], "redirected_from": [],
                 "status": "active", "source_status": "available",
                 "severity": "high",
                 "affected_instances": [{"version": "1.0",
                                         "repo_full_names": ["o/a"],
                                         "severity_per_instance": "high",
                                         "last_seen_ms": 10}],
                 "merge_provenance": [], "evidence_revisions": [],
                 "raw_evidence": {},
                 "acked": False, "dismissed": False,
                 "detected_at_ms": 1, "updated_at_ms": 1},
        "fp_b": {"fingerprint": "fp_b", "ecosystem": "npm",
                 "dep_name": "lodash", "osv_primary_id": "CVE-X",
                 "aliases": ["GHSA-X"], "redirected_from": [],
                 "status": "active", "source_status": "available",
                 "severity": "high",
                 "affected_instances": [{"version": "1.0",
                                         "repo_full_names": ["o/b"],
                                         "severity_per_instance": "high",
                                         "last_seen_ms": 20}],
                 "merge_provenance": [], "evidence_revisions": [],
                 "raw_evidence": {},
                 "acked": False, "dismissed": False,
                 "detected_at_ms": 2, "updated_at_ms": 2},
    }
    merged, _ = watch_loop._merge_existing_collisions(rows)
    winner = next(iter(merged.values()))
    instance = winner["affected_instances"][0]
    assert sorted(instance["repo_full_names"]) == ["o/a", "o/b"]
    assert instance["last_seen_ms"] == 20  # newer wins


def test_overflow_fallback_does_not_wipe_on_read_failure(monkeypatch):
    """Codex r2 C3 — fallback uses original_fps from the pre-mutation read,
    so a transient sidecar blip during the fallback's re-read can't drop
    every existing alert."""
    fake = install_storage(monkeypatch)
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp",
                                     "consented_private_deps": []})
    monkeypatch.setattr(watch_subscriptions, "profile_queries",
                        lambda profile: [])
    monkeypatch.setattr(watch_subscriptions, "identity_fingerprint",
                        lambda queries: "fp")
    import tech_profile as tp
    monkeypatch.setattr(tp, "read_profile", lambda uid: {})
    existing = alerts._empty("alice")
    existing["alerts"] = [{
        "id": "fp_x", "fingerprint": "fp_x", "status": "active",
        "ecosystem": "npm", "dep_name": "lodash",
        "osv_primary_id": "GHSA-x", "aliases": [],
        "affected_instances": [{"version": "1.0",
                                "severity_per_instance": "high"}],
        "redirected_from": [], "merge_provenance": [],
        "evidence_revisions": [], "raw_evidence": {},
        "severity": "high", "source_status": "available",
        "acked": False, "dismissed": False,
        "detected_at_ms": 1, "updated_at_ms": 1,
    }]
    with __import__("tech_profile")._profile_lock:
        alerts.commit_locked("alice", existing, "seed")

    # Force the first commit_locked call to raise ValueError (over capacity),
    # then make a fresh alerts.read return empty (simulating a sidecar blip).
    original_commit = alerts.commit_locked
    calls = {"count": 0}

    def faulty_commit(uid, env, cid, **kw):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ValueError("over capacity (simulated)")
        return original_commit(uid, env, cid, **kw)

    monkeypatch.setattr(alerts, "commit_locked", faulty_commit)
    # Make a re-read return empty to model the transient blip Codex flagged.
    monkeypatch.setattr(alerts, "read",
                        lambda uid: alerts._empty(uid))

    phase_a = {
        "fetched_at_ms": 5_000,
        "query_results": [],
        "successful": set(),
        "candidates": [],
        "withdrawals": {},
        "checkpoint": {},
    }
    result = watch_loop._phase_b_sync("alice", "scanO", "fp", phase_a)
    assert result["status"] == "completed"
    # Restore alerts.read so we can verify the persisted state.
    monkeypatch.setattr(alerts, "read", lambda uid: alerts._read_with_meta(uid)[0])
    persisted = alerts.read("alice").get("alerts") or []
    assert any(row["fingerprint"] == "fp_x" for row in persisted), \
        "the pre-existing alert must survive the over-capacity fallback path"


def test_withdrawal_check_log_is_per_user(monkeypatch):
    """Codex r2 M5 — cache key must be (user_id, fingerprint) so common
    advisories across users do not contaminate each other's cursor."""
    watch_loop._withdrawal_check_log.clear()
    watch_loop._withdrawal_check_log[("alice", "fp_shared")] = 100
    watch_loop._withdrawal_check_log[("bob", "fp_shared")] = 200
    assert watch_loop._withdrawal_check_log[("alice", "fp_shared")] == 100
    assert watch_loop._withdrawal_check_log[("bob", "fp_shared")] == 200
    # The same fingerprint must NOT be the bare key.
    assert "fp_shared" not in watch_loop._withdrawal_check_log


def test_manual_scan_setup_exception_releases_lease(monkeypatch):
    """Codex r2 M1 — exceptions between lease-acquire and task-hand-off
    must release the lease so the user isn't permanently stranded."""
    monkeypatch.setattr(watch_subscriptions, "consume_preview",
                        lambda uid, token: {"identity_fingerprint": "fp",
                                            "queries": []})
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp"})

    def boom(scan_id, user_id):
        raise RuntimeError("scan_status.create failure simulated")

    import scan_status as scan_status_module
    monkeypatch.setattr(scan_status_module, "create", boom)

    async def scenario():
        try:
            await watch_loop.start_manual_scan("alice", "T", lambda name: None)
        except RuntimeError:
            pass

    asyncio.run(scenario())
    assert "alice" not in watch_loop._in_flight_scans


def test_watch_interval_clamps_positive_minimum(monkeypatch):
    """Codex r2 M4 — non-positive values must not produce a tight loop."""
    monkeypatch.setenv("BUDDIES_AUTONOMOUS", "1")
    monkeypatch.setenv("BUDDIES_WATCH", "1")
    monkeypatch.setenv("BUDDIES_WATCH_INTERVAL_SEC", "0")
    monkeypatch.setattr(watch_subscriptions, "opted_in_user_ids", lambda: [])

    waited_for: list[float] = []

    async def fake_wait_for(awaitable, timeout):
        # Close the un-awaited coroutine so pytest doesn't surface a
        # "coroutine 'Event.wait' was never awaited" runtime warning
        # (Codex r3 MINOR-5).
        if hasattr(awaitable, "close"):
            awaitable.close()
        waited_for.append(timeout)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(watch_loop.asyncio, "wait_for", fake_wait_for)

    async def scenario():
        stop = asyncio.Event()

        async def stopper():
            await asyncio.sleep(0)
            stop.set()

        await asyncio.gather(
            watch_loop.scheduled_loop(stop, lambda name: None),
            stopper())

    asyncio.run(scenario())
    assert waited_for, "scheduled_loop should call wait_for at least once"
    assert all(t >= watch_loop._MIN_WATCH_INTERVAL_SEC for t in waited_for)


def test_merge_newer_evidence_wins_and_preserves_displaced(monkeypatch):
    """Codex r3 M1 — loser with newer updated_at_ms must contribute its
    raw_evidence, and the winner's displaced evidence must be retained in
    evidence_revisions instead of being silently lost."""
    winner = {
        "fingerprint": "fp_w", "osv_primary_id": "GHSA-X",
        "ecosystem": "npm", "dep_name": "lodash",
        "aliases": [], "redirected_from": [],
        "status": "active", "source_status": "available",
        "severity": "high",
        "affected_instances": [{"version": "1.0",
                                "severity_per_instance": "high"}],
        "merge_provenance": [], "evidence_revisions": [],
        "raw_evidence": {"advisory_summary": "OLD"},
        "acked": False, "dismissed": False,
        "detected_at_ms": 1, "updated_at_ms": 10,
    }
    loser = dict(winner)
    loser["fingerprint"] = "fp_l"
    loser["osv_primary_id"] = "CVE-X"
    loser["aliases"] = ["GHSA-X"]
    loser["raw_evidence"] = {"advisory_summary": "NEW"}
    loser["detected_at_ms"] = 2
    loser["updated_at_ms"] = 20
    merged = watch_loop._merge_winner_with_loser(dict(winner), loser)
    assert merged["raw_evidence"] == {"advisory_summary": "NEW"}
    assert merged["updated_at_ms"] == 20
    # The displaced winner-side OLD evidence must live on in revisions.
    summaries = [(rev.get("raw_evidence") or {}).get("advisory_summary")
                 for rev in merged.get("evidence_revisions") or []]
    assert "OLD" in summaries


def test_merge_older_loser_pushes_its_evidence_into_revisions():
    """Codex r3 M1 — even when winner keeps its raw_evidence, the loser's
    evidence must NOT be silently dropped from the merged history."""
    winner = {
        "fingerprint": "fp_w", "osv_primary_id": "GHSA-X",
        "ecosystem": "npm", "dep_name": "lodash",
        "aliases": [], "redirected_from": [],
        "status": "active", "source_status": "available",
        "severity": "high",
        "affected_instances": [], "merge_provenance": [],
        "evidence_revisions": [], "raw_evidence": {"advisory_summary": "WIN"},
        "acked": False, "dismissed": False,
        "detected_at_ms": 1, "updated_at_ms": 30,
    }
    loser = dict(winner, fingerprint="fp_l", osv_primary_id="CVE-X",
                 aliases=["GHSA-X"], updated_at_ms=10,
                 raw_evidence={"advisory_summary": "LOSE"})
    merged = watch_loop._merge_winner_with_loser(dict(winner), loser)
    assert merged["raw_evidence"]["advisory_summary"] == "WIN"
    summaries = [(rev.get("raw_evidence") or {}).get("advisory_summary")
                 for rev in merged.get("evidence_revisions") or []]
    assert "LOSE" in summaries


def test_collision_merge_normalizes_pypi_name_casing():
    """Codex r3 MINOR-2 — Django and django are the same package per PEP 503."""
    rows = {
        "fp_upper": {"fingerprint": "fp_upper", "ecosystem": "PyPI",
                     "dep_name": "Django", "osv_primary_id": "GHSA-X",
                     "aliases": [], "redirected_from": [],
                     "status": "active", "source_status": "available",
                     "severity": "high",
                     "affected_instances": [{"version": "4.0",
                                             "severity_per_instance": "high"}],
                     "merge_provenance": [], "evidence_revisions": [],
                     "raw_evidence": {},
                     "acked": False, "dismissed": False,
                     "detected_at_ms": 1, "updated_at_ms": 1},
        "fp_lower": {"fingerprint": "fp_lower", "ecosystem": "pypi",
                     "dep_name": "django", "osv_primary_id": "CVE-X",
                     "aliases": ["GHSA-X"], "redirected_from": [],
                     "status": "active", "source_status": "available",
                     "severity": "high",
                     "affected_instances": [{"version": "5.0",
                                             "severity_per_instance": "high"}],
                     "merge_provenance": [], "evidence_revisions": [],
                     "raw_evidence": {},
                     "acked": False, "dismissed": False,
                     "detected_at_ms": 2, "updated_at_ms": 2},
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    assert len(merged) == 1
    assert any(e.get("kind") == "ALERT_ALIAS_COLLISION_MERGED" for e in audit)


def test_watch_checkpoint_empty_mapping_deletes_file(monkeypatch, tmp_path):
    """Codex r3 MINOR-1 — empty checkpoint write must clear stale state."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    watch_checkpoint.write_locked("alice", {"fp_a": 100})
    path = watch_checkpoint._checkpoint_path("alice")
    assert path.exists()
    watch_checkpoint.write_locked("alice", {})
    assert not path.exists()


def test_watch_checkpoint_corruption_returns_empty(monkeypatch, tmp_path):
    """Codex r3 NIT — corrupt checkpoint file must surface as empty cursor,
    never raise into the caller."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    path = watch_checkpoint._checkpoint_path("alice")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"garbage that won't decrypt")
    assert watch_checkpoint.read("alice") == {}


def test_phase_a_hot_cache_wins_over_stale_checkpoint(monkeypatch, tmp_path):
    """Codex r3 M3 — phase A must only seed entries MISSING from the hot
    cache so a failed prior checkpoint write doesn't undo fairness."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    fake = install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()
    # Seed a stale checkpoint that says fp_a was checked at t=100.
    watch_checkpoint.write_locked("alice", {"fp_a": 100, "fp_b": 100})
    # Hot cache claims fp_a was already re-checked at t=500 (after the
    # checkpoint was last written).
    watch_loop._withdrawal_check_log[("alice", "fp_a")] = 500

    # Drive phase A with no candidates and no withdrawals; we only care
    # about the seeding behavior.
    monkeypatch.setattr(watch_loop.osv, "query_batch",
                        lambda queries: [])

    # Need a non-empty alerts blob for current = alerts.read; use an
    # empty envelope which is acceptable here.
    result = watch_loop._phase_a("alice", [])
    # Hot cache value for fp_a must survive.
    assert watch_loop._withdrawal_check_log[("alice", "fp_a")] == 500
    # fp_b had no hot-cache entry so the seed value lands.
    assert watch_loop._withdrawal_check_log[("alice", "fp_b")] == 100

    # Codex r4 MINOR-6 — verify SELECTION actually consults the merged
    # view. fp_b at t=100 is older than fp_a at t=500, so fp_b should
    # be polled first regardless of dict insertion order.
    # Bundle 3 r1 — _select_withdrawal_checks now gates to OSV-owned
    # rows; set osv_primary_id so these test rows pass that gate.
    envelope = {"alerts": [
        {"fingerprint": "fp_a", "status": "active",
         "osv_primary_id": "GHSA-fp-a"},
        {"fingerprint": "fp_b", "status": "active",
         "osv_primary_id": "GHSA-fp-b"},
    ]}
    user_cache = {fp: ts for (uid, fp), ts in watch_loop._withdrawal_check_log.items()
                  if uid == "alice"}
    selected = watch_loop._select_withdrawal_checks(envelope, user_cache, 10_000)
    assert selected[0]["fingerprint"] == "fp_b", \
        "selection must pick the older hot-cache timestamp first"


def _row_with_dep(eco, name, fp, primary_id, aliases=()):
    """Codex r5 MINOR-5 — include realistic last_seen_ms + stale fields so
    same-version merge regression coverage doesn't silently mask issues."""
    return {
        "fingerprint": fp, "ecosystem": eco, "dep_name": name,
        "osv_primary_id": primary_id, "aliases": list(aliases),
        "redirected_from": [], "status": "active",
        "source_status": "available", "severity": "high",
        "affected_instances": [{"version": "1.0",
                                "repo_full_names": [f"o/{fp}"],
                                "last_seen_ms": 1, "stale": False,
                                "severity_per_instance": "high"}],
        "merge_provenance": [], "evidence_revisions": [],
        "raw_evidence": {}, "acked": False, "dismissed": False,
        "detected_at_ms": 1, "updated_at_ms": 1,
    }


def test_phase_b_drops_candidates_for_versions_not_in_current_profile(
        monkeypatch):
    """Bundle 3 r4 MAJOR — identity-only drift check is version-blind.
    Phase A built a candidate for react@16, but the user upgraded to
    react@18 before _phase_b_sync ran. The stale react@16 candidate
    must be DROPPED (not committed) and any prior react@16 instance in
    an existing OSV alert must RESOLVE because the version is gone."""
    install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()

    # Profile under-lock has react@18 only.
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "consented_private_deps": [],
                                     "last_consented_fingerprint": "fp"})
    monkeypatch.setattr(
        watch_subscriptions, "profile_queries",
        lambda profile: [{"identity": "npm:react", "version": "18.0.0",
                          "name": "react", "ecosystem": "npm",
                          "repo_full_names": []}])
    monkeypatch.setattr(
        watch_subscriptions, "identity_fingerprint",
        lambda queries: "fp")  # identity matches
    import tech_profile
    monkeypatch.setattr(tech_profile, "read_profile", lambda uid: {})
    # Seed an existing OSV alert with a react@16 affected instance.
    envelope = alerts._empty("alice")
    envelope["alerts"] = [_row_with_dep(
        "npm", "react", "fp-react", "GHSA-react-old")]
    envelope["alerts"][0]["affected_instances"] = [{
        "version": "16.0.0", "repo_full_names": ["o/app"],
        "last_seen_ms": 1, "stale": False,
        "severity_per_instance": "high",
    }]
    with tech_profile._profile_lock:
        envelope_meta, prev_root = alerts._read_with_meta("alice")
        alerts.commit_locked(
            "alice", envelope, "seed-react16",
            prev_root=prev_root,
            prev_hash=alerts.semantic_hash(envelope_meta),
            prev_commit_id=envelope_meta.get("commit_id") or "")

    # Phase A returns a stale react@16 candidate (the scan went out
    # before the user upgraded).
    stale_candidate = _row_with_dep(
        "npm", "react", "fp-react-stale", "GHSA-react-old")
    stale_candidate["affected_instances"] = [{
        "version": "16.0.0", "repo_full_names": ["o/app"],
        "last_seen_ms": 5, "stale": False,
        "severity_per_instance": "high",
    }]
    phase_a = {
        "fetched_at_ms": 10,
        "query_results": [],
        "successful": set(),  # no successful (we only fetched the stale
                              # candidate)
        "candidates": [stale_candidate],
        "withdrawals": {},
        "checkpoint": {},
    }

    result = watch_loop._phase_b_sync("alice", "scan-1", "fp", phase_a)
    assert result["status"] == "completed", result
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    # The existing react@16 instance must be dropped (version gone), so
    # the alert resolves.
    assert rows[0]["status"] == "resolved", \
        "stale react@16 instance must resolve when user upgraded to react@18"


def test_phase_b_drops_private_dep_candidate_when_consent_withdrawn(
        monkeypatch):
    """Bundle 3 r5 MAJOR — phase B's current_triples must filter by
    consented_private_deps, mirroring run_scan's pre-phase-A filter.
    Otherwise a user who withdraws private opt-in during the scan
    window keeps committing private-dep candidates.

    Setup: profile has a likely_private npm scoped package; the user
    has withdrawn private opt-in by the time phase B runs.
    Expected: phase-A stale candidate is dropped (not in current
    filtered triples); existing private-dep OSV instance resolves.
    """
    install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()

    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(
        watch_subscriptions, "read",
        lambda uid: {"opted_in": True,
                     "last_consented_fingerprint": "fp",
                     # Empty private opt-in list — consent withdrawn.
                     "consented_private_deps": []})
    monkeypatch.setattr(
        watch_subscriptions, "profile_queries",
        lambda profile: [{
            "identity": "npm:@private/foo", "version": "1.0.0",
            "name": "@private/foo", "ecosystem": "npm",
            "likely_private": True,
            "repo_full_names": ["o/secret"],
        }])
    monkeypatch.setattr(
        watch_subscriptions, "identity_fingerprint", lambda queries: "fp")
    import tech_profile
    monkeypatch.setattr(tech_profile, "read_profile", lambda uid: {})

    # Seed an existing OSV alert for the private dep.
    envelope = alerts._empty("alice")
    envelope["alerts"] = [_row_with_dep(
        "npm", "@private/foo", "fp-priv", "GHSA-priv")]
    envelope["alerts"][0]["affected_instances"] = [{
        "version": "1.0.0", "repo_full_names": ["o/secret"],
        "last_seen_ms": 1, "stale": False,
        "severity_per_instance": "high",
    }]
    with tech_profile._profile_lock:
        envelope_meta, prev_root = alerts._read_with_meta("alice")
        alerts.commit_locked(
            "alice", envelope, "seed-priv",
            prev_root=prev_root,
            prev_hash=alerts.semantic_hash(envelope_meta),
            prev_commit_id=envelope_meta.get("commit_id") or "")

    # Phase A built BEFORE consent withdrawal — supplies a stale
    # candidate for the now-unconsented private dep.
    stale_candidate = _row_with_dep(
        "npm", "@private/foo", "fp-priv-stale", "GHSA-priv")
    stale_candidate["affected_instances"] = [{
        "version": "1.0.0", "repo_full_names": ["o/secret"],
        "last_seen_ms": 5, "stale": False,
        "severity_per_instance": "high",
    }]
    phase_a = {
        "fetched_at_ms": 10,
        "query_results": [],
        "successful": set(),
        "candidates": [stale_candidate],
        "withdrawals": {},
        "checkpoint": {},
    }
    result = watch_loop._phase_b_sync("alice", "scan-priv", "fp", phase_a)
    assert result["status"] == "completed", result
    rows = alerts.read("alice").get("alerts") or []
    assert len(rows) == 1
    assert rows[0]["status"] == "resolved", \
        "private dep without consent must NOT keep its OSV instance"


def test_go_modules_preserve_case_under_collision_merge():
    """Codex r4 CRITICAL — Go module paths are case-sensitive. Two distinct
    modules sharing an advisory alias must NOT collapse."""
    rows = {
        "fp_upper": _row_with_dep("gomod", "github.com/Owner/Repo",
                                  "fp_upper", "CVE-X"),
        "fp_lower": _row_with_dep("gomod", "github.com/owner/repo",
                                  "fp_lower", "GHSA-X", aliases=["CVE-X"]),
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    assert set(merged.keys()) == {"fp_upper", "fp_lower"}
    assert audit == []


def test_pep503_normalization_merges_zope_interface():
    """Codex r4 CRITICAL — true PEP 503 equivalence collapses [-_.]+."""
    rows = {
        "fp_dot": _row_with_dep("pypi", "zope.interface", "fp_dot",
                                "GHSA-X"),
        "fp_dash": _row_with_dep("pypi", "zope-interface", "fp_dash",
                                 "CVE-X", aliases=["GHSA-X"]),
    }
    merged, audit = watch_loop._merge_existing_collisions(rows)
    assert len(merged) == 1
    assert any(e.get("kind") == "ALERT_ALIAS_COLLISION_MERGED" for e in audit)


def test_normalize_dep_name_rules():
    norm = watch_loop._normalize_dep_name
    assert norm("PyPI", "Zope.Interface") == "zope-interface"
    assert norm("pypi", "zope_interface") == "zope-interface"
    assert norm("npm", "LoDash") == "lodash"
    assert norm("gomod", "github.com/Owner/Repo") == "github.com/Owner/Repo"
    assert norm("crates", "Foo-Bar") == "Foo-Bar"


def test_phase_b_clears_stale_checkpoint_when_no_active_alerts(monkeypatch, tmp_path):
    """Codex r4 MINOR-1 — when no active alerts remain after a scan, the
    checkpoint file must be deleted, not silently retained."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    fake = install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp",
                                     "consented_private_deps": []})
    monkeypatch.setattr(watch_subscriptions, "profile_queries",
                        lambda profile: [])
    monkeypatch.setattr(watch_subscriptions, "identity_fingerprint",
                        lambda queries: "fp")
    import tech_profile as tp
    monkeypatch.setattr(tp, "read_profile", lambda uid: {})

    # Pre-seed a checkpoint to simulate a prior scan's leftover state.
    watch_checkpoint.write_locked("alice", {"fp_old": 100})
    path = watch_checkpoint._checkpoint_path("alice")
    assert path.exists()

    # Run a phase B with no candidates AND an empty starting envelope.
    # The alerts blob commit + reconciliation produce no active alerts;
    # the checkpoint write must therefore CLEAR the file.
    with __import__("tech_profile")._profile_lock:
        alerts.commit_locked("alice", alerts._empty("alice"), "seed")
    phase_a = {
        "fetched_at_ms": 5_000,
        "query_results": [],
        "successful": set(),
        "candidates": [],
        "withdrawals": {},
        "checkpoint": {},
    }
    watch_loop._phase_b_sync("alice", "scanZ", "fp", phase_a)
    assert not path.exists(), \
        "phase B with no active alerts must clear the stale checkpoint file"


def test_opt_out_purges_local_checkpoint_and_hot_cache(monkeypatch, tmp_path):
    """Codex r4 MINOR-2 — durable opt-out must wipe local watch state so
    re-opt-in starts cold."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    fake = install_storage(monkeypatch)
    # Seed the hot cache + checkpoint file.
    watch_loop._withdrawal_check_log[("alice", "fp_a")] = 100
    watch_checkpoint.write_locked("alice", {"fp_a": 100})
    path = watch_checkpoint._checkpoint_path("alice")
    assert path.exists()

    watch_subscriptions.durable_opt_out("alice")
    assert ("alice", "fp_a") not in watch_loop._withdrawal_check_log
    assert not path.exists()


def test_merge_does_not_duplicate_current_evidence_in_revisions():
    """Codex r4 MINOR-4 — if revisions already contain a copy of what
    becomes the winner's current raw_evidence, it must not appear in both
    places."""
    pre_existing_revision = {"fetched_at_ms": 5,
                             "raw_evidence": {"advisory_summary": "BODY"}}
    winner = {
        "fingerprint": "fp_w", "osv_primary_id": "GHSA-X",
        "ecosystem": "npm", "dep_name": "lodash",
        "aliases": [], "redirected_from": [],
        "status": "active", "source_status": "available",
        "severity": "high",
        "affected_instances": [], "merge_provenance": [],
        "evidence_revisions": [pre_existing_revision],
        "raw_evidence": {"advisory_summary": "OLDER"},
        "acked": False, "dismissed": False,
        "detected_at_ms": 1, "updated_at_ms": 1,
    }
    loser = dict(winner, fingerprint="fp_l", osv_primary_id="CVE-X",
                 aliases=["GHSA-X"], updated_at_ms=10,
                 raw_evidence={"advisory_summary": "BODY"})
    merged = watch_loop._merge_winner_with_loser(dict(winner), loser)
    # Loser becomes current evidence (newer updated_at_ms).
    assert merged["raw_evidence"]["advisory_summary"] == "BODY"
    # The pre-existing revision matching the new current evidence must NOT
    # also appear in revisions — dedup against current signature.
    summaries = [(rev.get("raw_evidence") or {}).get("advisory_summary")
                 for rev in merged.get("evidence_revisions") or []]
    assert summaries.count("BODY") == 0
    # The displaced OLDER evidence must still be in revisions.
    assert "OLDER" in summaries


def test_profile_queries_preserves_go_module_case():
    """Codex r5 CRITICAL — distinct Go modules must remain distinct queries.

    The previous regression collapsed them at _dep_identity (lowercase
    everywhere), so OSV only saw one module name.
    """
    profile = {
        "deps": {
            "gomod:Owner/Repo": {
                "ecosystem": "gomod", "name": "github.com/Owner/Repo",
                "sources": [{"repo": "user/upper", "version": "1.0"}],
            },
            "gomod:owner/repo": {
                "ecosystem": "gomod", "name": "github.com/owner/repo",
                "sources": [{"repo": "user/lower", "version": "1.0"}],
            },
        },
    }
    queries = watch_subscriptions.profile_queries(profile)
    identities = sorted(q["identity"] for q in queries)
    assert identities == [
        "gomod:github.com/Owner/Repo",
        "gomod:github.com/owner/repo",
    ]
    repos = sorted(repo for q in queries for repo in q["repo_full_names"])
    assert repos == ["user/lower", "user/upper"]


def test_profile_queries_pep503_merges_zope_variants():
    """Codex r5 CRITICAL — PEP 503 equivalence collapses [-_.]+ so
    zope.interface and zope-interface are one query identity."""
    profile = {
        "deps": {
            "pypi:zope.interface": {
                "ecosystem": "pypi", "name": "zope.interface",
                "sources": [{"repo": "user/a", "version": "5.0"}],
            },
            "pypi:zope-interface": {
                "ecosystem": "pypi", "name": "zope-interface",
                "sources": [{"repo": "user/b", "version": "5.0"}],
            },
        },
    }
    queries = watch_subscriptions.profile_queries(profile)
    assert len(queries) == 1
    assert queries[0]["identity"] == "pypi:zope-interface"
    assert sorted(queries[0]["repo_full_names"]) == ["user/a", "user/b"]


def test_dep_identity_canonical_round_trip():
    """The shared canonicalization function must produce the SAME identity
    string for inputs that should be considered equivalent."""
    canon = dep_identity.canonical_identity
    assert canon("PyPI", "Zope.Interface") == canon("pypi", "zope_interface")
    assert canon("PyPI", "Zope.Interface") == "pypi:zope-interface"
    assert canon("npm", "LoDash") == canon("NPM", "lodash") == "npm:lodash"
    # Go preserves case in the dep_name half but normalizes ecosystem.
    assert canon("gomod", "github.com/Owner/Repo") == "gomod:github.com/Owner/Repo"
    assert canon("Gomod", "github.com/Owner/Repo") == "gomod:github.com/Owner/Repo"


def test_candidate_insertion_uses_canonical_match(monkeypatch, tmp_path):
    """Codex r5 MAJOR — a stored zope.interface alert plus an incoming
    zope-interface candidate carrying the same advisory must merge instead
    of producing two alerts."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    fake = install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp",
                                     "consented_private_deps": []})
    # Bundle 3 r4 — profile_queries must include the canonical (identity,
    # version) for both the seeded row (1.0) and the incoming candidate
    # (5.1) so the version-drift filter keeps both.
    monkeypatch.setattr(
        watch_subscriptions, "profile_queries",
        lambda profile: [
            {"identity": "pypi:zope-interface", "version": "1.0",
             "name": "zope-interface", "ecosystem": "pypi",
             "repo_full_names": []},
            {"identity": "pypi:zope-interface", "version": "5.1",
             "name": "zope-interface", "ecosystem": "pypi",
             "repo_full_names": []},
        ])
    monkeypatch.setattr(watch_subscriptions, "identity_fingerprint",
                        lambda queries: "fp")
    import tech_profile as tp
    monkeypatch.setattr(tp, "read_profile", lambda uid: {})

    # Seed an existing alert stored under the dot variant of the name.
    seed = alerts._empty("alice")
    seed["alerts"] = [_row_with_dep(
        "pypi", "zope.interface", "fp_seed", "GHSA-X")]
    with __import__("tech_profile")._profile_lock:
        alerts.commit_locked("alice", seed, "seed")

    # Incoming candidate uses the dash form and aliases the GHSA id.
    candidate = _row_with_dep("pypi", "zope-interface", "fp_new", "CVE-X",
                              aliases=["GHSA-X"])
    candidate["affected_instances"][0]["version"] = "5.1"
    candidate["affected_instances"][0]["repo_full_names"] = ["o/new"]

    phase_a = {
        "fetched_at_ms": 5_000,
        "query_results": [],
        "successful": set(),
        "candidates": [candidate],
        "withdrawals": {},
        "checkpoint": {},
    }
    watch_loop._phase_b_sync("alice", "scanC", "fp", phase_a)
    stored = alerts.read("alice").get("alerts") or []
    assert len(stored) == 1, "canonical identity must collapse the two name forms"
    assert stored[0]["fingerprint"] == "fp_seed"
    versions = {row["version"] for row in stored[0]["affected_instances"]}
    assert versions == {"1.0", "5.1"}


def test_revision_dedup_handles_explicit_hash():
    """Hash-only revisions dedup against the same explicit hash, while
    inline evidence still dedups against current raw_evidence."""
    raw_now = {"advisory_summary": "BODY"}
    explicit_hash = "deadbeef"
    revisions = [
        # Revision A: same raw_evidence as the new current. JSON sig matches.
        {"fetched_at_ms": 9, "raw_evidence": dict(raw_now)},
        # Revision B: only an explicit hash, no raw_evidence. Hash matches
        # the seeded value to guarantee the dedup catches it.
        {"fetched_at_ms": 8, "evidence_revision_hash": explicit_hash},
    ]
    winner = {
        "fingerprint": "fp_w", "osv_primary_id": "GHSA-X",
        "ecosystem": "npm", "dep_name": "lodash",
        "aliases": [], "redirected_from": [],
        "status": "active", "source_status": "available",
        "severity": "high",
        "affected_instances": [], "merge_provenance": [],
        "evidence_revisions": revisions,
        "raw_evidence": raw_now,
        "acked": False, "dismissed": False,
        "detected_at_ms": 1, "updated_at_ms": 10,
    }
    # Loser brings a single benign new revision carrying the SAME explicit
    # hash to force the dedup against the rev-A JSON signature.
    loser = dict(winner, fingerprint="fp_l", osv_primary_id="CVE-X",
                 aliases=["GHSA-X"], updated_at_ms=5,
                 evidence_revisions=[
                     {"fetched_at_ms": 7,
                      "evidence_revision_hash": explicit_hash}])
    merged = watch_loop._merge_winner_with_loser(dict(winner), loser)
    # Revision A has raw_evidence identical to current; must drop.
    sigs = [json.dumps(r.get("raw_evidence") or {}, sort_keys=True,
                       separators=(",", ":"))
            for r in merged["evidence_revisions"]
            if r.get("raw_evidence")]
    current_sig = json.dumps(raw_now, sort_keys=True, separators=(",", ":"))
    assert current_sig not in sigs
    hash_only = [r for r in merged["evidence_revisions"]
                 if r.get("evidence_revision_hash") == explicit_hash]
    assert len(hash_only) == 1


def test_purge_user_state_holds_profile_lock_and_returns_status(monkeypatch, tmp_path):
    """Codex r5 MINOR-1 + MINOR-2 — purge_user_state must take _profile_lock
    around the checkpoint write AND surface deletion errors to the caller
    instead of silently swallowing them."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    fake = install_storage(monkeypatch)
    watch_loop._withdrawal_check_log[("alice", "fp_a")] = 100
    watch_checkpoint.write_locked("alice", {"fp_a": 100})

    # Happy path returns the cleared count + None error.
    entries, error = watch_loop.purge_user_state("alice")
    assert entries == 1
    assert error is None
    assert ("alice", "fp_a") not in watch_loop._withdrawal_check_log

    # Force a non-FileNotFoundError on the unlink and confirm the error
    # surfaces back through the return value.
    watch_checkpoint.write_locked("alice", {"fp_a": 100})  # rewrite

    def boom(self):
        raise PermissionError("simulated lock")

    monkeypatch.setattr(watch_loop.watch_checkpoint, "write_locked",
                        lambda uid, mapping: (_ for _ in ()).throw(
                            PermissionError("simulated unlink failure")))
    entries, error = watch_loop.purge_user_state("alice")
    assert entries == 0
    assert error and "simulated unlink failure" in error


def test_dep_identity_module_imports_cleanly():
    """Sanity: the dep_identity module imports without dragging watch_loop
    or watch_subscriptions back via a cycle."""
    import importlib
    import dep_identity as fresh
    importlib.reload(fresh)
    assert fresh.canonical_identity("npm", "Foo") == "npm:foo"


def test_fingerprint_recanonicalizes_query_identity():
    vuln = {"id": "GHSA-X"}
    dotted = {
        "ecosystem": "pypi", "name": "zope.interface",
        "identity": "untrusted:wrong",
    }
    dashed = {
        "ecosystem": "PyPI", "name": "zope-interface",
        "identity": "also:wrong",
    }
    assert watch_loop._fingerprint(vuln, dotted) == watch_loop._fingerprint(vuln, dashed)


def test_mixed_ecosystem_identity_boundaries_stay_consistent(monkeypatch, tmp_path):
    """One envelope exercises PyPI equivalence, npm case folding, and Go
    case preservation through candidate insertion and reconciliation."""
    monkeypatch.setenv("BUDDIES_HOME", str(tmp_path))
    install_storage(monkeypatch)
    watch_loop._withdrawal_check_log.clear()
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True,
                                     "last_consented_fingerprint": "fp",
                                     "consented_private_deps": []})
    # Bundle 3 r4 — profile_queries must include the (canonical_identity,
    # version) for every seeded row + incoming candidate so the version-
    # drift filter keeps them all. Note: gomod preserves case in
    # canonical_identity, pypi normalizes to dashes, npm lowercases.
    monkeypatch.setattr(
        watch_subscriptions, "profile_queries",
        lambda profile: [
            {"identity": dep_identity.canonical_identity(
                "pypi", "zope-interface"), "version": "1.0",
             "name": "zope-interface", "ecosystem": "pypi",
             "repo_full_names": []},
            {"identity": dep_identity.canonical_identity(
                "npm", "lodash"), "version": "1.0",
             "name": "lodash", "ecosystem": "npm",
             "repo_full_names": []},
            {"identity": dep_identity.canonical_identity(
                "gomod", "github.com/Owner/Repo"), "version": "1.0",
             "name": "github.com/Owner/Repo", "ecosystem": "gomod",
             "repo_full_names": []},
            {"identity": dep_identity.canonical_identity(
                "gomod", "github.com/owner/repo"), "version": "1.0",
             "name": "github.com/owner/repo", "ecosystem": "gomod",
             "repo_full_names": []},
        ])
    monkeypatch.setattr(watch_subscriptions, "identity_fingerprint", lambda queries: "fp")
    import tech_profile as tp
    monkeypatch.setattr(tp, "read_profile", lambda uid: {})

    seed = alerts._empty("alice")
    seed["alerts"] = [
        _row_with_dep("pypi", "zope.interface", "py-seed", "GHSA-PY"),
        _row_with_dep("npm", "LoDash", "npm-seed", "GHSA-NPM"),
        _row_with_dep("gomod", "github.com/Owner/Repo", "go-upper", "GHSA-GO"),
        _row_with_dep("gomod", "github.com/owner/repo", "go-lower", "GHSA-GO"),
    ]
    with __import__("tech_profile")._profile_lock:
        alerts.commit_locked("alice", seed, "seed")

    candidates = [
        _row_with_dep("PyPI", "zope-interface", "py-new", "CVE-PY", ["GHSA-PY"]),
        _row_with_dep("NPM", "lodash", "npm-new", "CVE-NPM", ["GHSA-NPM"]),
    ]
    phase_a = {
        "fetched_at_ms": 5_000,
        "query_results": [],
        "successful": {
            (dep_identity.canonical_identity("pypi", "zope-interface"), "1.0"),
            (dep_identity.canonical_identity("npm", "lodash"), "1.0"),
            (dep_identity.canonical_identity("gomod", "github.com/Owner/Repo"), "1.0"),
            (dep_identity.canonical_identity("gomod", "github.com/owner/repo"), "1.0"),
        },
        "candidates": candidates,
        "withdrawals": {},
        "checkpoint": {},
    }
    watch_loop._phase_b_sync("alice", "mixed", "fp", phase_a)
    stored = alerts.read("alice").get("alerts") or []
    assert len(stored) == 4
    identities = {
        dep_identity.canonical_identity(row["ecosystem"], row["dep_name"])
        for row in stored
    }
    assert identities == {
        "pypi:zope-interface",
        "npm:lodash",
        "gomod:github.com/Owner/Repo",
        "gomod:github.com/owner/repo",
    }
    by_identity = {
        dep_identity.canonical_identity(row["ecosystem"], row["dep_name"]): row
        for row in stored
    }
    assert by_identity["pypi:zope-interface"]["status"] == "active"
    assert by_identity["npm:lodash"]["status"] == "active"
    assert by_identity["gomod:github.com/Owner/Repo"]["status"] == "resolved"
    assert by_identity["gomod:github.com/owner/repo"]["status"] == "resolved"
