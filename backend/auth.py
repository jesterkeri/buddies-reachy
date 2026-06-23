"""Local-only SIWE authentication and scoped Reachy device credentials.

The registry is intentionally single-owner for v1. SQLite is the authorization
source of truth; the decentralized wallet proves identity, while authorization
remains local to this Buddies instance.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import jwt
import siwe
from siwe import ExpiredMessage, InvalidSignature, VerificationError


log = logging.getLogger(__name__)
AUTH_COOKIE_NAME = "buddies-auth-dev"
AUTH_ISSUER = "buddies-reachy"
USER_AUDIENCE = "buddies-user"
DEVICE_AUDIENCE = "buddies-device"
DEVICE_SCOPES = {
    "session:create",
    "session:send",
    "feed:read",
    "tts:invoke",
    "channel:publish",
}
_WALLET_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_MIXED_CASE_RE = re.compile(r"[a-f].*[A-F]|[A-F].*[a-f]")
_VALID_ENTITY_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_local = threading.local()
_init_lock = threading.Lock()
_nonce_lock = threading.Lock()
_nonces: dict[str, tuple[int, str]] = {}
_NONCE_TTL_MS = 10 * 60 * 1000
_MAX_NONCES = 4096


class AuthError(Exception):
    code = "AUTH_ERROR"


class BindError(AuthError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class TokenInvalid(AuthError):
    pass


class SiweError(AuthError):
    pass


def _home() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies"))


def db_path() -> Path:
    return _home() / "auth" / "auth.db"


def enroll_token_path() -> Path:
    return _home() / "auth" / "enroll.token"


def _secure_path(path: Path, *, directory: bool = False) -> None:
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except OSError:
        log.warning("[auth] could not tighten permissions on %s", path)


def _validate_wallet(addr: str) -> str:
    if not isinstance(addr, str) or not _WALLET_RE.fullmatch(addr.strip()):
        raise ValueError("invalid EVM wallet address")
    raw = addr.strip()
    if _MIXED_CASE_RE.search(raw[2:]):
        try:
            from eth_utils import is_checksum_address
        except ImportError as exc:
            raise ValueError("mixed-case wallet requires eth-utils checksum validation") from exc
        if not is_checksum_address(raw):
            raise ValueError("invalid EIP-55 wallet checksum")
    return raw.lower()


def _validate_entity(entity_id: str) -> str:
    if not _VALID_ENTITY_RE.fullmatch(entity_id or ""):
        raise ValueError("invalid entity_id")
    return entity_id


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _secure_path(path.parent, directory=True)
    conn = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    if str(mode).lower() != "delete":
        conn.close()
        raise SystemExit(f"[auth] SQLite rollback journal required, got {mode!r}")
    return conn


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS auth_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
          wallet TEXT PRIMARY KEY,
          entity_id TEXT NOT NULL UNIQUE,
          created_at_ms INTEGER NOT NULL,
          last_login_at_ms INTEGER NOT NULL,
          migration_kind TEXT NOT NULL,
          is_owner INTEGER NOT NULL DEFAULT 0 CHECK (is_owner IN (0,1))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS users_one_owner_idx
          ON users(is_owner) WHERE is_owner = 1;
        CREATE TABLE IF NOT EXISTS revoked_jtis (
          jti TEXT PRIMARY KEY,
          expires_at_ms INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS device_tokens (
          jti TEXT PRIMARY KEY,
          label TEXT NOT NULL,
          scopes_json TEXT NOT NULL,
          created_at_ms INTEGER NOT NULL,
          expires_at_ms INTEGER NOT NULL,
          revoked_at_ms INTEGER
        );
        CREATE TABLE IF NOT EXISTS audit_log (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event TEXT NOT NULL,
          detail_json TEXT NOT NULL,
          created_at_ms INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS wallet_key_verifiers (
          wallet TEXT PRIMARY KEY,
          verifier BLOB NOT NULL,
          created_at_ms INTEGER NOT NULL
        );
        """
    )


def init_db() -> sqlite3.Connection:
    with _init_lock:
        conn = _connect()
        _schema(conn)
        return conn


def get_conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = init_db()
        _local.conn = conn
    return conn


def _discard_local_conn(conn: sqlite3.Connection | None = None) -> None:
    current = getattr(_local, "conn", None)
    target = conn or current
    if target is not None:
        try:
            target.close()
        except Exception:
            pass
    if current is target and hasattr(_local, "conn"):
        del _local.conn


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception as rollback_error:
            log.warning("[auth] rollback failed; discarding connection: %s", rollback_error)
            _discard_local_conn(conn)
        raise


