"""#58 — /api/encryption/derive endpoint tests.

Covers: signature recovery (recovered == authenticated), CSRF + origin
enforcement, device-token rejection, first-time verifier write,
subsequent verifier match, verifier mismatch returns 409 without
caching, malformed signature returns 400.
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("BUDDIES_AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173")
os.environ.setdefault("BUDDIES_HOME", tempfile.mkdtemp(prefix="buddies-enc-derive-"))

sys.path.insert(0, os.path.dirname(__file__))

import pytest
from fastapi.testclient import TestClient
from eth_account import Account
from eth_account.messages import encode_defunct

import api
import auth
import wallet_key


_UNSAFE_HEADERS = {
    "Origin": "http://localhost:5173",
    "X-Buddies-CSRF": "1",
}


def _entity_for(wallet: str) -> str:
    # Match the entity_id derivation used by auth.bind for fresh users.
    # The simplest stable mapping in tests is wallet itself (lowercased).
    return wallet.lower()


def _user_cookie(wallet: str, entity_id: str | None = None) -> dict:
    eid = entity_id or _entity_for(wallet)
    token = auth.mint_user_token(wallet, eid, api._auth_cfg())
    return {auth.AUTH_COOKIE_NAME: token}


def _sign(account, message: str) -> str:
    encoded = encode_defunct(text=message)
    return account.sign_message(encoded).signature.hex()


@pytest.fixture(autouse=True)
def _reset_state():
    wallet_key.clear_all()
    # Truncate the verifier table between tests so each one starts on
    # first-unlock semantics.
    try:
        conn = auth.get_conn()
        conn.execute("DELETE FROM wallet_key_verifiers")
        conn.commit()
    except Exception:
        pass
    yield
    wallet_key.clear_all()


def test_first_unlock_writes_verifier_and_caches_key():
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    res = client.post(
        "/api/encryption/derive",
        json={"signature": _sign(acct, wallet_key.message_for(acct.address))},
        cookies=cookies,
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["verifier_status"] == "first_time"
    # Key is now cached for the entity.
    assert wallet_key.is_unlocked(_entity_for(acct.address))


def test_second_unlock_matches_existing_verifier():
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    sig = _sign(acct, wallet_key.message_for(acct.address))
    client.post("/api/encryption/derive", json={"signature": sig},
                cookies=cookies, headers=_UNSAFE_HEADERS)
    wallet_key.clear_all()
    res = client.post(
        "/api/encryption/derive",
        json={"signature": sig},
        cookies=cookies,
        headers=_UNSAFE_HEADERS,
    )
    assert res.status_code == 200
    assert res.json()["verifier_status"] == "matched"


def test_verifier_mismatch_returns_409_and_does_not_cache():
    """If the wallet returned a different signature than last time, the
    derived key would not decrypt prior data. Reject with 409 and DO
    NOT cache so subsequent storage calls remain locked."""
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    # First derive — establishes the canonical verifier.
    sig_a = _sign(acct, wallet_key.message_for(acct.address))
    res_a = client.post(
        "/api/encryption/derive", json={"signature": sig_a},
        cookies=cookies, headers=_UNSAFE_HEADERS)
    assert res_a.status_code == 200
    wallet_key.clear_all()
    # Forge a "drift" by signing a DIFFERENT message but sending it as
    # if it were the canonical one. The endpoint will recover the same
    # wallet (sigs over different messages still come from this signer)
    # but the recovered signer check uses the canonical message, so the
    # recovered address WILL differ. To exercise mismatch *with* signer
    # check passing, we have to bypass that.
    # Instead: directly poke the verifier table with a different verifier
    # and try to unlock with the real signature again. Endpoint then
    # computes the candidate from the real sig → mismatch.
    conn = auth.get_conn()
    conn.execute(
        "UPDATE wallet_key_verifiers SET verifier=? WHERE wallet=?",
        (b"\x00" * wallet_key.VERIFIER_BYTES, acct.address.lower()))
    conn.commit()
    res_b = client.post(
        "/api/encryption/derive", json={"signature": sig_a},
        cookies=cookies, headers=_UNSAFE_HEADERS)
    assert res_b.status_code == 409, res_b.text
    assert res_b.json()["code"] == "KEY_VERIFIER_MISMATCH"
    # Key MUST NOT be cached on mismatch.
    assert wallet_key.is_unlocked(_entity_for(acct.address)) is False


def test_recovered_signer_mismatch_returns_403():
    """Attacker submits a signature from a different wallet than the
    one authenticated by the cookie. Endpoint must reject."""
    auth_acct = Account.create()
    other_acct = Account.create()
    cookies = _user_cookie(auth_acct.address)
    client = TestClient(api.core_app)
    # Sign as `other_acct` but submit under `auth_acct`'s session.
    forged = _sign(other_acct, wallet_key.message_for(auth_acct.address))
    res = client.post(
        "/api/encryption/derive", json={"signature": forged},
        cookies=cookies, headers=_UNSAFE_HEADERS)
    assert res.status_code == 403
    assert res.json()["code"] == "SIGNATURE_OWNER_MISMATCH"
    assert wallet_key.is_unlocked(_entity_for(auth_acct.address)) is False


def test_missing_signature_returns_400():
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    res = client.post(
        "/api/encryption/derive", json={},
        cookies=cookies, headers=_UNSAFE_HEADERS)
    assert res.status_code == 400
    assert res.json()["code"] == "MISSING_SIGNATURE"


def test_malformed_signature_returns_400():
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    res = client.post(
        "/api/encryption/derive", json={"signature": "not-hex"},
        cookies=cookies, headers=_UNSAFE_HEADERS)
    assert res.status_code == 400
    assert res.json()["code"] == "MALFORMED_SIGNATURE"


def test_origin_check_rejects_cross_origin():
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    res = client.post(
        "/api/encryption/derive",
        json={"signature": _sign(acct, wallet_key.message_for(acct.address))},
        cookies=cookies,
        headers={"Origin": "http://evil.example.com", "X-Buddies-CSRF": "1"})
    assert res.status_code == 403


def test_unauthenticated_returns_401_or_403():
    """No cookie → request must not reach the key-derive logic."""
    acct = Account.create()
    client = TestClient(api.core_app)
    res = client.post(
        "/api/encryption/derive",
        json={"signature": _sign(acct, wallet_key.message_for(acct.address))},
        headers=_UNSAFE_HEADERS)
    assert res.status_code in (401, 403)


def test_device_token_rejected(monkeypatch):
    """Bundle 4 Codex r1 NIT — wallet derive is owner-only. A device
    token (Reachy scope) submitting a signature must fail because the
    derive handler uses _require_auth (user-only)."""
    acct = Account.create()
    entity_id = _entity_for(acct.address)
    # Mint a device token by hand against the bound owner. The token's
    # `typ` claim is "device"; _require_auth rejects anything that's not
    # "user".
    import jwt
    cfg = api._auth_cfg()
    now_s = int(__import__("time").time())
    device_token = jwt.encode(
        {
            "iss": auth.AUTH_ISSUER,
            "aud": auth.DEVICE_AUDIENCE,
            "typ": "device",
            "sub": acct.address.lower(),
            "entity_id": entity_id,
            "scopes": ["session:send"],
            "iat": now_s,
            "exp": now_s + 3600,
            "jti": "test-device-jti",
        },
        cfg["secret"],
        algorithm="HS256",
    )
    client = TestClient(api.core_app)
    res = client.post(
        "/api/encryption/derive",
        json={"signature": _sign(acct, wallet_key.message_for(acct.address))},
        cookies={auth.AUTH_COOKIE_NAME: device_token},
        headers=_UNSAFE_HEADERS,
    )
    # _require_auth raises 401 on non-user tokens. Either 401 or 403
    # is correct rejection; what matters is the handler did NOT run.
    assert res.status_code in (401, 403)
    assert wallet_key.is_unlocked(entity_id) is False


def test_probe_endpoint_absent_without_env_flag():
    """The probe endpoint is registered ONLY when BUDDIES_PROBE=1 is
    set at import time. In normal tests the env flag is not set, so
    the route must 404."""
    # Probe endpoint was not registered because BUDDIES_PROBE wasn't
    # "1" when api.py imported. Asserting absence ensures probe code
    # NEVER ships in normal builds.
    acct = Account.create()
    cookies = _user_cookie(acct.address)
    client = TestClient(api.core_app)
    res = client.post(
        "/api/_probe/wallet-compat",
        json={"signature": "0xabcd", "browser_session_id": "x"},
        cookies=cookies, headers=_UNSAFE_HEADERS)
    assert res.status_code == 404
