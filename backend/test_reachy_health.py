"""Contract checks for the Reachy Mini health endpoint (GET /api/reachy/health).

These assert invariants that hold whether or not the reachy_mini SDK happens to
be installed in the test environment (it is absent in CI, present on a dev box
that ran the local sim setup), so the suite is not environment-dependent.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-reachy-health-"))

import api
import auth
from fastapi.testclient import TestClient

_REQUIRED_KEYS = {
    "ok",
    "mode",
    "sdk_installed",
    "daemon_cli",
    "daemon_cli_found",
    "adapter_loaded",
    "connected",
    "motion_tested",
    "error",
}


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


def test_reachy_health_payload_invariants() -> None:
    client, token = _authed_client()
    resp = client.get(
        "/api/reachy/health?mode=sim",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == _REQUIRED_KEYS
    assert isinstance(body["sdk_installed"], bool)
    assert isinstance(body["connected"], bool)
    assert isinstance(body["daemon_cli_found"], bool)
    assert body["mode"] == "sim"
    # ok is true only when the adapter loaded AND a body connected
    assert body["ok"] is (bool(body["adapter_loaded"]) and bool(body["connected"]))
    # no motion can be reported without a connected body
    assert not (body["motion_tested"] and not body["connected"])
    # honest error wiring: missing SDK or unreachable body names the cause
    if not body["sdk_installed"]:
        assert "SDK is not installed" in body["error"]
    elif not body["connected"]:
        assert body["error"]  # daemon/body unreachable -> non-empty reason


def test_reachy_health_check_function_matches_environment() -> None:
    # the pure check function reflects the actual SDK presence in this env
    result = api._reachy_health_check("sim", move=False)
    assert result["sdk_installed"] is bool(importlib.util.find_spec("reachy_mini"))
    assert result["adapter_loaded"] is True  # the adapter file always imports


def test_reachy_health_demo_denies_motion_and_redacts_path(monkeypatch) -> None:
    # In the public demo, move=1 must never actuate a body that might be attached
    # to a shared backend, and absolute daemon paths must not leak. These hold
    # whether or not a sim/daemon is reachable in the test environment.
    monkeypatch.setattr(api.demo_limits, "demo_mode", lambda: True)
    client, token = _authed_client()
    resp = client.get(
        "/api/reachy/health?mode=sim&move=1",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["motion_tested"] is False  # motion downgraded to read-only
    assert body["daemon_cli"] == ""        # absolute path redacted on a shared backend
    assert isinstance(body["daemon_cli_found"], bool)  # boolean still honest, no path


def test_reachy_health_unknown_mode_falls_back_to_sim() -> None:
    client, token = _authed_client()
    resp = client.get(
        "/api/reachy/health?mode=bogus",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert resp.status_code == 200
    assert resp.json()["mode"] == "sim"


class _BlockedSemaphore:
    """Stands in for the health-check semaphore and never grants acquire within
    the endpoint's 50ms window, so the busy short-circuit is exercised
    deterministically without racing two real requests through TestClient (which
    serializes them through its per-request portal anyway)."""

    async def acquire(self) -> bool:
        await asyncio.sleep(3600)
        return True

    def release(self) -> None:  # pragma: no cover - never reached (acquire blocks)
        pass


def test_reachy_health_reports_busy_when_a_check_is_in_flight(monkeypatch) -> None:
    # regression guard for the r1 DoS fix: a second caller must get a fast "busy"
    # reply instead of stacking another worker thread while a check holds the lock
    monkeypatch.setattr(api, "_reachy_health_sem", _BlockedSemaphore())
    client, token = _authed_client()
    resp = client.get(
        "/api/reachy/health?mode=sim",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert resp.status_code == 200
    assert "already running" in resp.json()["error"]
