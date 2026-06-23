"""#93 — abuse controls for the PUBLIC hosted demo.

Two in-memory, single-process guards (the demo runs one uvicorn worker), both
gated by `BUDDIES_DEMO_LIMITS=1` so local single-tenant dev is unaffected:

  - `check_ip(ip)` — a per-IP sliding-window rate limit on spend paths, so one
    visitor (or a bot) can't hammer the agents. Over budget -> caller 429s.
  - `check_and_count_daily()` — a process-wide ceiling on REAL 0G calls per UTC
    day, so a public demo can't drain the funded wallet. Over budget -> caller
    refuses the model call with a friendly "demo budget reached" message (NOT a
    0G error — keep it distinct from the #106 ERROR badge semantics).

Both are best-effort and reset on restart. They bound, not eliminate, abuse;
the real spend ceiling is the wallet's funded balance.
"""

import hashlib
import os
import secrets
import threading
import time

_LOCK = threading.Lock()
_HITS: dict[str, list[float]] = {}   # ip -> ascending monotonic hit times
_day_key: int | None = None
_day_count = 0
_MAX_IP_KEYS = 10000   # hard cap on tracked IP buckets (memory bound)

# #93 shared-demo identity — ONE fixed, no-wallet tenant for the public demo.
# Judges hit /api/demo/session and ride this entity; the war-room/ledger being
# shared is BY DESIGN (one demo space), so the multi-tenant audit holes don't
# apply. The demo never signs, so DEMO_WALLET is just a valid-format placeholder
# (all-lowercase to pass _validate_wallet without tripping the EIP-55 check).
DEMO_ENTITY = "ent-demo"
DEMO_WALLET = "0x00000000000000000000000000000000deadbeef"

# Per-user separation: every demo visitor gets a UNIQUE entity (ent-demo-<rand>)
# minted at /api/demo/session, so their state (tasks/memory/profile/feed/states)
# is fully isolated — no shared-board clobbering, no user cap. `DEMO_ENTITY`
# stays the prefix base; `is_demo_entity` recognises ALL demo entities (the bare
# legacy "ent-demo" and the per-visitor "ent-demo-..."). The pool 0G wallet stays
# shared, so spend caps stay GLOBAL — see check_and_count_daily.
DEMO_ENTITY_PREFIX = "ent-demo"


def new_demo_entity() -> str:
    """Mint a fresh, unique per-visitor demo entity id."""
    return f"{DEMO_ENTITY_PREFIX}-{secrets.token_hex(8)}"


def is_demo_entity(entity_id: str) -> bool:
    """True for any demo entity (bare legacy or per-visitor). Used wherever code
    used to compare `entity_id == DEMO_ENTITY`."""
    return bool(entity_id) and (
        entity_id == DEMO_ENTITY or entity_id.startswith(DEMO_ENTITY_PREFIX + "-"))

# #93 — DEFAULT tech profile for the shared demo, so DEV NEWS shows REAL,
# relevant data out of the box (no connect-a-repo step). This is NOT fabricated:
# it is Buddies' OWN stack, transcribed from the actual manifests
# (frontend/package.json + backend/requirements.txt), attributed to the real repo
# so it is honestly the stack of the app the judge is looking at. When a judge
# connects their own repo, /api/tech-profile/update merges their stack on top
# (the per-user separation work will later make that override cleanly).
#
# DEV NEWS uses this default (ranks on dep NAMES). OSV/dependency ALERTS are
# security warnings about YOUR project, so they must NOT fire against Buddies'
# stack — a judge would otherwise see vulnerabilities for a repo that isn't
# theirs. That is enforced REPO-SCOPED in watch_subscriptions.profile_queries:
# in demo mode it drops any dep whose ONLY source repo is DEMO_SEED_REPO. So the
# seed powers dev news while the OSV scan ignores exactly the Buddies repo; a
# judge who connects THEIR repo gets a real scan of their deps (even ones they
# happen to share with Buddies — those carry their repo as a source too).
# Versions are the real declared minimums from the manifests.
DEMO_SEED_REPO = "jesterkeri/buddies-reachy"
BUDDIES_STACK_SNAPSHOT = {
    "repoFullName": DEMO_SEED_REPO,
    "primaryLanguage": "TypeScript",
    "deps": [
        # npm — frontend/package.json
        {"ecosystem": "npm", "name": "react", "version": "19.0.0"},
        {"ecosystem": "npm", "name": "react-dom", "version": "19.0.0"},
        {"ecosystem": "npm", "name": "vite", "version": "6.0.0"},
        {"ecosystem": "npm", "name": "typescript", "version": "5.8.0"},
        {"ecosystem": "npm", "name": "@tanstack/react-query", "version": "5.62.0"},
        {"ecosystem": "npm", "name": "tailwindcss", "version": "4.0.0"},
        {"ecosystem": "npm", "name": "pixi.js", "version": "8.17.1"},
        {"ecosystem": "npm", "name": "viem", "version": "2.21.0"},
        # pypi — backend/requirements.txt
        {"ecosystem": "pypi", "name": "fastapi", "version": "0.115"},
        {"ecosystem": "pypi", "name": "uvicorn", "version": "0.32"},
        {"ecosystem": "pypi", "name": "pydantic", "version": "2.7"},
        {"ecosystem": "pypi", "name": "cryptography", "version": "42.0"},
        {"ecosystem": "pypi", "name": "httpx", "version": "0.27"},
        {"ecosystem": "pypi", "name": "openai", "version": "1.55"},
    ],
    "services": [
        {"name": "vercel", "detectedVia": "vercel.json"},
        {"name": "railway", "detectedVia": "railway"},
    ],
}


