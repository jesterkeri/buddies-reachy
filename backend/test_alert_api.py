from fastapi.testclient import TestClient

import api
import scan_status


def test_manual_scan_returns_202_then_status(monkeypatch):
    scan_status.clear_for_tests()

    async def fake_start(user_id, token, resolver):
        scan_status.create("scan-test", user_id)
        scan_status.update("scan-test", status="completed", finished=True)
        return {"status": "accepted", "scan_id": "scan-test"}

    monkeypatch.setattr(api.watch_loop, "start_manual_scan", fake_start)
    client = TestClient(api.core_app)
    response = client.post(
        "/api/alerts/scan",
        headers={"Origin": "http://localhost:5173"},
        json={"user_id": "alice", "preview_token": "token"},
    )
    assert response.status_code == 202
    status = client.get(
        "/api/alerts/scan/scan-test",
        headers={"Origin": "http://localhost:5173"},
    )
    assert status.status_code == 200
    assert status.json()["status"] == "completed"
