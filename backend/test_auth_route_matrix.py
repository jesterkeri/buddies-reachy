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
    # #93 — /api/demo/session joins the public set so the middleware lets the
    # no-wallet demo entry through, but the handler 404s unless BUDDIES_DEMO=1,
    # so it is inert in a normal single-owner deployment.
    assert api._PUBLIC_CORE_PATHS == {
        "/api/auth/bootstrap",
        "/api/auth/nonce",
        "/api/auth/login",
        "/api/demo/session",
    }


def test_demo_session_inert_unless_demo_mode() -> None:
    import demo_limits
    origin = {"Origin": "http://localhost:5173"}  # public-path POST needs same-origin
    os.environ.pop("BUDDIES_DEMO", None)
    try:
        # Off by default -> handler 404s, no session minted.
        assert TestClient(api.core_app).post(
            "/api/demo/session", headers=origin).status_code == 404
        # On -> mints a session cookie for a UNIQUE per-visitor demo entity.
        os.environ["BUDDIES_DEMO"] = "1"
        visitor_a = TestClient(api.core_app)
        resp = visitor_a.post("/api/demo/session", headers=origin)
        assert resp.status_code == 200
        ent = resp.json().get("entity_id")
        assert demo_limits.is_demo_entity(ent) and ent != demo_limits.DEMO_ENTITY
        assert auth.AUTH_COOKIE_NAME in resp.headers.get("set-cookie", "")
        # A SEPARATE visitor (its OWN cookie jar) gets a DISTINCT entity — the
        # per-user isolation guarantee. Modeled as two TestClients, not one reused
        # client, because two real visitors are two browsers with separate cookies.
        visitor_b = TestClient(api.core_app)
        resp_b = visitor_b.post("/api/demo/session", headers=origin)
        assert resp_b.json().get("entity_id") != ent
        # The SAME visitor RELOADING (carries their demo cookie) REUSES their
        # entity instead of abandoning their tasks/memory/profile (Codex MINOR).
        resp_reload = visitor_a.post("/api/demo/session", headers=origin)
        assert resp_reload.json().get("entity_id") == ent
        # #93 — the mint seeds THIS visitor's encryption key so #58 persistence
        # works without a wallet signature (no unlock modal a no-wallet visitor
        # can't satisfy).
        import wallet_key
        assert wallet_key.is_unlocked(ent)
    finally:
        os.environ.pop("BUDDIES_DEMO", None)


def test_public_origin_accepts_https(monkeypatch) -> None:
    # #93 — the hosted demo's public origin is the HTTPS Vercel URL. load_config
    # must accept https (it previously hard-rejected any non-http origin).
    monkeypatch.setenv("BUDDIES_PUBLIC_ORIGIN", "https://buddies-demo.vercel.app")
    cfg = auth.load_config()
    assert cfg["public_origin"] == "https://buddies-demo.vercel.app"
    assert cfg["public_origin_parsed"].scheme == "https"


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
