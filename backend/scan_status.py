"""In-memory operational scan status. Durable alert state lives in alerts.py."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field


@dataclass
class ScanStatusEntry:
    scan_id: str
    user_id: str
    status: str
    started_at_ms: int | None = None
    finished_at_ms: int | None = None
    summary: dict = field(default_factory=dict)
    error: str | None = None


_lock = threading.Lock()
_by_id: dict[str, ScanStatusEntry] = {}
_by_user: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=10))
_source_status: dict[str, dict] = {}


def now_ms() -> int:
    return int(time.time() * 1000)


def create(scan_id: str, user_id: str) -> dict:
    entry = ScanStatusEntry(scan_id=scan_id, user_id=user_id, status="queued")
    with _lock:
        ids = _by_user[user_id]
        if ids.maxlen and len(ids) >= ids.maxlen:
            evicted = ids[0]
            _by_id.pop(evicted, None)
        _by_id[scan_id] = entry
        ids.append(scan_id)
    return asdict(entry)


def update(scan_id: str, *, status: str | None = None, summary: dict | None = None,
           error: str | None = None, started: bool = False,
           finished: bool = False) -> dict | None:
    with _lock:
        entry = _by_id.get(scan_id)
        if entry is None:
            return None
        if status is not None:
            entry.status = status
        if summary is not None:
            entry.summary = dict(summary)
        if error is not None:
            entry.error = str(error)[:500]
        if started and entry.started_at_ms is None:
            entry.started_at_ms = now_ms()
        if finished:
            entry.finished_at_ms = now_ms()
        return asdict(entry)


def get(scan_id: str) -> dict | None:
    with _lock:
        entry = _by_id.get(scan_id)
        return asdict(entry) if entry else None


def latest_for_user(user_id: str) -> dict | None:
    with _lock:
        ids = _by_user.get(user_id)
        if not ids:
            return None
        entry = _by_id.get(ids[-1])
        return asdict(entry) if entry else None


def set_source(name: str, *, available: bool, error: str = "") -> None:
    now = now_ms()
    with _lock:
        prior = _source_status.get(name) or {}
        _source_status[name] = {
            "available": bool(available),
            "last_attempt": now,
            "last_success": now if available else prior.get("last_success"),
            "last_error": str(error)[:240] if error else "",
        }


def sources() -> dict:
    with _lock:
        return {key: dict(value) for key, value in _source_status.items()}


def clear_for_tests() -> None:
    with _lock:
        _by_id.clear()
        _by_user.clear()
        _source_status.clear()