def lookup_wallet_by_entity(conn: sqlite3.Connection, entity_id: str) -> str | None:
    """#58 — resolve wallet from entity_id. Used by the MemoryLocked
    412 handler so it can return the canonical unlock_message even
    when the raising code path (storage modules) only knows entity_id.
    Returns lowercase 0x address or None if the entity isn't bound."""
    row = conn.execute(
        "SELECT wallet FROM users WHERE entity_id=?", (entity_id,)
    ).fetchone()
    return str(row[0]).lower() if row else None


def read_wallet_verifier(conn: sqlite3.Connection, wallet: str) -> bytes | None:
    """#58 — return the stored 32-byte verifier for `wallet`, or None on
    first unlock. Raises CryptoStorageError on SQLite failure so the API
    layer can map to 503 instead of leaking a raw OperationalError."""
    from encryption_errors import CryptoStorageError
    try:
        row = conn.execute(
            "SELECT verifier FROM wallet_key_verifiers WHERE wallet=?",
            (wallet.lower(),),
        ).fetchone()
    except sqlite3.Error as exc:
        raise CryptoStorageError(
            f"wallet_key_verifiers read failed: {exc}") from exc
    return bytes(row[0]) if row else None


def write_wallet_verifier(conn: sqlite3.Connection, wallet: str,
                           verifier: bytes, created_at_ms: int) -> None:
    """#58 — insert-only. Existing rows are NEVER updated; a mismatch on
    subsequent unlock is the caller's job to surface as 409, not a write
    path. This keeps the verifier immutable per wallet and makes
    forensics easier. SQLite failures raise CryptoStorageError so the
    API maps to 503."""
    from encryption_errors import CryptoStorageError
    try:
        with write_transaction(conn):
            conn.execute(
                "INSERT INTO wallet_key_verifiers(wallet,verifier,created_at_ms) "
                "VALUES (?,?,?) ON CONFLICT(wallet) DO NOTHING",
                (wallet.lower(), verifier, created_at_ms),
            )
    except sqlite3.Error as exc:
        raise CryptoStorageError(
            f"wallet_key_verifiers write failed: {exc}") from exc


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM auth_meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row else None


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO auth_meta(key,value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def registry_state(conn: sqlite3.Connection) -> str:
    owners = conn.execute("SELECT wallet FROM users WHERE is_owner=1").fetchall()
    enrolled = _meta(conn, "owner_wallet")
    pending = _meta(conn, "pending_owner_wallet")
    token_hash = _meta(conn, "enroll_token_hash")
    if len(owners) > 1:
        return "CORRUPT"
    user_owner = str(owners[0][0]).lower() if owners else None
    if enrolled and user_owner == enrolled and not pending and not token_hash:
        return "ENROLLED"
    if pending and not enrolled and not user_owner and not token_hash:
        return "PENDING"
    if token_hash and not pending and not enrolled and not user_owner:
        return "TOKEN_ISSUED"
    if not any((enrolled, pending, token_hash, user_owner)):
        return "EMPTY"
    return "CORRUPT"


def assert_registry_integrity(conn: sqlite3.Connection, owner_env: str | None) -> str:
    state = registry_state(conn)
    if state == "CORRUPT":
        raise SystemExit("[auth] inconsistent owner registry; refuse start")
    expected = _meta(conn, "owner_wallet") or _meta(conn, "pending_owner_wallet")
    if owner_env:
        env_wallet = _validate_wallet(owner_env)
        if expected and expected != env_wallet:
            raise SystemExit("[auth] BUDDIES_OWNER_WALLET conflicts with registry")
    return state


def _token_file_hash(path: Path) -> str | None:
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return hashlib.sha256(token.encode()).hexdigest() if token else None


def _delete_token_artifacts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM auth_meta WHERE key='enroll_token_hash'")
    enroll_token_path().unlink(missing_ok=True)


def ensure_enrollment(conn: sqlite3.Connection, owner_env: str | None) -> str:
    """Leave the registry in EMPTY, TOKEN_ISSUED, PENDING, or ENROLLED state."""
    with write_transaction(conn):
        state = assert_registry_integrity(conn, owner_env)
        if state == "ENROLLED":
            return state
        if state == "PENDING":
            _delete_token_artifacts(conn)
            return state
        if owner_env:
            wallet = _validate_wallet(owner_env)
            _delete_token_artifacts(conn)
            _set_meta(conn, "pending_owner_wallet", wallet)
            _set_meta(conn, "enrollment_mode", "env")
            return "PENDING"

        path = enroll_token_path()
        expected_hash = _meta(conn, "enroll_token_hash")
        actual_hash = _token_file_hash(path)
        if expected_hash and actual_hash and hmac.compare_digest(expected_hash, actual_hash):
            return "TOKEN_ISSUED"

        # BEGIN IMMEDIATE is held through the unique temp write, replace, and hash insert.
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        path.parent.mkdir(parents=True, exist_ok=True)
        _secure_path(path.parent, directory=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            with open(tmp, "x", encoding="utf-8") as handle:
                handle.write(token)
                handle.flush()
                os.fsync(handle.fileno())
            _secure_path(tmp)
            os.replace(tmp, path)
            _secure_path(path)
            _set_meta(conn, "enroll_token_hash", token_hash)
            _set_meta(conn, "enrollment_mode", "token")
        finally:
            tmp.unlink(missing_ok=True)
        return "TOKEN_ISSUED"


def complete_cli_enrollment(conn: sqlite3.Connection, wallet: str, token: str) -> None:
    wallet = _validate_wallet(wallet)
    supplied = hashlib.sha256(token.strip().encode()).hexdigest()
    with write_transaction(conn):
        if registry_state(conn) not in {"TOKEN_ISSUED", "EMPTY"}:
            raise BindError("ALREADY_ENROLLED", "owner already enrolled or pending")
        expected = _meta(conn, "enroll_token_hash")
        if not expected or not hmac.compare_digest(expected, supplied):
            raise BindError("BAD_ENROLL_TOKEN", "enrollment token mismatch")
        _set_meta(conn, "pending_owner_wallet", wallet)
        conn.execute("DELETE FROM auth_meta WHERE key='enroll_token_hash'")
        _set_meta(conn, "enrollment_mode", "token")
    enroll_token_path().unlink(missing_ok=True)


def bind(
    conn: sqlite3.Connection,
    *,
    wallet: str,
    claimed_entity_id: str | None,
    migration_kind: str,
    owner_env: str | None,
    fresh_identity: bool,
) -> dict:
    wallet = _validate_wallet(wallet)
    if claimed_entity_id:
        _validate_entity(claimed_entity_id)
    now_ms = int(time.time() * 1000)
    with write_transaction(conn):
        enrolled = _meta(conn, "owner_wallet")
        pending = _meta(conn, "pending_owner_wallet")
        env_wallet = _validate_wallet(owner_env) if owner_env else None
        expected = enrolled or pending or env_wallet
        if expected is None:
            raise BindError("OWNER_NOT_ENROLLED", "run the local enrollment CLI first")
        if wallet != expected:
            raise BindError("OWNER_LOCKED", "this Buddies instance belongs to another wallet")
        existing = conn.execute(
            "SELECT wallet,entity_id,is_owner FROM users WHERE wallet=?", (wallet,)
        ).fetchone()
        if existing:
            if not enrolled or not bool(existing["is_owner"]):
                raise BindError("REGISTRY_INCONSISTENT", "owner row is inconsistent")
            conn.execute("UPDATE users SET last_login_at_ms=? WHERE wallet=?", (now_ms, wallet))
            return {
                "wallet": wallet,
                "entity_id": existing["entity_id"],
                "is_owner": True,
                "migration_kind": "existing",
            }
        entity_id = f"ent-{secrets.token_hex(8)}" if fresh_identity else (
            claimed_entity_id or f"ent-{secrets.token_hex(8)}"
        )
        conn.execute(
            "INSERT INTO users(wallet,entity_id,created_at_ms,last_login_at_ms,migration_kind,is_owner) "
            "VALUES (?,?,?,?,?,1)",
            (wallet, entity_id, now_ms, now_ms, migration_kind),
        )
        if not enrolled:
            _set_meta(conn, "owner_wallet", wallet)
            conn.execute("DELETE FROM auth_meta WHERE key='pending_owner_wallet'")
        conn.execute(
            "INSERT INTO audit_log(event,detail_json,created_at_ms) VALUES (?,?,?)",
            ("OWNER_BOUND", json.dumps({"wallet": wallet, "migration_kind": migration_kind}), now_ms),
        )
        return {
            "wallet": wallet,
            "entity_id": entity_id,
            "is_owner": True,
            "migration_kind": migration_kind,
        }


def issue_nonce() -> str:
    now = int(time.time() * 1000)
    nonce = "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789") for _ in range(24))
    with _nonce_lock:
        expired = [key for key, (created, _) in _nonces.items() if now - created > _NONCE_TTL_MS]
        for key in expired:
            _nonces.pop(key, None)
        while len(_nonces) >= _MAX_NONCES:
            _nonces.pop(next(iter(_nonces)))
        _nonces[nonce] = (now, "")
    return nonce


