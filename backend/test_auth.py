"""Pure regression checks for the local-only auth registry."""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import auth


OWNER = "0x1111111111111111111111111111111111111111"


def _reset(home: str):
    os.environ["BUDDIES_HOME"] = home
    if hasattr(auth._local, "conn"):
        auth._discard_local_conn()


def test_enrollment_state_machine() -> None:
    with tempfile.TemporaryDirectory() as home:
        _reset(home)
        conn = auth.init_db()
        assert auth.ensure_enrollment(conn, None) == "TOKEN_ISSUED"
        token = auth.enroll_token_path().read_text(encoding="utf-8")
        auth.complete_cli_enrollment(conn, OWNER, token)
        assert auth.registry_state(conn) == "PENDING"
        assert auth.ensure_enrollment(conn, None) == "PENDING"
        result = auth.bind(
            conn,
            wallet=OWNER,
            claimed_entity_id="legacy-entity",
            migration_kind="legacy-local",
            owner_env=None,
            fresh_identity=False,
        )
        assert result["entity_id"] == "legacy-entity"
        assert auth.registry_state(conn) == "ENROLLED"
        assert auth.assert_registry_integrity(conn, None) == "ENROLLED"
        conn.close()


def test_concurrent_token_issue_matches_file() -> None:
    with tempfile.TemporaryDirectory() as home:
        _reset(home)
        errors: list[Exception] = []

        def worker():
            try:
                conn = auth.init_db()
                auth.ensure_enrollment(conn, None)
                conn.close()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors
        conn = auth.init_db()
        expected = auth._meta(conn, "enroll_token_hash")
        assert expected == auth._token_file_hash(auth.enroll_token_path())
        conn.close()


def test_channel_cursor_advances_over_team_messages() -> None:
    import channel

    ent = "ent-test"
    channel.clear(ent)
    channel.publish(ent, "Hawk", "Team", "internal")
    _, next_since, _, _ = channel.feed_window(ent, 0)
    assert next_since > 0


def test_channel_publish_is_atomic() -> None:
    import channel

    ent = "ent-test"
    channel.clear(ent)
    threads = [
        threading.Thread(target=lambda n=n: [channel.publish(ent, "Hawk", "Team", f"{n}:{i}") for i in range(30)])
        for n in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    rows = channel.recent(ent, 500)
    seqs = [row["seq"] for row in rows]
    assert len(rows) == 200
    assert seqs == sorted(set(seqs))


if __name__ == "__main__":
    test_enrollment_state_machine()
    test_concurrent_token_issue_matches_file()
    test_channel_cursor_advances_over_team_messages()
    test_channel_publish_is_atomic()
    print("PASS: auth state, concurrent enrollment, channel cursor")
