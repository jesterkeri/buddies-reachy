import os

from fastapi.testclient import TestClient

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")

import api
import auth
import scan_status


def test_manual_scan_returns_202_then_status(monkeypatch):
    scan_status.clear_for_tests()

    async def fake_start(user_id, token, resolver):
        scan_status.create("scan-test", user_id)
        scan_status.update("scan-test", status="completed", finished=True)
        return {"status": "accepted", "scan_id": "scan-test"}

    monkeypatch.setattr(api.watch_loop, "start_manual_scan", fake_start)
    client = TestClient(api.core_app)
    client.cookies.set(
        auth.AUTH_COOKIE_NAME,
        auth.mint_user_token(
            "0x1111111111111111111111111111111111111111", "alice", api._auth_cfg()
        ),
    )
    response = client.post(
        "/api/alerts/scan",
        headers={"Origin": "http://localhost:5173", "X-Buddies-CSRF": "1"},
        json={"user_id": "alice", "preview_token": "token"},
    )
    assert response.status_code == 202
    status = client.get(
        "/api/alerts/scan/scan-test",
        headers={"Origin": "http://localhost:5173"},
    )
    assert status.status_code == 200
    assert status.json()["status"] == "completed"


def _authed_client():
    client = TestClient(api.core_app)
    client.cookies.set(
        auth.AUTH_COOKIE_NAME,
        auth.mint_user_token(
            "0x1111111111111111111111111111111111111111", "alice", api._auth_cfg()
        ),
    )
    return client


def test_scan_status_foreign_entity_gets_404():
    # Per-user isolation: a scan started by alice must NOT be readable by bob, even
    # with a valid (unguessable) scan id that leaked. Owner still reads it fine.
    # Codex final-review MAJOR.
    scan_status.clear_for_tests()
    scan_status.create("scan-alice-secret", "alice")
    scan_status.update("scan-alice-secret", status="completed", finished=True)

    bob = TestClient(api.core_app)
    bob.cookies.set(
        auth.AUTH_COOKIE_NAME,
        auth.mint_user_token(
            "0x2222222222222222222222222222222222222222", "bob", api._auth_cfg()
        ),
    )
    foreign = bob.get(
        "/api/alerts/scan/scan-alice-secret",
        headers={"Origin": "http://localhost:5173"},
    )
    assert foreign.status_code == 404

    owner = _authed_client().get(
        "/api/alerts/scan/scan-alice-secret",
        headers={"Origin": "http://localhost:5173"},
    )
    assert owner.status_code == 200
    assert owner.json()["status"] == "completed"


def test_manual_registry_scan_returns_202_then_status(monkeypatch):
    scan_status.clear_for_tests()

    def fake_scan(user_id):
        return {"status": "completed", "alerts_added": 1, "new_critical": 0}

    monkeypatch.setitem(
        api.watch_loop._SOURCE_SCAN_FNS, "registry", fake_scan)
    response = _authed_client().post(
        "/api/alerts/scan/registry",
        headers={"Origin": "http://localhost:5173", "X-Buddies-CSRF": "1"},
        json={"user_id": "alice"},
    )
    assert response.status_code == 202
    scan_id = response.json()["scan_id"]
    assert scan_id.startswith("scan-registry-")
    # The task runs in the background; poll until finished.
    for _ in range(50):
        status = scan_status.get(scan_id) or {}
        if status.get("finished_at_ms"):
            break
        import time
        time.sleep(0.02)
    assert status["status"] == "completed"
    assert status["summary"]["alerts_added"] == 1


def test_manual_kev_scan_returns_202_then_status(monkeypatch):
    scan_status.clear_for_tests()

    def fake_scan(user_id):
        return {"status": "completed", "matches": 3, "new_critical": 0}

    monkeypatch.setitem(
        api.watch_loop._SOURCE_SCAN_FNS, "kev", fake_scan)
    response = _authed_client().post(
        "/api/alerts/scan/kev",
        headers={"Origin": "http://localhost:5173", "X-Buddies-CSRF": "1"},
        json={"user_id": "alice"},
    )
    assert response.status_code == 202
    scan_id = response.json()["scan_id"]
    assert scan_id.startswith("scan-kev-")
    for _ in range(50):
        status = scan_status.get(scan_id) or {}
        if status.get("finished_at_ms"):
            break
        import time
        time.sleep(0.02)
    assert status["status"] == "completed"
    assert status["summary"]["matches"] == 3


def test_manual_source_scan_rejects_unknown_source(monkeypatch):
    # Exercises the same-origin + auth + body-validation chain on the
    # registry path. An unknown source is caught upstream as a 404 because
    # FastAPI only routes /registry and /kev — sanity-check that the
    # /registry route requires user_id.
    response = _authed_client().post(
        "/api/alerts/scan/registry",
        headers={"Origin": "http://localhost:5173", "X-Buddies-CSRF": "1"},
        json={},
    )
    assert response.status_code == 400
    assert "user_id required" in response.json()["error"]


def test_manual_source_scan_single_flight():
    # Watch-loop-level unit test for the single-flight lease. Doesn't go
    # through the HTTP layer so we don't tangle with TestClient's per-
    # call event-loop lifecycle.
    import asyncio
    scan_status.clear_for_tests()
    api.watch_loop._in_flight_source_scans.clear()

    async def run():
        # Manually take the lease, then attempt to start.
        api.watch_loop._in_flight_source_scans.add(("registry", "alice"))
        try:
            try:
                await api.watch_loop.start_manual_source_scan(
                    "alice", "registry")
            except api.watch_loop.ScanAlreadyRunning:
                return "rejected"
            return "accepted"
        finally:
            api.watch_loop._in_flight_source_scans.discard(
                ("registry", "alice"))

    assert asyncio.run(run()) == "rejected"
