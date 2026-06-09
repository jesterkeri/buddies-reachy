"""Route-level auth and body-cap contract checks."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-auth-routes-"))

import api
import auth
from eth_account import Account
from eth_account.messages import encode_defunct
from fastapi.testclient import TestClient


def test_body_caps_complete() -> None:
    api.assert_body_caps_complete()


def test_only_auth_bootstrap_nonce_login_are_public() -> None:
    assert api._PUBLIC_CORE_PATHS == {
        "/api/auth/bootstrap",
        "/api/auth/nonce",
        "/api/auth/login",
    }


def test_route_auth_matrix() -> None:
    client = TestClient(api.core_app)
    assert client.get("/api/auth/bootstrap").status_code == 200
    assert client.get("/api/agents").status_code == 401
    assert client.get("/api/agents", headers={"Authorization": "Bearer bad"}).status_code == 401
    token = auth.mint_user_token(
        "0x1111111111111111111111111111111111111111",
        "ent-route-owner",
        api._auth_cfg(),
    )
    response = client.get(
        "/api/tech-profile?user_id=ent-other",
        cookies={auth.AUTH_COOKIE_NAME: token},
    )
    assert response.status_code == 403


def test_device_scope_and_session_reuse() -> None:
    client = TestClient(api.core_app)
    device = auth.mint_device_token(
        auth.get_conn(),
        "0x1111111111111111111111111111111111111111",
        "ent-route-owner",
        ["session:create", "session:send", "feed:read"],
        "test Reachy",
        api._auth_cfg(),
    )
    headers = {"Authorization": f"Bearer {device['token']}"}
    first = client.post("/api/messaging/sessions", headers=headers, json={"agentId": "buddy"})
    second = client.post("/api/messaging/sessions", headers=headers, json={"agentId": "buddy"})
    assert first.status_code == 200
    assert first.json()["sessionId"] == second.json()["sessionId"]
    assert client.post("/api/messaging/sessions", headers=headers, json={"agentId": "unknown"}).status_code == 400
    assert client.get("/api/receipts", headers=headers).status_code == 403
    assert auth.revoke_device(auth.get_conn(), device["jti"])
    assert client.get("/api/reachy/feed", headers=headers).status_code == 401


def test_siwe_login_completes_pending_owner() -> None:
    account = Account.create()
    wallet = account.address
    conn = auth.get_conn()
    with auth.write_transaction(conn):
        conn.execute("DELETE FROM users")
        conn.execute("DELETE FROM auth_meta")
        auth._set_meta(conn, "pending_owner_wallet", auth._validate_wallet(wallet))
    nonce = auth.issue_nonce()
    message = (
        "localhost:5173 wants you to sign in with your Ethereum account:\n"
        f"{wallet}\n\n"
        "Sign in to your local Buddies developer companion.\n\n"
        "URI: http://localhost:5173\n"
        "Version: 1\n"
        "Chain ID: 16661\n"
        f"Nonce: {nonce}\n"
        "Issued At: 2026-06-06T12:00:00.000Z"
    )
    signature = Account.sign_message(encode_defunct(text=message), account.key).signature.hex()
    client = TestClient(api.core_app)
    response = client.post(
        "/api/auth/login",
        headers={"Origin": "http://localhost:5173"},
        json={"message": message, "signature": signature, "claimed_entity_id": "legacy-owner"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["entity_id"] == "legacy-owner"
    assert auth.registry_state(conn) == "ENROLLED"


if __name__ == "__main__":
    test_body_caps_complete()
    test_only_auth_bootstrap_nonce_login_are_public()
    test_route_auth_matrix()
    test_device_scope_and_session_reuse()
    test_siwe_login_completes_pending_owner()
    print("PASS: auth route matrix and body caps")
