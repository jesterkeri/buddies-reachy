"""Unit tests for the local Reachy body supervisor (the spawn boundary).

subprocess.Popen is faked, so these never start a real process. They lock in the
security-critical guarantees: fixed argv per fixed action, a scrubbed child env,
single-instance behaviour, and clean stop/reap.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-reachy-sup-"))

import reachy_supervisor as rs
import pytest


class _FakeProc:
    """Stand-in for Popen: alive (poll()->None) until terminated/killed."""

    def __init__(self, argv, **kwargs):
        self.argv = list(argv)
        self.kwargs = kwargs
        self.pid = 4000 + len(_SPAWNED)
        self._rc = None

    def poll(self):
        return self._rc

    def terminate(self):
        self._rc = -15

    def kill(self):
        self._rc = -9

    def wait(self, timeout=None):
        if self._rc is None:
            self._rc = 0
        return self._rc


_SPAWNED: list[_FakeProc] = []


@pytest.fixture(autouse=True)
def _fake_subprocess(monkeypatch):
    # never spawn a real daemon; record every Popen call
    _SPAWNED.clear()

    def _fake_popen(argv, **kwargs):
        proc = _FakeProc(argv, **kwargs)
        _SPAWNED.append(proc)
        return proc

    monkeypatch.setattr(rs.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(rs, "find_daemon_cli", lambda: "/fake/venv/bin/reachy-mini-daemon")
    # clean module state before AND after each test
    rs.stop()
    yield
    rs.stop()


def _daemon_calls():
    return [p for p in _SPAWNED if "reachy-mini-daemon" in p.argv[0]]


def _bridge_calls():
    return [p for p in _SPAWNED if any("sim_bridge.py" in a for a in p.argv)]


def test_start_sim_spawns_daemon_and_bridge_with_fixed_argv():
    st = rs.start("start-sim")
    assert st["ok"] and st["running"] and st["mode"] == "sim"
    daemons = _daemon_calls()
    bridges = _bridge_calls()
    assert len(daemons) == 1 and len(bridges) == 1
    # daemon argv is fixed: cli + --sim + --no-media (no request input)
    assert daemons[0].argv == ["/fake/venv/bin/reachy-mini-daemon", "--sim", "--no-media"]
    # bridge runs THIS interpreter against the repo bridge script
    assert bridges[0].argv[0] == sys.executable
    assert bridges[0].argv[1].endswith("sim_bridge.py")
    # never via a shell
    assert daemons[0].kwargs.get("shell") is False
    assert bridges[0].kwargs.get("shell") is False
    assert st["bridge_url"] == "http://127.0.0.1:6080"


def test_start_hardware_spawns_daemon_only_without_sim_flag():
    st = rs.start("start-hardware")
    assert st["ok"] and st["running"] and st["mode"] == "hardware"
    daemons = _daemon_calls()
    assert len(daemons) == 1
    assert "--sim" not in daemons[0].argv
    assert daemons[0].argv == ["/fake/venv/bin/reachy-mini-daemon", "--no-media"]
    # no sim bridge for hardware
    assert len(_bridge_calls()) == 0


def test_single_instance_second_start_does_not_respawn():
    rs.start("start-sim")
    first = len(_SPAWNED)
    rs.start("start-sim")  # already alive -> no-op
    assert len(_SPAWNED) == first


def test_stop_reaps_and_reports_not_running():
    rs.start("start-sim")
    procs = list(_SPAWNED)
    st = rs.stop()
    assert st["running"] is False and st["mode"] == ""
    # both children were terminated
    assert all(p.poll() is not None for p in procs)


def test_mode_switch_restarts_daemon():
    rs.start("start-sim")
    sim_daemon = _daemon_calls()[-1]
    st = rs.start("start-hardware")
    daemons = _daemon_calls()
    # the sim daemon was reaped and a fresh hardware daemon spawned (not a no-op)
    assert len(daemons) == 2
    assert sim_daemon.poll() is not None              # old sim daemon terminated
    assert "--sim" not in daemons[-1].argv            # new one is hardware mode
    assert st["mode"] == "hardware"
    assert st["children"]["bridge"]["running"] is False  # sim bridge reaped


def test_unknown_action_is_rejected_without_spawning():
    st = rs.start("rm-rf")  # not on the allowlist
    assert st["ok"] is False
    assert len(_SPAWNED) == 0


def test_missing_daemon_cli_fails_clean(monkeypatch):
    monkeypatch.setattr(rs, "find_daemon_cli", lambda: "")
    st = rs.start("start-sim")
    assert st["ok"] is False and "not found" in st["error"]
    assert len(_SPAWNED) == 0


def test_scrubbed_env_drops_secrets_keeps_runtime(monkeypatch):
    monkeypatch.setenv("OG_KEY", "super-secret")
    monkeypatch.setenv("ZG_COMPUTE_PRIVATE_KEY", "0xabc")
    monkeypatch.setenv("BUDDIES_AUTH_SECRET", "jwt-signing")
    monkeypatch.setenv("SOME_API_TOKEN", "t")
    monkeypatch.setenv("MUJOCO_GL", "osmesa")
    env = rs._scrubbed_env()
    # every secret-shaped var is gone
    assert "OG_KEY" not in env
    assert "ZG_COMPUTE_PRIVATE_KEY" not in env
    assert "BUDDIES_AUTH_SECRET" not in env
    assert "SOME_API_TOKEN" not in env
    # the daemon's runtime needs survive
    assert env.get("MUJOCO_GL") == "osmesa"
    assert "PATH" in env  # present on every supported platform


def test_child_env_passed_to_popen_is_scrubbed(monkeypatch):
    monkeypatch.setenv("OG_BASE_URL_HAWK", "x")
    monkeypatch.setenv("WALLET_SEED", "do-not-leak")
    rs.start("start-sim")
    for p in _SPAWNED:
        child_env = p.kwargs.get("env") or {}
        assert "WALLET_SEED" not in child_env
        assert "OG_BASE_URL_HAWK" not in child_env
