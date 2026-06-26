"""Contract checks for the Reachy control endpoints (pose / say / animate / idle).

These cover the gates that don't drive the robot — auth, input validation, and
the demo-deny lockout — so they pass with or without a daemon/SDK present and
never actually move the body.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-reachy-control-"))

import api
import auth
from fastapi.testclient import TestClient

_ORIGIN = "http://localhost:5173"


def _authed():
    client = TestClient(api.core_app)
    token = auth.mint_user_token(
        "0x1111111111111111111111111111111111111111",
        "ent-reachy-owner",
        api._auth_cfg(),
    )
    cookies = {auth.AUTH_COOKIE_NAME: token}
    headers = {"Origin": _ORIGIN, "X-Buddies-CSRF": "1"}
    return client, cookies, headers


def _post(path, body, *, auth_on=True, monkeypatch=None, demo=False):
    if demo and monkeypatch is not None:
        monkeypatch.setattr(api.demo_limits, "demo_mode", lambda: True)
    client, cookies, headers = _authed()
    return client.post(path, json=body, cookies=cookies if auth_on else None, headers=headers)


def test_control_endpoints_require_auth() -> None:
    client = TestClient(api.core_app)
    for path, body in [
        ("/api/reachy/pose", {"agent": "Buddy"}),
        ("/api/reachy/say", {"text": "hi"}),
        ("/api/reachy/animate", {"name": "dance"}),
        ("/api/reachy/idle", {"enabled": True}),
    ]:
        assert client.post(path, json=body).status_code == 401, path


def test_pose_rejects_unknown_agent() -> None:
    # validation happens before any robot drive, so this is safe with a live daemon
    assert _post("/api/reachy/pose", {"agent": "Nope"}).status_code == 400


def test_animate_rejects_unknown_animation() -> None:
    assert _post("/api/reachy/animate", {"name": "moonwalk"}).status_code == 400


def test_say_requires_text() -> None:
    assert _post("/api/reachy/say", {"text": "  "}).status_code == 400


def test_control_denied_in_demo(monkeypatch) -> None:
    # _deny_in_demo() fires before validation/drive, so a demo visitor is locked
    # out of every robot-control route (motion is never reachable in the demo)
    monkeypatch.setattr(api.demo_limits, "demo_mode", lambda: True)
    client, cookies, headers = _authed()
    for path, body in [
        ("/api/reachy/pose", {"agent": "Buddy"}),
        ("/api/reachy/say", {"text": "hi"}),
        ("/api/reachy/animate", {"name": "dance"}),
        ("/api/reachy/idle", {"enabled": True}),
    ]:
        assert client.post(path, json=body, cookies=cookies, headers=headers).status_code == 403, path


def test_idle_toggle(monkeypatch) -> None:
    # don't actually run the idle loop (it would drive the body); just verify the
    # toggle contract sets the flag and reports it back
    async def _noop():
        return None
    monkeypatch.setattr(api, "_reachy_idle_loop", _noop)
    client, cookies, headers = _authed()
    on = client.post("/api/reachy/idle", json={"enabled": True}, cookies=cookies, headers=headers)
    assert on.status_code == 200 and on.json()["idle"] is True
    off = client.post("/api/reachy/idle", json={"enabled": False}, cookies=cookies, headers=headers)
    assert off.status_code == 200 and off.json()["idle"] is False
    assert api._reachy_idle is False
