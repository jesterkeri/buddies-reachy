"""#58 — probe endpoint tests (BUDDIES_PROBE=1 active path).

The probe endpoint is registered at import time when BUDDIES_PROBE=1.
This file MUST set the env var before importing api so the conditional
route registration fires. It runs in its own pytest process via
subprocess so the rest of the suite (where probe must be ABSENT) isn't
polluted by the import.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


_BACKEND = Path(__file__).resolve().parent


def _run_probe_subtest(body: str) -> tuple[int, str]:
    """Run `body` in a child interpreter with BUDDIES_PROBE=1 set so the
    probe endpoint is registered. Returns (returncode, stdout)."""
    env = os.environ.copy()
    env["BUDDIES_PROBE"] = "1"
    env.setdefault("BUDDIES_AUTH_SECRET",
                    "test-secret-0123456789abcdef0123456789")
    env.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
    import tempfile
    env["BUDDIES_HOME"] = tempfile.mkdtemp(prefix="buddies-probe-test-")
    proc = subprocess.run(
        [sys.executable, "-c", body],
        env=env, cwd=str(_BACKEND), capture_output=True, text=True,
        timeout=30,
    )
    return proc.returncode, proc.stdout + proc.stderr


def test_probe_endpoint_registered_when_env_flag_set():
    code = textwrap.dedent(r"""
        import sys, os
        sys.path.insert(0, ".")
        from fastapi.testclient import TestClient
        from eth_account import Account
        from eth_account.messages import encode_defunct
        import api, auth, wallet_key

        acct = Account.create()
        entity_id = acct.address.lower()
        token = auth.mint_user_token(acct.address, entity_id, api._auth_cfg())
        msg = wallet_key.message_for(acct.address)
        sig = acct.sign_message(encode_defunct(text=msg)).signature.hex()

        client = TestClient(api.core_app)
        res = client.post(
            "/api/_probe/wallet-compat",
            json={"signature": sig, "browser_session_id": "browser-1"},
            cookies={auth.AUTH_COOKIE_NAME: token},
            headers={"Origin": "http://localhost:5173",
                     "X-Buddies-CSRF": "1"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["ok"] is True
        # Captured-to path lives under BUDDIES_HOME/probe_artifacts.
        assert "probe_artifacts" in body["captured_to"]
        # Artifact JSONL written on disk.
        with open(body["captured_to"], "r", encoding="utf-8") as fh:
            line = fh.readline()
        import json
        parsed = json.loads(line)
        assert parsed["wallet"] == acct.address.lower()
        assert parsed["signature"] == sig
        assert parsed["browser_session_id"] == "browser-1"
        print("OK")
    """)
    rc, out = _run_probe_subtest(code)
    assert rc == 0, f"probe subprocess failed:\n{out}"
    assert "OK" in out


def test_probe_endpoint_rejects_missing_body():
    code = textwrap.dedent(r"""
        import sys
        sys.path.insert(0, ".")
        from fastapi.testclient import TestClient
        from eth_account import Account
        import api, auth

        acct = Account.create()
        entity_id = acct.address.lower()
        token = auth.mint_user_token(acct.address, entity_id, api._auth_cfg())
        client = TestClient(api.core_app)
        res = client.post(
            "/api/_probe/wallet-compat",
            json={"signature": "0xabcd"},  # no browser_session_id
            cookies={auth.AUTH_COOKIE_NAME: token},
            headers={"Origin": "http://localhost:5173",
                     "X-Buddies-CSRF": "1"},
        )
        assert res.status_code == 400, res.text
        print("OK")
    """)
    rc, out = _run_probe_subtest(code)
    assert rc == 0, f"probe subprocess failed:\n{out}"
    assert "OK" in out
