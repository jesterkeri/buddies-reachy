"""#58 — wallet_key tests.

Cover: HKDF determinism (same wallet + same signature → same key);
verifier round-trip; verifier mismatch detection; cache LRU + lookup;
clear semantics; signature recovery (uses eth_account against a known
test vector).
"""

from __future__ import annotations

import hmac
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

import pytest

# These tests exercise the REAL wallet_key cache (raises when uncached).
# The conftest autouse patch must NOT run for them.
pytestmark = pytest.mark.no_unlock_patch

import wallet_key
from encryption_errors import MemoryLocked
from eth_account import Account
from eth_account.messages import encode_defunct


def _fresh_account() -> "Account":
    """Generate a throwaway local key for signing in tests. NEVER read
    from any production wallet / .env."""
    return Account.create()


@pytest.fixture(autouse=True)
def _clear_cache():
    wallet_key.clear_all()
    yield
    wallet_key.clear_all()


# --- KDF determinism + recovery ---

def test_kdf_is_deterministic_for_same_signature():
    """Two derive() calls with the same (wallet, signature) MUST produce
    byte-equal keys. This is the spine of the design — if it ever fails
    the wallet_key module has regressed."""
    acct = _fresh_account()
    msg = wallet_key.message_for(acct.address)
    encoded = encode_defunct(text=msg)
    signed = acct.sign_message(encoded)
    sig = signed.signature.hex()

    key1 = wallet_key.derive_key(acct.address, sig)
    key2 = wallet_key.derive_key(acct.address, sig)
    assert key1 == key2
    assert len(key1) == wallet_key.KEY_BYTES


def test_kdf_differs_across_wallets():
    a, b = _fresh_account(), _fresh_account()
    msg_a = wallet_key.message_for(a.address)
    msg_b = wallet_key.message_for(b.address)
    sig_a = a.sign_message(encode_defunct(text=msg_a)).signature.hex()
    sig_b = b.sign_message(encode_defunct(text=msg_b)).signature.hex()
    assert wallet_key.derive_key(a.address, sig_a) != \
        wallet_key.derive_key(b.address, sig_b)


def test_kdf_differs_when_signature_changes():
    """Different signatures over the same message produce different
    keys. This is the failure mode the verifier exists to catch."""
    acct = _fresh_account()
    msg = wallet_key.message_for(acct.address)
    sig = acct.sign_message(encode_defunct(text=msg)).signature.hex()
    # Flip one bit at the end of the signature.
    sig_b = sig[:-1] + ("0" if sig[-1] != "0" else "1")
    assert wallet_key.derive_key(acct.address, sig) != \
        wallet_key.derive_key(acct.address, sig_b)


def test_recover_signer_returns_lowercase_signing_address():
    acct = _fresh_account()
    msg = wallet_key.message_for(acct.address)
    sig = acct.sign_message(encode_defunct(text=msg)).signature.hex()
    recovered = wallet_key.recover_signer(msg, sig)
    assert recovered == acct.address.lower()


def test_recover_signer_against_wrong_message_returns_different_address():
    """If an attacker submits a signature over the WRONG canonical
    message, the recovered address will not match the authenticated
    wallet — that's how the endpoint detects forgery."""
    acct = _fresh_account()
    sig = acct.sign_message(encode_defunct(text="attacker chosen")).signature.hex()
    recovered = wallet_key.recover_signer(wallet_key.message_for(acct.address), sig)
    assert recovered != acct.address.lower()


def test_message_for_lowercases_wallet():
    addr = "0xAbCDef0000000000000000000000000000000000"
    msg = wallet_key.message_for(addr)
    assert "0xabcdef" in msg.lower()
    assert addr not in msg  # raw mixed case not present
    assert msg.endswith(addr.lower())


# --- verifier ---

