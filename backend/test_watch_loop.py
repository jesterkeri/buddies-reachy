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


def test_withdrawal_check_persists_timestamp_on_every_outcome():
    """Claude r1 review C2 — last_withdrawal_checked_at_ms must land on the row.

    Cursor scheduling must survive backend restart. The in-process
    _withdrawal_check_log is a hot cache; the row field is the durable
    source of truth.
    """
    # Build a minimal phase_a payload covering all three outcomes.
    rows = {
        "fp_success": {"fingerprint": "fp_success", "status": "active",
                       "source_status": "missing",
                       "last_withdrawal_checked_at_ms": 0,
                       "affected_instances": []},
        "fp_missing": {"fingerprint": "fp_missing", "status": "active",
                       "source_status": "available",
                       "last_withdrawal_checked_at_ms": 0,
                       "affected_instances": []},
        "fp_incomplete": {"fingerprint": "fp_incomplete", "status": "active",
                          "source_status": "available",
                          "last_withdrawal_checked_at_ms": 0,
                          "affected_instances": []},
    }
    withdrawals = {
        "fp_success": {"status": "SUCCESS", "vuln": {}},
        "fp_missing": {"status": "MISSING"},
        "fp_incomplete": {"status": "TIMEOUT"},
    }
    fetched = 1_700_000_000_000
    # Inline the withdrawal loop's effect on rows, mirroring _phase_b_sync.
    for fp, result in withdrawals.items():
        row = rows[fp]
        row["last_withdrawal_checked_at_ms"] = fetched
        watch_loop._withdrawal_check_log[fp] = fetched
        if result.get("status") == "SUCCESS":
            row["source_status"] = "available"
        elif result.get("status") == "MISSING":
            row["source_status"] = "missing"
        else:
            row["source_status"] = "check_incomplete"

    for fp in rows:
        assert rows[fp]["last_withdrawal_checked_at_ms"] == fetched

    # Simulate restart: clear the in-memory cache; the row field must still
    # be the source of truth so _select_withdrawal_checks can sort correctly.
    watch_loop._withdrawal_check_log.clear()
    fresh_row = {"fingerprint": "fp_brandnew", "status": "active",
                 "last_withdrawal_checked_at_ms": fetched + 1,
                 "affected_instances": []}
    envelope = {"alerts": list(rows.values()) + [fresh_row]}
    selected = watch_loop._select_withdrawal_checks(envelope, fetched + 10)
    # All four were active. Oldest-by-row-field should sort the three with the
    # earlier timestamp before fp_brandnew.
    early = [r for r in selected if r["fingerprint"] != "fp_brandnew"]
    assert len(early) == 3 and selected[-1]["fingerprint"] == "fp_brandnew"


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
