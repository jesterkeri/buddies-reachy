"""Local Reachy body supervisor — spawn/stop the reachy-mini daemon (and the sim
bridge) on THIS machine, on a fixed-intent allowlist. This is the "wake the body
from comms" capability: an agent turns a user's "start the sim" into the fixed
`start-sim` action here, the backend spawns the daemon locally, and the body
becomes drivable.

LOCAL-ONLY BY PHYSICS: a process can only be spawned on the machine the backend
runs on. A cloud backend can't reach into a user's laptop, so this gives the
online demo nothing — it's the local experience (real hardware or the user's own
sim). The api layer gates it owner-only + non-demo + behind BUDDIES_BODY_SPAWN.

SECURITY (this is the spawn boundary for an RCE-shaped capability):
  - No command string crosses the boundary. The caller passes one of a fixed
    ALLOWLIST of intents (start-sim / start-hardware / stop); each maps to a
    HARDCODED argv built here. User chat text never reaches argv.
  - Fixed binaries: the daemon CLI resolved from the venv (shutil.which + the
    interpreter dir), and sys.executable for the bridge. shell=False, always.
  - Scrubbed child env: a copy of os.environ with every secret-shaped var
    removed, so 0G keys / wallet seeds / JWT secrets never reach the child.
  - Single-instance: one daemon (+ one bridge) at a time; a second start is a
    no-op that returns the running status. stop() reaps both.
  - This module is mechanism only — it does NOT authenticate. The caller
    (api.py) must enforce owner-auth + _deny_in_demo + the kill-switch flag
    before calling start()/stop().
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

# The only intents that cross the boundary. Anything else is rejected.
ACTIONS = ("start-sim", "start-hardware", "stop")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BRIDGE_SCRIPT = _REPO_ROOT / "reachy" / "sim_bridge.py"
# Matches sim_bridge.py's --port default; the SIM VIEW iframe loads this URL.
_BRIDGE_PORT = 6080

# Vars whose NAME contains any of these (case-insensitive) are stripped from the
# child's environment. The daemon is trusted pip code that needs a working env
# (PATH, system dirs, MUJOCO_GL), so we scrub by DENYLIST rather than allowlist:
# an allowlist risks breaking the daemon on some platform, while the denylist's
# job is narrow — keep app secrets out of the child. If the daemon ever needs a
# var that trips the denylist, add it to _ENV_KEEP.
_SECRET_NAME_PARTS = (
    "key", "secret", "token", "password", "passwd", "mnemonic", "seed",
    "private", "wallet", "jwt", "signature", "cookie",
)
# App-owned namespaces stripped wholesale: the daemon/bridge are generic tools
# that need NONE of our config (a provider base URL or model string isn't
# secret-NAMED, so the substring denylist alone would let OG_BASE_URL_* through).
# The only runtime var the bridge reads — MUJOCO_GL — is unprefixed and survives.
_SECRET_NAME_PREFIXES = ("og_", "zg_", "buddies_")
# Exact var names to KEEP even if they trip a rule above. Empty today; a future
# false positive (e.g. some platform "KEYBOARD_*") goes here.
_ENV_KEEP: frozenset[str] = frozenset()

_lock = threading.Lock()
# name -> {"proc": Popen, "log": file handle, "argv": [...], "started": float}
_children: dict[str, dict] = {}
_mode = ""  # "sim" | "hardware" | "" (nothing running)


def find_daemon_cli() -> str:
    """Locate reachy-mini-daemon. shutil.which only searches PATH, but the
    console script is installed next to the interpreter (the venv Scripts/bin
    dir) which isn't on PATH when the backend is launched directly. Fall back to
    the interpreter dir. Returns "" if not found (SDK not installed)."""
    found = shutil.which("reachy-mini-daemon")
    if found:
        return found
    cand_dir = Path(sys.executable).resolve().parent
    for name in ("reachy-mini-daemon.exe", "reachy-mini-daemon"):
        cand = cand_dir / name
        if cand.exists():
            return str(cand)
    return ""


def _scrubbed_env() -> dict:
    out: dict[str, str] = {}
    for k, v in os.environ.items():
        if k in _ENV_KEEP:
            out[k] = v
            continue
        kl = k.lower()
        if kl.startswith(_SECRET_NAME_PREFIXES):
            continue
        if any(part in kl for part in _SECRET_NAME_PARTS):
            continue
        out[k] = v
    return out


def _daemon_argv(cli: str, *, sim: bool) -> list[str]:
    # FIXED argv — no request input. --no-media is mandatory on Windows (the
    # daemon crashes on audio init) and harmless elsewhere.
    argv = [cli]
    if sim:
        argv.append("--sim")
    argv.append("--no-media")
    return argv


def _bridge_argv() -> list[str]:
    # FIXED argv. The bridge binds 127.0.0.1:6080 by default; no input flows in.
    return [sys.executable, str(_BRIDGE_SCRIPT)]


def _bridge_url() -> str:
    return f"http://127.0.0.1:{_BRIDGE_PORT}"


def _log_dir() -> Path:
    base = os.environ.get("BUDDIES_HOME") or str(Path.home() / ".buddies")
    d = Path(base) / "reachy-logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _alive(entry: dict | None) -> bool:
    proc = entry.get("proc") if entry else None
    return proc is not None and proc.poll() is None


def _spawn(name: str, argv: list[str]) -> None:
    """Start a managed child (caller holds _lock). No-op if it's already alive
    (single-instance); reaps a dead handle first."""
    existing = _children.get(name)
    if _alive(existing):
        return
    if existing:
        _reap(name)
    fh = open(_log_dir() / f"{name}.log", "ab", buffering=0)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
        env=_scrubbed_env(),
        cwd=str(_REPO_ROOT),
        shell=False,
        creationflags=flags,
    )
    _children[name] = {"proc": proc, "log": fh, "argv": list(argv), "started": time.time()}


def _reap(name: str) -> None:
    """Terminate + clean up a managed child (caller holds _lock). Best-effort:
    terminate, wait, then kill. NOTE: on Windows this kills the direct child;
    grandchildren the daemon may spawn are not in a managed job object (v1)."""
    entry = _children.pop(name, None)
    if not entry:
        return
    proc = entry.get("proc")
    fh = entry.get("log")
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        except Exception:
            pass
    if fh is not None:
        try:
            fh.close()
        except Exception:
            pass


def _status_locked() -> dict:
    children = {}
    for name in ("daemon", "bridge"):
        entry = _children.get(name)
        alive = _alive(entry)
        children[name] = {
            "running": alive,
            "pid": (entry["proc"].pid if alive else None),
        }
    running = children["daemon"]["running"]
    return {
        "ok": True,
        "running": running,
        "mode": _mode if running else "",
        "children": children,
        "bridge_url": (_bridge_url() if children["bridge"]["running"] else ""),
    }


def start(action: str) -> dict:
    """Spawn the local body. start-sim runs the daemon + the sim bridge (so the
    SIM VIEW lights up); start-hardware runs only the daemon (the real robot, no
    sim view). Returns a status dict; {ok:False,...} if the daemon CLI is
    missing or the action is unknown."""
    if action not in ("start-sim", "start-hardware"):
        return {"ok": False, "error": "unknown action"}
    cli = find_daemon_cli()
    if not cli:
        return {
            "ok": False,
            "error": "reachy-mini-daemon not found (install reachy_mini)",
        }
    want = "sim" if action == "start-sim" else "hardware"
    global _mode
    with _lock:
        # Switching modes is a real restart: the daemon argv differs by mode, and
        # _spawn is single-instance, so without this a sim->hardware request would
        # silently keep the running sim daemon and only flip _mode (a lying
        # status). Tear the running daemon/bridge down first when the mode differs.
        if _mode and _mode != want:
            _reap("bridge")
            _reap("daemon")
        try:
            if action == "start-sim":
                _spawn("daemon", _daemon_argv(cli, sim=True))
                _spawn("bridge", _bridge_argv())
            else:
                _spawn("daemon", _daemon_argv(cli, sim=False))
                # no sim view for hardware — drop any stale bridge from a sim run.
                _reap("bridge")
            _mode = want
        except Exception as exc:
            # partial spawn (e.g. daemon up, bridge failed): don't leave a
            # half-started body + a stale mode. Tear both down and reset.
            _reap("bridge")
            _reap("daemon")
            _mode = ""
            return {"ok": False, "error": f"spawn failed ({type(exc).__name__})"}
        return _status_locked()


def stop() -> dict:
    """Reap the bridge + daemon. Idempotent — safe to call when nothing runs."""
    global _mode
    with _lock:
        _reap("bridge")
        _reap("daemon")
        _mode = ""
        return _status_locked()


def status() -> dict:
    with _lock:
        return _status_locked()


def shutdown() -> None:
    """Reap every managed child — call from the app shutdown hook so a spawned
    daemon never outlives the backend."""
    with _lock:
        _reap("bridge")
        _reap("daemon")
