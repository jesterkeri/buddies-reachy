import asyncio

import channel
import watch_loop
import watch_subscriptions


def test_real_scan_publishes_count_only_critical(monkeypatch):
    channel.clear()
    monkeypatch.setattr(watch_subscriptions, "read",
                        lambda uid: {"opted_in": True, "consented_private_deps": [],
                                     "last_consented_fingerprint": "fp"})
    monkeypatch.setattr(watch_subscriptions, "is_denied", lambda uid: False)
    monkeypatch.setattr(watch_loop, "_phase_a", lambda uid, queries: {})
    monkeypatch.setattr(watch_loop, "_phase_b_sync", lambda *args: {
        "status": "completed", "new_critical": 2, "audit_events": []})
    monkeypatch.setattr(watch_loop.alerts, "append_audit", lambda *args: None)

    async def no_trigger(msg, resolver):
        return None

    monkeypatch.setattr(watch_loop.triggers, "evaluate", no_trigger)
    asyncio.run(watch_loop.run_scan("alice", "s1", [], "fp", lambda name: None))
    assert channel.recent()[-1]["content"] == (
        "CRITICAL: 2 new OSV advisories require review in the ALERTS tab.")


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