def test_verifier_round_trip_matches():
    acct = _fresh_account()
    msg = wallet_key.message_for(acct.address)
    sig = acct.sign_message(encode_defunct(text=msg)).signature.hex()
    key = wallet_key.derive_key(acct.address, sig)
    v1 = wallet_key.verifier_for(key)
    v2 = wallet_key.verifier_for(key)
    assert v1 == v2
    assert wallet_key.verifiers_match(v1, v2) is True
    assert len(v1) == wallet_key.VERIFIER_BYTES


def test_verifier_mismatch_detects_different_key():
    """Two different keys produce different verifiers. This is what
    catches a non-deterministic wallet between unlocks."""
    acct = _fresh_account()
    sig_a = acct.sign_message(
        encode_defunct(text="msg-a")).signature.hex()
    sig_b = acct.sign_message(
        encode_defunct(text="msg-b")).signature.hex()
    k_a = wallet_key.derive_key(acct.address, sig_a)
    k_b = wallet_key.derive_key(acct.address, sig_b)
    assert wallet_key.verifiers_match(
        wallet_key.verifier_for(k_a),
        wallet_key.verifier_for(k_b)) is False


def test_verifier_rejects_wrong_length_key():
    with pytest.raises(ValueError):
        wallet_key.verifier_for(b"too-short")


# --- cache ---

def test_cache_round_trip():
    key = os.urandom(wallet_key.KEY_BYTES)
    wallet_key.cache_key("alice", key, now_ms=int(time.time() * 1000))
    assert wallet_key.get("alice") == key
    assert wallet_key.is_unlocked("alice")


def test_get_raises_memory_locked_when_uncached():
    with pytest.raises(MemoryLocked) as exc_info:
        wallet_key.get("nobody")
    assert exc_info.value.entity_id == "nobody"


def test_clear_evicts_entry():
    wallet_key.cache_key(
        "alice", os.urandom(wallet_key.KEY_BYTES), now_ms=1)
    wallet_key.clear("alice")
    assert wallet_key.is_unlocked("alice") is False
    with pytest.raises(MemoryLocked):
        wallet_key.get("alice")


def test_clear_all_evicts_everyone():
    for uid in ("alice", "bob", "carol"):
        wallet_key.cache_key(
            uid, os.urandom(wallet_key.KEY_BYTES), now_ms=1)
    wallet_key.clear_all()
    assert wallet_key.cache_size() == 0


def test_cache_lru_evicts_oldest_over_max(monkeypatch):
    """Force a small MAX so the test runs fast; verify the oldest
    inserted key is evicted when the cap is hit."""
    monkeypatch.setattr(wallet_key, "_MAX_CACHE", 3)
    for i in range(5):
        wallet_key.cache_key(
            f"u{i}", os.urandom(wallet_key.KEY_BYTES), now_ms=i)
    # Only the 3 most-recently inserted should remain.
    assert wallet_key.cache_size() == 3
    assert wallet_key.is_unlocked("u0") is False
    assert wallet_key.is_unlocked("u1") is False
    assert wallet_key.is_unlocked("u4")


def test_cache_get_moves_to_end():
    """LRU semantics: a recent `get` resurrects the entry to most-recent
    so it survives subsequent inserts under cap pressure."""
    # Set cap to 3, insert u0..u2, get u0, insert u3 → u1 should evict.
    import wallet_key as wk
    wk.clear_all()
    orig_max = wk._MAX_CACHE
    try:
        wk._MAX_CACHE = 3
        for i in range(3):
            wk.cache_key(
                f"u{i}", os.urandom(wk.KEY_BYTES), now_ms=i)
        wk.get("u0")
        wk.cache_key("u3", os.urandom(wk.KEY_BYTES), now_ms=3)
        # u1 should be the LRU casualty, not u0.
        assert wk.is_unlocked("u0")
        assert wk.is_unlocked("u3")
        assert wk.is_unlocked("u1") is False
    finally:
        wk._MAX_CACHE = orig_max


def test_cache_key_rejects_wrong_length():
    with pytest.raises(ValueError):
        wallet_key.cache_key("alice", b"too-short", now_ms=1)
