"""Dev observability for the persistence layer (P1.x).

Everything on disk is encrypted, so this decrypts and dumps the real state for a
smoke test. Read-only — it never writes. Run from the repo root:

    .venv/Scripts/python.exe -X utf8 backend/inspect_memory.py            # all users
    .venv/Scripts/python.exe -X utf8 backend/inspect_memory.py <user_id>  # one user

Honours BUDDIES_HOME / BUDDIES_SIDECAR_URL (defaults match the running backend).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pending_log
import memory


def _home() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies"))


def _users() -> list[str]:
    idx = _home() / "index"
    if not idx.exists():
        return []
    return sorted(p.stem for p in idx.iterdir() if p.suffix == ".ndjson")


def _dump_user(user_id: str) -> None:
    print(f"\n=== USER {user_id} ===")

    # Tombstones (forgotten sessions) — local set.
    forbidden = memory._load_tombstone_session_ids(user_id)
    print(f"tombstoned (forgotten) sessions: {sorted(forbidden) or '(none)'}")

    # Live 7-day window, decrypted.
    entries, failed = memory.read_window(user_id, days=7)
    print(f"7-day window: {len(entries)} live session(s); decrypt-failed: {failed or '(none)'}")
    for e in entries:
        fm = e.front_matter or {}
        print(f"  - {e.session_id}")
        print(f"      ended_at : {e.ended_at}")
        print(f"      agents   : {fm.get('agents')}")
        print(f"      topics   : {fm.get('topics')}")
        print(f"      brief    : {fm.get('carry_forward_brief')}")
        # first non-empty Summary line from the body
        body = e.md.split('## Summary', 1)[-1].split('##', 1)[0].strip()
        print(f"      summary  : {body[:160]}")


def main() -> None:
    print(f"BUDDIES_HOME = {_home()}")
    print(f"SIDECAR_URL  = {os.environ.get('BUDDIES_SIDECAR_URL', 'http://localhost:3007')}")

    # Active (unfinalized) sessions — pending write-ahead logs on disk.
    # #58 commit B — active_sessions returns (entity_id, sid) tuples
    # and read() requires the entity_id to decrypt. Unlocked entities
    # only; locked ones print as "locked".
    active = pending_log.active_sessions()
    print(f"\nactive pending logs (unfinalized sessions): {active or '(none)'}")
    for entity_id, sid in active:
        try:
            events = pending_log.read(sid, entity_id)
        except Exception:
            print(f"  - {entity_id}/{sid}: locked")
            continue
        kinds: dict[str, int] = {}
        for ev in events:
            kinds[ev.get("kind", "?")] = kinds.get(ev.get("kind", "?"), 0) + 1
        print(f"  - {entity_id}/{sid}: {len(events)} events {kinds}")

    targets = sys.argv[1:] or _users()
    if not targets:
        print("\n(no users with an index yet — run a session START+END first)")
        return
    for uid in targets:
        _dump_user(uid)


if __name__ == "__main__":
    main()
