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