def consume_nonce(nonce: str) -> None:
    now = int(time.time() * 1000)
    with _nonce_lock:
        row = _nonces.pop(nonce, None)
    if row is None or now - row[0] > _NONCE_TTL_MS:
        raise SiweError("nonce missing, expired, or already used")


def verify_siwe(message_text: str, signature: str, cfg: dict) -> tuple[str, str, int]:
    try:
        message = siwe.SiweMessage.from_message(message=message_text)
    except Exception as exc:
        raise SiweError(f"malformed SIWE message: {exc}") from exc
    parsed = cfg["public_origin_parsed"]
    if message.domain != parsed.netloc:
        raise SiweError("domain mismatch")
    expected_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path or ''}".rstrip("/")
    if str(message.uri).rstrip("/") != expected_uri:
        raise SiweError("uri mismatch")
    if str(message.chain_id) not in cfg["chain_allowlist"]:
        raise SiweError("chain not allowed")
    try:
        message.verify(signature=signature, domain=parsed.netloc, nonce=message.nonce)
    except ExpiredMessage as exc:
        raise SiweError("message expired") from exc
    except (VerificationError, InvalidSignature) as exc:
        raise SiweError("signature verification failed") from exc
    consume_nonce(message.nonce)
    return _validate_wallet(message.address), message.nonce, int(message.chain_id)


