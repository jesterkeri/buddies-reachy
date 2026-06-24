"""Contract checks for the Reachy Mini health endpoint (GET /api/reachy/health)."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-reachy-health-"))

import api
import auth
from fastapi.testclient import TestClient


def _authed_client() -> tuple[TestClient, str]:
    client = TestClient(api.core_app)
    token = auth.mint_user_token(
        "0x1111111111111111111111111111111111111111",
        "ent-reachy-owner",
        api._auth_cfg(),
    )
    return client, token


def test_reachy_health_requires_auth() -> None:
    client = TestClient(api.core_app)
    assert client.get("/api/reachy/health").status_code == 401


def test_reachy_health_reports_sdk_absent() -> None:
    # In CI/dev the reachy_mini SDK is not installed, so the structured payload
    # must honestly report it: adapter loads (it lazy-imports the SDK), but the
    # body never connects, so ok is False and the error names the missing SDK.
    client, token = _authed_client()
    resp = client.get(
        "/api/reachy/health?mode=sim",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["mode"] == "sim"
    assert body["sdk_installed"] is False
    assert body["connected"] is False
    assert body["motion_tested"] is False
    assert "SDK is not installed" in body["error"]
    # the adapter file itself imports cleanly (the SDK import is deferred)
    assert body["adapter_loaded"] is True


def test_reachy_health_unknown_mode_falls_back_to_sim() -> None:
    client, token = _authed_client()
    resp = client.get(
        "/api/reachy/health?mode=bogus",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert resp.status_code == 200
    assert resp.json()["mode"] == "sim"
