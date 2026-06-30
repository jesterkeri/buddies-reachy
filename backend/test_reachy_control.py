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


def test_say_routes_through_shared_tts_engine(monkeypatch) -> None:
    # The "Say" button must go through the shared reachy/tts.py speak() (same
    # piper/pyttsx3 engine as the standalone voice process), not a private pyttsx3
    # call. Fake the loaded tts module so no audio device is touched.
    class _FakeTTS:
        def __init__(self):
            self.calls = []

        def speak(self, text, engine="auto", save_path=None):
            self.calls.append((text, engine))

    fake = _FakeTTS()
    monkeypatch.setattr(api, "_load_tts_mod", lambda: fake)
    result = api._reachy_say_local("ship it Buddy")
    assert result == {"ok": True}
    assert fake.calls == [("ship it Buddy", "auto")]


def test_say_reports_failure_cleanly(monkeypatch) -> None:
    # A synthesis error becomes a sanitized {ok:False} dict, never an exception.
    class _BoomTTS:
        def speak(self, *a, **k):
            raise RuntimeError("audio device gone")

    monkeypatch.setattr(api, "_load_tts_mod", lambda: _BoomTTS())
    result = api._reachy_say_local("hello")
    assert result["ok"] is False and "RuntimeError" in result["error"]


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


# ── /api/reachy/body (local spawn boundary) ─────────────────────────────────
# The supervisor is monkeypatched in every test below, so none spawn a process.

def test_body_requires_auth() -> None:
    client = TestClient(api.core_app)
    assert client.post("/api/reachy/body", json={"action": "start-sim"}).status_code == 401
    assert client.get("/api/reachy/body").status_code == 401


def test_body_rejects_unknown_action(monkeypatch) -> None:
    # validation is before any spawn dispatch
    assert _post("/api/reachy/body", {"action": "rm-rf"}).status_code == 400


def test_body_denied_in_demo(monkeypatch) -> None:
    monkeypatch.setattr(api.demo_limits, "demo_mode", lambda: True)
    client, cookies, headers = _authed()
    r = client.post("/api/reachy/body", json={"action": "start-sim"},
                    cookies=cookies, headers=headers)
    assert r.status_code == 403


def test_body_disabled_by_kill_switch(monkeypatch) -> None:
    monkeypatch.setenv("BUDDIES_BODY_SPAWN", "0")
    client, cookies, headers = _authed()
    r = client.post("/api/reachy/body", json={"action": "start-sim"},
                    cookies=cookies, headers=headers)
    assert r.status_code == 403


def test_body_start_dispatches_to_supervisor(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(api.reachy_supervisor, "start",
                        lambda action: calls.append(action) or {
                            "ok": True, "running": True, "mode": "sim",
                            "bridge_url": "http://127.0.0.1:6080", "children": {}})
    client, cookies, headers = _authed()
    r = client.post("/api/reachy/body", json={"action": "start-sim"},
                    cookies=cookies, headers=headers)
    assert r.status_code == 200 and r.json()["running"] is True
    assert calls == ["start-sim"]


def test_body_stop_dispatches_to_supervisor(monkeypatch) -> None:
    called = {"stop": False}
    monkeypatch.setattr(api.reachy_supervisor, "stop",
                        lambda: called.__setitem__("stop", True) or {
                            "ok": True, "running": False, "mode": "", "children": {}})
    client, cookies, headers = _authed()
    r = client.post("/api/reachy/body", json={"action": "stop"},
                    cookies=cookies, headers=headers)
    assert r.status_code == 200 and r.json()["running"] is False
    assert called["stop"] is True


def test_body_status_reports_disabled_in_demo(monkeypatch) -> None:
    monkeypatch.setattr(api.demo_limits, "demo_mode", lambda: True)
    client, cookies, headers = _authed()
    r = client.get("/api/reachy/body", cookies=cookies, headers=headers)
    assert r.status_code == 200 and r.json()["enabled"] is False


def test_comms_hook_starts_sim_and_returns_buddy_reply(monkeypatch) -> None:
    # the headline path: a chat turn "start the sim" spawns via the supervisor
    # (monkeypatched) and returns Buddy's deterministic confirmation, no LLM call.
    calls = []
    monkeypatch.setattr(api.reachy_supervisor, "start",
                        lambda action: calls.append(action) or {
                            "ok": True, "running": True, "mode": "sim",
                            "bridge_url": "http://127.0.0.1:6080", "children": {}})
    api.SESSIONS["sid-body-test"] = {
        "agentId": "buddy", "userId": "ent-reachy-owner", "messages": []}
    try:
        client, cookies, headers = _authed()
        r = client.post("/api/messaging/sessions/sid-body-test/messages",
                        json={"content": "start reachy in the sim"},
                        cookies=cookies, headers=headers)
        assert r.status_code == 200
        resp = r.json()["agentResponse"]
        assert resp["actualAgent"] == "Buddy"
        assert "simulator" in resp["text"].lower()
        assert calls == ["start-sim"]
    finally:
        api.SESSIONS.pop("sid-body-test", None)