def load_config() -> dict:
    bind_host = os.environ.get("BUDDIES_BIND_HOST", "127.0.0.1")
    if bind_host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("[auth] BUDDIES_BIND_HOST must be loopback for v1")
    public_origin = os.environ.get("BUDDIES_PUBLIC_ORIGIN", "http://localhost:5173").rstrip("/")
    parsed = urlparse(public_origin)
    # #93 — accept https too: a hosted public demo's origin (the Vercel URL) is
    # HTTPS. Local dev stays http. The loopback constraint above is about where
    # the SERVER binds, which is unrelated to this external public origin.
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SystemExit("[auth] BUDDIES_PUBLIC_ORIGIN must be an http(s) origin")
    secret = os.environ.get("BUDDIES_AUTH_SECRET", "")
    if len(secret.encode()) < 32:
        raise SystemExit("[auth] BUDDIES_AUTH_SECRET must be at least 32 bytes")
    chain_allowlist = {
        item.strip() for item in os.environ.get("BUDDIES_AUTH_CHAIN_ALLOWLIST", "16661").split(",") if item.strip()
    }
    if not chain_allowlist or any(not item.isdigit() for item in chain_allowlist):
        raise SystemExit("[auth] invalid BUDDIES_AUTH_CHAIN_ALLOWLIST")
    owner_env = os.environ.get("BUDDIES_OWNER_WALLET")
    if owner_env:
        owner_env = _validate_wallet(owner_env)
    return {
        "bind_host": bind_host,
        "public_origin": public_origin,
        "public_origin_parsed": parsed,
        "secret": secret,
        "chain_allowlist": chain_allowlist,
        "owner_env": owner_env,
    }


def _mint(claims: dict, cfg: dict, ttl_seconds: int) -> str:
    now = int(time.time())
    payload = {
        **claims,
        "iss": AUTH_ISSUER,
        "iat": now,
        "exp": now + ttl_seconds,
        "jti": claims.get("jti") or secrets.token_urlsafe(18),
    }
    return jwt.encode(payload, cfg["secret"], algorithm="HS256")


def mint_user_token(wallet: str, entity_id: str, cfg: dict) -> str:
    return _mint(
        {"sub": _validate_wallet(wallet), "ent": _validate_entity(entity_id), "typ": "user", "aud": USER_AUDIENCE},
        cfg,
        12 * 60 * 60,
    )