def demo_mode() -> bool:
    """#93 — public shared-demo mode: no-wallet /api/demo/session entry,
    destructive routes disabled, spend caps forced on. Off by default."""
    return os.environ.get("BUDDIES_DEMO", "0") == "1"


def cookie_secure() -> bool:
    """Set BUDDIES_COOKIE_SECURE=1 on the hosted HTTPS deploy so the session
    cookie is Secure; default False keeps local http dev working."""
    return os.environ.get("BUDDIES_COOKIE_SECURE", "0") == "1"


def demo_memory_key(auth_secret: str, entity_id: str) -> bytes:
    """#93 — a 32-byte encryption key for a demo entity, derived from
    BUDDIES_AUTH_SECRET + the entity id so it is (a) STABLE across restarts
    (on-disk per-visitor data still decrypts after a redeploy) and (b) UNIQUE
    PER VISITOR (one visitor's key can't read another's encrypted storage —
    per-user isolation). Seeded into wallet_key so the demo can use the #58
    encrypted persistence (tasks/memory/tech-profile) WITHOUT a wallet signature
    — which is what avoids the wallet-unlock modal a no-wallet visitor can't
    satisfy. v2 binds the entity; v1 (entity-less) demo data is intentionally
    orphaned by the move to per-visitor entities."""
    material = f"buddies-demo-memory-key-v2:{auth_secret}:{entity_id}"
    return hashlib.sha256(material.encode("utf-8")).digest()


def enabled() -> bool:
    # Demo mode ALWAYS forces the caps on — a public demo must be protected.
    return os.environ.get("BUDDIES_DEMO_LIMITS", "0") == "1" or demo_mode()


def _int_env(name: str, default: int) -> int:
    try:
        v = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return v if v > 0 else default


def per_ip_limit() -> int:
    return _int_env("BUDDIES_DEMO_IP_LIMIT", 20)          # hits per window


def per_ip_window_sec() -> int:
    return _int_env("BUDDIES_DEMO_IP_WINDOW_SEC", 60)


def daily_call_cap() -> int:
    return _int_env("BUDDIES_DEMO_DAILY_CALL_CAP", 2000)  # real 0G calls / UTC day


def check_ip(ip: str, now: float | None = None) -> bool:
    """Record a hit for `ip`; return True if it is within its window budget,
    False if it has exceeded the per-IP rate limit (caller should return 429).
    No-op (always True) when BUDDIES_DEMO_LIMITS is off."""
    if not enabled():
        return True
    now = time.monotonic() if now is None else now
    window = per_ip_window_sec()
    limit = per_ip_limit()
    cutoff = now - window
    key = ip or "unknown"
    with _LOCK:
        hits = _HITS.get(key)
        if hits is None:
            hits = []
            _HITS[key] = hits
        while hits and hits[0] < cutoff:   # drop times outside the window
            hits.pop(0)
        if len(hits) >= limit:
            return False
        hits.append(now)
        # Bound memory even under a flood of distinct in-window IP keys: drop
        # fully-idle buckets first; if still over the cap, evict the
        # oldest-touched. Best-effort — per-IP is already best-effort (Vercel
        # strips the real client IP), so the daily cap is the real spend guard.
        if len(_HITS) > _MAX_IP_KEYS:
            for k in [k for k, v in _HITS.items() if not v or v[-1] < cutoff]:
                _HITS.pop(k, None)
            if len(_HITS) > _MAX_IP_KEYS:
                oldest = sorted(_HITS, key=lambda k: _HITS[k][-1] if _HITS[k] else 0.0)
                for k in oldest[:len(_HITS) - _MAX_IP_KEYS]:
                    _HITS.pop(k, None)
        return True


def check_and_count_daily(wall_now: float | None = None) -> bool:
    """Return True (and increment) if a real 0G call is allowed under today's
    cap; False if the daily budget is spent. No-op (always True) when off."""
    global _day_key, _day_count
    if not enabled():
        return True
    wall_now = time.time() if wall_now is None else wall_now
    cap = daily_call_cap()
    with _LOCK:
        day = int(wall_now // 86400)
        if _day_key != day:
            _day_key = day
            _day_count = 0
        if _day_count >= cap:
            return False
        _day_count += 1
        return True


def over_budget(wall_now: float | None = None) -> bool:
    """True if today's 0G cap is ALREADY reached, WITHOUT incrementing — a cheap
    pre-check so a request can return a friendly 'budget reached' reply before
    doing work. The HARD enforcement is check_and_count_daily at the 0G-call
    layer (chat.async_chat_once); this is only the nice-UX shortcut."""
    if not enabled():
        return False
    wall_now = time.time() if wall_now is None else wall_now
    with _LOCK:
        if _day_key != int(wall_now // 86400):
            return False   # a new UTC day -> fresh budget
        return _day_count >= daily_call_cap()


def daily_used() -> tuple[int, int]:
    """(calls today, cap) — for an honest 'budget reached' message / health."""
    with _LOCK:
        return _day_count, daily_call_cap()


def _reset_for_tests() -> None:
    global _day_key, _day_count
    with _LOCK:
        _HITS.clear()
        _day_key = None
        _day_count = 0
