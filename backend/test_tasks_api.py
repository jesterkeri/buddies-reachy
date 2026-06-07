"""HTTP-level tests for the Pillar 4 task store wiring.

Covers the Codex r1 CRITICAL (bare-array POST) and MAJORs (single-flight
on resume, drop-count surfaced in response).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-tasks-api-"))

sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient
from _p23_test_helpers import install_storage

import api
import auth
import tasks as task_store


def _user_cookies():
    token = auth.mint_user_token(
        "0x1111111111111111111111111111111111111111",
        "ent-tasks-owner",
        api._auth_cfg(),
    )
    return {auth.AUTH_COOKIE_NAME: token}


# Cookie + unsafe method needs same-Origin + X-Buddies-CSRF: 1 per the
# #62 middleware contract.
_UNSAFE_HEADERS = {
    "Origin": "http://localhost:5173",
    "X-Buddies-CSRF": "1",
}


def _task_payload(tid: str, status: str = "todo", assignee: str = "Hawk") -> dict:
    now = 1_700_000_000_000
    return {
        "id": tid,
        "title": "Refactor watch_loop",
        "status": status,
        "priority": "P1",
        "assignee": assignee,
        "createdBy": "user",
        "createdAt": now,
        "updatedAt": now,
        "workOutput": [],
        "discussion": [],
        "statusHistory": [],
    }


def test_post_tasks_accepts_bare_array(monkeypatch):
    """Codex r1 CRITICAL — frontend posts JSON.stringify(tasks); /tasks
    must accept the bare array."""
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    payload = [_task_payload("task-bare-1"), _task_payload("task-bare-2")]
    res = client.post("/tasks", json=payload, cookies=_user_cookies(), headers=_UNSAFE_HEADERS)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["stored"] == 2
    assert body["dropped"] == 0


def test_post_tasks_accepts_wrapped_object(monkeypatch):
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    res = client.post(
        "/tasks",
        json={"tasks": [_task_payload("task-wrapped")]},
        cookies=_user_cookies(),
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 200, res.text
    assert res.json()["stored"] == 1


def test_post_tasks_rejects_non_array(monkeypatch):
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    res = client.post(
        "/tasks",
        json={"not": "a list"},
        cookies=_user_cookies(),
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 400


def test_post_tasks_surfaces_drops_in_response(monkeypatch):
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    good = _task_payload("task-good")
    bad = {"id": "no-title", "status": "todo", "priority": "P1",
           "createdBy": "user", "createdAt": 1, "updatedAt": 1}
    res = client.post(
        "/tasks",
        json=[good, bad],
        cookies=_user_cookies(),
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["stored"] == 1 and body["dropped"] == 1


def test_resume_single_flight_returns_409_for_duplicate(monkeypatch):
    """Codex r1 MAJOR — double-click must NOT spawn two paid LLM calls.

    TestClient runs each request in its own portal and drains the loop
    between calls, so we can't actually race two real resumes through it.
    Instead we seed `_ACTIVE_TASK_RESUMES` with the (entity_id, task_id)
    key the endpoint would set and verify the endpoint rejects the
    duplicate with 409.
    """
    install_storage(monkeypatch)
    api._ACTIVE_TASK_RESUMES.clear()

    cookies = _user_cookies()
    client = TestClient(api.config_app)
    client.post(
        "/tasks",
        json=[_task_payload("task-dup", "in_progress")],
        cookies=cookies,
        headers=_UNSAFE_HEADERS,
    )

    # Owner entity id is taken from the cookie subject; mint matches
    # `_user_cookies()` above.
    entity_id = "ent-tasks-owner"

    class _Sentinel:
        def add_done_callback(self, _cb):
            pass

    api._ACTIVE_TASK_RESUMES[(entity_id, "task-dup")] = _Sentinel()
    try:
        res = client.post(
            "/tasks/resume",
            json={"taskId": "task-dup"},
            cookies=cookies,
            headers=_UNSAFE_HEADERS,
        )
        assert res.status_code == 409, res.text
    finally:
        api._ACTIVE_TASK_RESUMES.pop((entity_id, "task-dup"), None)


def test_resume_unknown_task_returns_404(monkeypatch):
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    res = client.post(
        "/tasks/resume",
        json={"taskId": "nope"},
        cookies=_user_cookies(),
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 404


def test_resume_terminal_status_returns_409(monkeypatch):
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    cookies = _user_cookies()
    client.post(
        "/tasks",
        json=[_task_payload("task-done", status="done")],
        cookies=cookies,
        headers=_UNSAFE_HEADERS,
    )
    res = client.post(
        "/tasks/resume",
        json={"taskId": "task-done"},
        cookies=cookies,
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 409


def test_get_tasks_returns_stored_list_for_entity(monkeypatch):
    install_storage(monkeypatch)
    client = TestClient(api.config_app)
    cookies = _user_cookies()
    client.post(
        "/tasks",
        json=[_task_payload("task-read")],
        cookies=cookies,
        headers=_UNSAFE_HEADERS,
    )
    res = client.get("/tasks", cookies=cookies)
    assert res.status_code == 200
    data = res.json().get("data")
    assert isinstance(data, list) and any(t["id"] == "task-read" for t in data)