def mint_device_token(conn: sqlite3.Connection, wallet: str, entity_id: str, scopes: list[str], label: str, cfg: dict) -> dict:
    normalized = sorted(set(scopes))
    if not normalized or any(scope not in DEVICE_SCOPES for scope in normalized):
        raise ValueError("invalid device scopes")
    jti = secrets.token_urlsafe(18)
    now_ms = int(time.time() * 1000)
    expires_at_ms = now_ms + 30 * 24 * 60 * 60 * 1000
    token = _mint(
        {
            "sub": _validate_wallet(wallet),
            "ent": _validate_entity(entity_id),
            "typ": "device",
            "aud": DEVICE_AUDIENCE,
            "scopes": normalized,
            "jti": jti,
        },
        cfg,
        30 * 24 * 60 * 60,
    )
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO device_tokens(jti,label,scopes_json,created_at_ms,expires_at_ms) VALUES (?,?,?,?,?)",
            (jti, label[:80], json.dumps(normalized), now_ms, expires_at_ms),
        )
    return {"token": token, "jti": jti, "scopes": normalized, "expires_at_ms": expires_at_ms}


def verify_session_token(token: str, cfg: dict, conn: sqlite3.Connection, *, expected_typ: str = "user") -> dict:
    audience = USER_AUDIENCE if expected_typ == "user" else DEVICE_AUDIENCE
    try:
        claims = jwt.decode(
            token,
            cfg["secret"],
            algorithms=["HS256"],
            audience=audience,
            issuer=AUTH_ISSUER,
            options={"require": ["iss", "aud", "sub", "ent", "typ", "jti", "iat", "exp"]},
        )
    except Exception as exc:
        raise TokenInvalid("invalid or expired token") from exc
    if claims.get("typ") != expected_typ:
        raise TokenInvalid("wrong token type")
    claims["sub"] = _validate_wallet(claims["sub"])
    claims["ent"] = _validate_entity(claims["ent"])
    if conn.execute("SELECT 1 FROM revoked_jtis WHERE jti=?", (claims["jti"],)).fetchone():
        raise TokenInvalid("token revoked")
    if expected_typ == "device":
        row = conn.execute(
            "SELECT expires_at_ms,revoked_at_ms FROM device_tokens WHERE jti=?", (claims["jti"],)
        ).fetchone()
        if row is None or row["revoked_at_ms"] is not None or int(time.time() * 1000) > row["expires_at_ms"]:
            raise TokenInvalid("device token revoked, expired, or unknown")
    return claims


def revoke_token(conn: sqlite3.Connection, jti: str, expires_at_ms: int) -> None:
    with write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO revoked_jtis(jti,expires_at_ms) VALUES (?,?)", (jti, expires_at_ms)
        )


def revoke_device(conn: sqlite3.Connection, jti: str) -> bool:
    with write_transaction(conn):
        cur = conn.execute(
            "UPDATE device_tokens SET revoked_at_ms=? WHERE jti=? AND revoked_at_ms IS NULL",
            (int(time.time() * 1000), jti),
        )
    return cur.rowcount > 0


def list_devices(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT jti,label,scopes_json,created_at_ms,expires_at_ms,revoked_at_ms FROM device_tokens ORDER BY created_at_ms DESC"
    ).fetchall()
    return [{**dict(row), "scopes": json.loads(row["scopes_json"])} for row in rows]


def owner(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("SELECT wallet,entity_id FROM users WHERE is_owner=1").fetchone()
    return dict(row) if row else None


def owner_entity() -> str | None:
    """The enrolled owner's entity_id, or None. Per-user separation made the
    channel/receipts stores per-entity, so the process-global background loops
    (Radar watch, Bounty sweep, autonomous ambient, the demo director) must
    publish/record into the OWNER's slice in a single-owner deployment. They are
    OFF in the multi-tenant demo (BUDDIES_AUTONOMOUS unset / director denied), so
    None there simply means 'skip the post' — there is no single tenant to target.
    Best-effort: never raises (a loop must not crash on a registry hiccup)."""
    try:
        o = owner(get_conn())
        return o.get("entity_id") if o else None
    except Exception:
        return None


def sweep(conn: sqlite3.Connection) -> None:
    now_ms = int(time.time() * 1000)
    with write_transaction(conn):
        conn.execute("DELETE FROM revoked_jtis WHERE expires_at_ms < ?", (now_ms,))
        conn.execute("DELETE FROM device_tokens WHERE expires_at_ms < ?", (now_ms,))
        conn.execute("DELETE FROM audit_log WHERE created_at_ms < ?", (now_ms - 30 * 24 * 60 * 60 * 1000,))
