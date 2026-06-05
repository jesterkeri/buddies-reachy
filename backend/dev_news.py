"""Phase 2.2 - Curated developer news ranked by the user's tech profile.

Pulls from two keyless public sources:
  - Hacker News (Algolia public search API)
  - GitHub public Search API (repositories, sort by stars)

Items are scored against the user's tech profile (P2.4) by counting term hits
in title / url / source-language. Higher-affinity terms get higher weight, so
a user whose profile is dominated by Next + Supabase will see Next/Supabase
items first.

PRIVACY (Codex r1 CRITICAL):
  Profile-derived terms are TRANSMITTED to HN Algolia and GitHub Search as
  query parameters. Those services are centralized and log queries. We MUST
  NOT send the user's private-repo dep names externally.

  Mitigation in this module:
    - `_PUBLIC_TERM_ALLOWLIST` is a closed set of well-known framework /
      language / service names. The picker emits ONLY terms in this set.
      A private package like `@internal/secret-db` is filtered out before
      any network call.
    - URL is stripped of the query string in error logs so a transient
      failure doesn't persist the term in operational logs.
  Mitigation in the frontend:
    - UI shows the EXACT outbound terms before any call so the user can see
      what gets transmitted.
    - The "REFRESH" button bypasses the cache so a transient failure can be
      retried without waiting 15 minutes.

NO fabrication: if a source fails, we surface the error and return only the
items we actually fetched (per the no-fallbacks rule).

Per-user cache (15 min) protects against thundering herds. Single-flight
coalescing on GitHub Search (the rate-limited one) protects the shared
unauthenticated 10 req/min/IP cap.
"""

from __future__ import annotations

import calendar
import copy
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

import tech_profile
from memory import _validate_id

_log = logging.getLogger(__name__)


class PreviewTokenInvalid(Exception):
    """Raised when /dev-news is called with a missing, expired, mismatched
    or stale-fingerprint preview token. The caller (api.py) maps this to
    HTTP 409 so the frontend re-runs /preview and shows the new disclosure
    before any external call."""


def _terms_fingerprint(terms: list[dict]) -> str:
    """Stable short hash of the approved terms. Used to bind:
      - the preview token (the user consented to these terms)
      - the cache slot (different fingerprints can't share a slot)
      - the write check (only write if current fingerprint still matches)

    Codex r4 — replaces the per-user integer version counter. Versions
    were correctness state stored outside the token and could be reset by
    LRU eviction; the fingerprint is derived from the terms themselves so
    no per-user invalidation state can drift away.

    Affinity weights are intentionally excluded because they decay with
    wall-clock time even when the persisted profile is unchanged. The token
    still carries the frozen weights used to rank its authorized fetch."""
    payload = json.dumps(
        [(str(t.get("term", "")).lower(), str(t.get("kind", "")))
         for t in terms],
        sort_keys=False, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

_CACHE_TTL_SECONDS = 900
_FETCH_TIMEOUT = 6.0
_MAX_PROFILE_TERMS = 5
_MAX_OUT_ITEMS = 15
_TOTAL_DEADLINE_SECONDS = 12.0
# Codex r2 MAJOR — bound the upstream response body. HN + GitHub responses
# for our query shape are typically <100KB. Cap at 2MB as defense against a
# crafted/misbehaving upstream serving an unbounded body.
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# Codex r2 MAJOR — bound the per-user state structures so an attacker
# hitting unauthenticated endpoints with arbitrary user_ids can't exhaust
# memory. LRU eviction on overflow; loss of state for the evicted user is
# benign (their next fetch is a cache miss, not a correctness violation).
_MAX_USERS_TRACKED = 10_000
# Codex r2 MAJOR — global sliding-window rate limit for the GitHub Search
# API. Public unauthenticated cap is 10 req/min/IP; we leave headroom.
_GITHUB_CALLS_PER_MINUTE = 8

# Codex r1 CRITICAL — allowlist of public-safe terms. Profile entries that
# don't match this set are NOT transmitted externally. Keep additions
# conservative: only well-known languages/frameworks/services.
_PUBLIC_TERM_ALLOWLIST = frozenset({
    # Languages
    "typescript", "javascript", "python", "go", "rust", "java", "ruby",
    "php", "swift", "kotlin", "scala", "elixir", "clojure", "haskell",
    "ocaml", "zig", "lua", "dart", "r", "shell", "html", "css",
    # Backend frameworks
    "fastapi", "django", "flask", "express", "koa", "nestjs", "rails",
    "laravel", "spring", "gin", "fiber", "actix", "axum", "rocket",
    # Frontend / fullstack frameworks
    "next", "nuxt", "sveltekit", "remix", "astro", "vue", "svelte",
    "angular", "solid", "qwik", "react",
    # Build tools
    "vite", "webpack", "rollup", "esbuild", "turbopack",
    # Deploy / cloud services
    "vercel", "netlify", "cloudflare", "cloudflare-workers", "fly",
    "render", "heroku", "railway",
    # Backend services
    "supabase", "firebase", "stripe", "auth0", "clerk", "magic",
    "twilio", "sentry", "datadog", "posthog",
    # Datastores
    "postgres", "mysql", "mongodb", "redis", "sqlite", "elasticsearch",
    # ORMs / data
    "prisma", "drizzle", "sqlalchemy",
})

# Strict allowlist of characters in a term that we're about to put inside a
# GitHub Search `q=language:<lang>` qualifier. Anything beyond this gets the
# term rejected entirely (Codex r1 MAJOR query injection). Even allowlisted
# terms get re-validated here as defense-in-depth.
_GITHUB_TERM_RE = re.compile(r"^[A-Za-z0-9_+\-#]{1,32}$")

# Codex r4 redesign — single lock guards the cache + preview tokens. The
# per-user integer version counter is GONE; correctness now flows through
# the terms fingerprint stored on the token AND on each cache entry. LRU
# eviction of any of these structures is benign: a cache miss is correct,
# and a missing token surfaces as 409 → frontend re-previews.
_state_lock = threading.Lock()
# Cache key is (user_id, terms_fingerprint). Different terms for the same
# user occupy different slots; eviction of any slot is safe.
_cache: "OrderedDict[tuple[str, str], dict]" = OrderedDict()
# Preview tokens — the consent + transmission binding. Contain the user's
# approved terms + their fingerprint at consent time. Validation re-derives
# the fingerprint from the CURRENT profile and rejects on drift.
_preview_tokens: "OrderedDict[str, dict]" = OrderedDict()   # token -> {user_id, terms, fingerprint, created_at}
_MAX_PREVIEW_TOKENS = 5_000
_PREVIEW_TOKEN_TTL = 300

# Single-flight coalescing for GitHub Search (the rate-limited source).
# Keyed by language term; one in-flight request per term across all users.
_github_inflight: dict[str, threading.Event] = {}
_github_inflight_lock = threading.Lock()
_github_results_cache: "OrderedDict[str, tuple[float, list[dict], list[str]]]" = OrderedDict()
_GITHUB_RESULT_TTL = 600

# Codex r2 MAJOR — global rate limiter (sliding window) for GitHub Search.
# Per-language coalescing alone doesn't help 11 unique users with 11
# different languages each.
_github_rate_lock = threading.Lock()
_github_call_ts: list[float] = []


def _now() -> int:
    return int(time.time())


def _strip_query(url: str) -> str:
    """For error logging — keep the host + path but drop the query string so
    transmitted terms don't end up in operational logs (Codex r1 CRITICAL)."""
    try:
        parts = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        return url[:64]


# ── Profile version + LRU bound (under _state_lock) ──────────────────────

def _evict_lru_cache_locked() -> None:
    """Caller MUST hold _state_lock. Bound the cache LRU. Eviction is
    benign — a refetch on miss is always correct because the fingerprint
    embedded in each cache entry's key prevents stale-cross-fingerprint
    returns."""
    while len(_cache) > _MAX_USERS_TRACKED:
        _cache.popitem(last=False)


def _evict_expired_tokens_locked(now_ts: int) -> None:
    """Caller MUST hold _state_lock. Drop any token whose TTL elapsed.
    Called opportunistically during preview mint and validation."""
    expired = [t for t, e in _preview_tokens.items()
               if (now_ts - int(e.get("created_at") or 0)) > _PREVIEW_TOKEN_TTL]
    for t in expired:
        _preview_tokens.pop(t, None)


# ── Tech-profile term selection (allowlist-filtered) ─────────────────────

def _pick_query_terms(profile: dict | None) -> tuple[list[dict], int]:
    """Return up to _MAX_PROFILE_TERMS allowlisted terms + the count of
    profile entries that were FILTERED OUT for privacy (used to surface
    'N private terms suppressed' to the UI honestly)."""
    if not profile:
        return [], 0
    summary = tech_profile.affinity_summary(profile, top_n=_MAX_PROFILE_TERMS * 4)
    candidates: list[tuple[float, str, str]] = []  # (weight, term, kind)
    for s in summary.get("services") or []:
        if s.get("name"):
            candidates.append((float(s["affinity"]), s["name"], "service"))
    for d in summary.get("deps") or []:
        name = d.get("name") or ""
        bare = name.split("/")[-1] if "/" in name else name
        if bare:
            candidates.append((float(d.get("affinity") or 0), bare, "dep"))
    for l in summary.get("languages") or []:
        if l.get("name"):
            candidates.append((float(l.get("affinity") or 0), l["name"], "language"))

    # Codex r1 CRITICAL — filter through the public-safe allowlist BEFORE
    # any transmission. Anything outside is suppressed.
    suppressed = 0
    allowed: list[tuple[float, str, str]] = []
    for weight, term, kind in candidates:
        if term.lower() in _PUBLIC_TERM_ALLOWLIST:
            allowed.append((weight, term, kind))
        else:
            suppressed += 1

    # Dedup case-insensitively. Codex r2 MINOR — on equal weight, PREFER
    # kind=="language" so a profile with dep "go" AND language "Go" at
    # equal affinity keeps the language entry (the GitHub fetcher uses
    # kind=="language" to pick the search lang).
    _kind_priority = {"language": 0, "service": 1, "dep": 2}
    seen: dict[str, tuple[str, float, str]] = {}
    for weight, term, kind in allowed:
        key = term.lower().strip()
        if not key:
            continue
        existing = seen.get(key)
        if existing is None:
            seen[key] = (term, weight, kind)
            continue
        ex_term, ex_weight, ex_kind = existing
        if weight > ex_weight or (
            weight == ex_weight and _kind_priority[kind] < _kind_priority[ex_kind]
        ):
            seen[key] = (term, weight, kind)
    ranked = sorted(seen.values(), key=lambda v: v[1], reverse=True)
    return ([
        {"term": term, "weight": w, "kind": kind}
        for term, w, kind in ranked[:_MAX_PROFILE_TERMS]
    ], suppressed)


def preview_terms(user_id: str) -> dict:
    """Codex r4 redesign — mint a preview token bound by a terms
    fingerprint (not a per-user version counter). The fingerprint is
    derived from the approved terms themselves, so no external state can
    drift it; the token is self-validating against the current profile."""
    _validate_id(user_id, kind="user_id")
    # Read profile + pick terms BEFORE taking the lock. The fingerprint
    # captures exactly what the user is about to see + consent to. The
    # write into the token store is atomic. Codex r4 MINOR — the small
    # window between read and store cannot produce a stale token because
    # the fingerprint is bound to the read profile, NOT to any per-user
    # version counter.
    profile = tech_profile.read_profile(user_id)
    terms, suppressed = _pick_query_terms(profile)
    fingerprint = _terms_fingerprint(terms)
    token = secrets.token_urlsafe(18)
    now = _now()
    with _state_lock:
        _evict_expired_tokens_locked(now)
        _preview_tokens[token] = {
            "user_id": user_id,
            "terms": [dict(t) for t in terms],
            "fingerprint": fingerprint,
            "created_at": now,
        }
        _preview_tokens.move_to_end(token)
        while len(_preview_tokens) > _MAX_PREVIEW_TOKENS:
            _preview_tokens.popitem(last=False)
    return {
        "terms_used": terms,
        "suppressed_term_count": suppressed,
        "profile_present": profile is not None,
        "preview_token": token,
        "fingerprint": fingerprint,
        "expires_in_seconds": _PREVIEW_TOKEN_TTL,
    }


def _validate_token_locked(user_id: str, token: str, now_ts: int) -> dict:
    """Caller MUST hold _state_lock. Returns the token entry on success.
    Raises PreviewTokenInvalid on any failure. The fingerprint comparison
    is done by the caller AFTER fetching the current profile (which is a
    storage read; we don't want to hold the lock during it)."""
    if not token:
        raise PreviewTokenInvalid("missing preview_token")
    entry = _preview_tokens.get(token)
    if entry is None:
        raise PreviewTokenInvalid("unknown or already-consumed preview_token")
    if entry.get("user_id") != user_id:
        raise PreviewTokenInvalid("preview_token user_id mismatch")
    age = now_ts - int(entry.get("created_at") or 0)
    if age > _PREVIEW_TOKEN_TTL:
        _preview_tokens.pop(token, None)
        raise PreviewTokenInvalid("preview_token expired")
    return entry


# ── HTTP ─────────────────────────────────────────────────────────────────

def _http_get_json(url: str, *, timeout: float = _FETCH_TIMEOUT) -> dict | list | None:
    """Codex r2 MAJOR — `r.read(N)` caps the upstream body so a misbehaving
    HN/GitHub response can't allocate unbounded memory."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Buddies/2.2 (+https://buddies.example/dev-news)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            # Read up to _MAX_RESPONSE_BYTES + 1 so we can detect overflow.
            data = r.read(_MAX_RESPONSE_BYTES + 1)
            if len(data) > _MAX_RESPONSE_BYTES:
                _log.warning("dev_news upstream body too large",
                             extra={"url": _strip_query(url),
                                    "bytes": len(data)})
                return None
            return json.loads(data)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            json.JSONDecodeError, ConnectionError) as e:
        # Codex r1 CRITICAL — strip the query string from logged URLs so
        # transmitted terms don't end up in operational logs.
        _log.warning("dev_news fetch failed",
                     extra={"url": _strip_query(url), "error": str(e)[:120]})
        return None


def _http_with_deadline(url: str, deadline_monotonic: float) -> dict | list | None:
    """Codex r2 MAJOR — strict deadline propagation. Compute the remaining
    budget and pass `min(_FETCH_TIMEOUT, remaining)` into the actual HTTP
    call so a single slow upstream can't blow past the request budget."""
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        return None
    return _http_get_json(url, timeout=min(_FETCH_TIMEOUT, remaining))


def _github_rate_limit_acquire(deadline_monotonic: float) -> bool:
    """Codex r2 MAJOR — sliding-window global limiter. Codex r3 MINOR:
    check the deadline BEFORE consuming a token, so a slow HN call that
    blew the budget can't still drain a GitHub token before the deadline
    check inside the fetcher fires."""
    if time.monotonic() >= deadline_monotonic:
        return False
    while True:
        with _github_rate_lock:
            now = time.monotonic()
            if now >= deadline_monotonic:
                return False
            _github_call_ts[:] = [t for t in _github_call_ts if now - t < 60.0]
            if len(_github_call_ts) < _GITHUB_CALLS_PER_MINUTE:
                _github_call_ts.append(now)
                return True
            wait_secs = 60.0 - (now - _github_call_ts[0]) + 0.05
        if time.monotonic() + wait_secs > deadline_monotonic:
            return False
        time.sleep(min(wait_secs, 0.5))


# ── Source fetchers (one per source — fail isolated per item) ───────────

def _safe_get(d, key, default=None):
    """Defense-in-depth: many of the upstream item fields are typed but a
    bad payload could send a dict where we expect a string. _safe_str at
    the storage boundary already protects us; here we just shrug off
    AttributeError so one bad item never breaks the whole fetch."""
    try:
        return d.get(key, default)
    except AttributeError:
        return default


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fetch_hackernews(terms: list[dict], *,
                     deadline_monotonic: float) -> tuple[list[dict], list[str]]:
    """Algolia HN search for each top term. Returns (items, errors).
    Codex r2 MAJOR — uses _http_with_deadline so individual calls respect
    the request budget."""
    items: list[dict] = []
    errors: list[str] = []
    if not terms:
        return items, errors
    cutoff = _now() - 7 * 86_400
    for t in terms[:3]:
        if time.monotonic() >= deadline_monotonic:
            errors.append(f"hn:{t.get('term', '?')}:deadline")
            continue
        term = t.get("term") or ""
        if not term:
            continue
        qs = urllib.parse.urlencode({
            "query": term,
            "tags": "story",
            "hitsPerPage": "10",
            "numericFilters": f"created_at_i>={cutoff}",
        })
        url = f"https://hn.algolia.com/api/v1/search_by_date?{qs}"
        data = _http_with_deadline(url, deadline_monotonic)
        if not isinstance(data, dict) or "hits" not in data:
            errors.append(f"hn:{term}")
            continue
        hits = data.get("hits")
        if not isinstance(hits, list):
            errors.append(f"hn:{term}:malformed")
            continue
        for hit in hits:
            try:
                if not isinstance(hit, dict):
                    # Codex r2 MINOR — surface malformed items as errors so
                    # source honesty doesn't silently drop them.
                    errors.append(f"hn:{term}:item_parse")
                    continue
                title = (_safe_get(hit, "title") or "").strip()
                link = (_safe_get(hit, "url")
                        or f"https://news.ycombinator.com/item?id={_safe_get(hit, 'objectID', '')}")
                if not title:
                    continue
                items.append({
                    "title": str(title)[:200],
                    "url": str(link)[:400],
                    "source": "hn",
                    "posted_at": _safe_int(_safe_get(hit, "created_at_i")),
                    "points": _safe_int(_safe_get(hit, "points")),
                    "comments": _safe_int(_safe_get(hit, "num_comments")),
                    "query_term": term,
                })
            except Exception as e:
                errors.append(f"hn:{term}:item_parse")
                _log.debug("hn item parse failed", extra={"error": str(e)[:80]})
    return items, errors


def _fetch_github_for_language(lang: str, *,
                                deadline_monotonic: float) -> tuple[list[dict], list[str]]:
    """Single-flight global coalescing per language term (Codex r1 MAJOR
    rate-limit). One in-flight request per (source, term) across users.
    Cached cross-user for _GITHUB_RESULT_TTL seconds."""
    # Validate the language term against the strict allowlist regex —
    # defense-in-depth on top of the _PUBLIC_TERM_ALLOWLIST filter (Codex r1
    # MAJOR GitHub query injection). Without this a crafted `lang` like
    # `Go stars:>100000` would inject additional qualifiers into the q= param.
    if not _GITHUB_TERM_RE.fullmatch(lang):
        return [], [f"github:{lang}:invalid_chars"]

    key = lang.lower()
    # Cache check. Codex r2 CRITICAL — return DEEP COPIES so the caller's
    # downstream mutation can't bleed into other users' cached payloads.
    cached = _github_results_cache.get(key)
    if cached and (_now() - cached[0]) < _GITHUB_RESULT_TTL:
        _github_results_cache.move_to_end(key)
        return copy.deepcopy(cached[1]), list(cached[2])

    with _github_inflight_lock:
        event = _github_inflight.get(key)
        if event is None:
            event = threading.Event()
            _github_inflight[key] = event
            should_fetch = True
        else:
            should_fetch = False

    if not should_fetch:
        wait_secs = max(0.0, deadline_monotonic - time.monotonic())
        event.wait(timeout=min(wait_secs, 5.0))
        cached = _github_results_cache.get(key)
        if cached and (_now() - cached[0]) < _GITHUB_RESULT_TTL:
            return copy.deepcopy(cached[1]), list(cached[2])
        return [], [f"github:{lang}:coalesce_miss"]

    try:
        # Codex r2 MAJOR — global cross-user rate limit BEFORE the call.
        if not _github_rate_limit_acquire(deadline_monotonic):
            return [], [f"github:{lang}:rate_limited"]
        if time.monotonic() >= deadline_monotonic:
            return [], [f"github:{lang}:deadline"]
        since = time.strftime("%Y-%m-%d",
                              time.gmtime(_now() - 30 * 86_400))
        qs = urllib.parse.urlencode({
            "q": f"language:{lang} created:>{since}",
            "sort": "stars",
            "order": "desc",
            "per_page": "10",
        })
        url = f"https://api.github.com/search/repositories?{qs}"
        data = _http_with_deadline(url, deadline_monotonic)
        if not isinstance(data, dict) or "items" not in data:
            _github_results_cache[key] = (_now(), [], [f"github:{lang}"])
            _github_results_cache.move_to_end(key)
            while len(_github_results_cache) > 200:
                _github_results_cache.popitem(last=False)
            return [], [f"github:{lang}"]
        repos = data.get("items")
        if not isinstance(repos, list):
            _github_results_cache[key] = (_now(), [], [f"github:{lang}:malformed"])
            return [], [f"github:{lang}:malformed"]
        items: list[dict] = []
        errors: list[str] = []
        for repo in repos:
            try:
                if not isinstance(repo, dict):
                    # Codex r2 MINOR — surface malformed item.
                    errors.append(f"github:{lang}:item_parse")
                    continue
                full_name = _safe_get(repo, "full_name") or ""
                if not full_name:
                    continue
                desc = (_safe_get(repo, "description") or "").strip()
                title = f"{full_name} — {desc}"[:200]
                items.append({
                    "title": title,
                    "url": str(_safe_get(repo, "html_url") or "")[:400],
                    "source": "github",
                    "posted_at": _parse_github_ts(str(_safe_get(repo, "created_at") or "")),
                    "stars": _safe_int(_safe_get(repo, "stargazers_count")),
                    "language": str(_safe_get(repo, "language") or lang)[:64],
                    "query_term": lang,
                })
            except Exception as e:
                errors.append(f"github:{lang}:item_parse")
                _log.debug("gh item parse failed", extra={"error": str(e)[:80]})
        _github_results_cache[key] = (_now(), items, errors)
        _github_results_cache.move_to_end(key)
        while len(_github_results_cache) > 200:
            _github_results_cache.popitem(last=False)
        # Return deep copies for safety (the cache will hand out copies on
        # next read anyway, but this ensures the FIRST caller is consistent).
        return copy.deepcopy(items), list(errors)
    finally:
        event.set()
        with _github_inflight_lock:
            _github_inflight.pop(key, None)


def _fetch_github_trending(terms: list[dict], *,
                            deadline_monotonic: float) -> tuple[list[dict], list[str]]:
    """Pick the highest-affinity term whose kind is 'language' and search
    GitHub for recently-created repos in that language."""
    # Codex r1 MAJOR — preserve term type explicitly via the `kind` field
    # set by _pick_query_terms; don't rely on the casing heuristic.
    lang = next((t["term"] for t in terms if t.get("kind") == "language"), None)
    if not lang:
        return [], []
    return _fetch_github_for_language(lang, deadline_monotonic=deadline_monotonic)


def _parse_github_ts(ts: str) -> int:
    """Codex r1 MINOR — UTC, not local time."""
    if not ts:
        return 0
    try:
        return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, OverflowError):
        return 0


# ── Ranking ──────────────────────────────────────────────────────────────

def _rank_items(items: list[dict], terms: list[dict]) -> list[dict]:
    """Score each item by term hits in title + url + language. Codex r1 MAJOR
    fixed the original "title+url only" dropping. Codex r2 CRITICAL: this
    function MUST NOT mutate the input dicts — the GitHub cross-user cache
    hands out the same dict references to every reader, so mutating `score`
    and `profile_matches` here leaks one user's ranking into another user's
    cached payload. We return brand-new dicts."""
    if not items:
        return []
    weights = {t["term"].lower(): float(t["weight"]) for t in terms}
    out: list[dict] = []
    for src in items:
        try:
            haystack_parts = [
                str(src.get("title") or ""),
                str(src.get("url") or ""),
                str(src.get("language") or ""),
            ]
            haystack = " ".join(haystack_parts).lower()
            matches: list[str] = []
            score = 0.0
            for term_lower, weight in weights.items():
                if re.search(rf"\b{re.escape(term_lower)}\b", haystack):
                    matches.append(term_lower)
                    score += weight
            age = _now() - _safe_int(src.get("posted_at"))
            if 0 < age < 86_400:
                score += 0.1
            elif 0 < age < 7 * 86_400:
                score += 0.05
            if src.get("source") == "hn":
                score += min(0.2, _safe_int(src.get("points")) / 1000.0)
            elif src.get("source") == "github":
                score += min(0.2, _safe_int(src.get("stars")) / 5000.0)
            # NEW dict — no mutation of src.
            scored = dict(src)
            scored["score"] = round(score, 4)
            scored["profile_matches"] = matches
            out.append(scored)
        except Exception:
            continue
    if terms:
        out = [item for item in out if item["profile_matches"]]
    out.sort(key=lambda x: x["score"], reverse=True)
    seen_urls: set[str] = set()
    deduped: list[dict] = []
    for item in out:
        url = item.get("url") or ""
        if url in seen_urls:
            continue
        seen_urls.add(url)
        deduped.append(item)
    return deduped[:_MAX_OUT_ITEMS]


# ── Public API ───────────────────────────────────────────────────────────

def get_dev_news(user_id: str, *, preview_token: str,
                  force_refresh: bool = False) -> dict:
    """Codex r4 redesign — atomic token validation + cache check under one
    lock. Cache is keyed by (user_id, fingerprint); different fingerprints
    can't share a slot, so the cache cannot return news that was ranked for
    a different set of approved terms. The fingerprint comparison at
    write time prevents a stale-fingerprint fetch from polluting a fresh
    cache slot.
    """
    _validate_id(user_id, kind="user_id")
    now = _now()

    # Step 1: read CURRENT profile + derive fingerprint OUTSIDE the lock
    # (profile read may hit storage; not lock-friendly). Then enter the
    # lock to atomically (a) validate the token, (b) compare fingerprint,
    # (c) check cache.
    current_profile = tech_profile.read_profile(user_id)
    current_terms, _ = _pick_query_terms(current_profile)
    current_fingerprint = _terms_fingerprint(current_terms)

    with _state_lock:
        entry = _validate_token_locked(user_id, preview_token, now)
        approved_fingerprint = entry.get("fingerprint") or ""
        if approved_fingerprint != current_fingerprint:
            # Profile drifted between preview and fetch. The token must
            # not be reused; the next preview produces a new fingerprint +
            # the user re-sees + re-consents.
            _preview_tokens.pop(preview_token, None)
            raise PreviewTokenInvalid("profile changed since preview; re-run /preview")
        approved_terms = [dict(t) for t in entry["terms"]]
        _preview_tokens.move_to_end(preview_token)

        # Cache check — only on a slot with the SAME fingerprint.
        cache_key = (user_id, approved_fingerprint)
        if not force_refresh:
            cached = _cache.get(cache_key)
            if cached and (now - cached["fetched_at"]) < _CACHE_TTL_SECONDS:
                _cache.move_to_end(cache_key)
                payload = copy.deepcopy(cached["payload"])
                payload["cache_age_seconds"] = now - cached["fetched_at"]
                return payload

    # Step 2: actual network fetch OUTSIDE the lock.
    started_at = time.monotonic()
    deadline_monotonic = started_at + _TOTAL_DEADLINE_SECONDS
    terms = approved_terms

    hn_items, hn_errors = _fetch_hackernews(
        terms, deadline_monotonic=deadline_monotonic)
    gh_items, gh_errors = _fetch_github_trending(
        terms, deadline_monotonic=deadline_monotonic)
    items = _rank_items(hn_items + gh_items, terms)

    payload = {
        "items": items,
        "terms_used": terms,
        "suppressed_term_count": 0,   # disclosed at /preview time
        "fingerprint": approved_fingerprint,
        "fetched_at": _now(),
        "cache_age_seconds": 0,
        "source_errors": hn_errors + gh_errors,
        "deadline_hit": time.monotonic() >= deadline_monotonic,
    }

    # Step 3: write cache only if the profile fingerprint STILL matches
    # what we approved. A racing clear/update will have changed the
    # current fingerprint; we refuse to cache stale-fingerprint data.
    fresh_profile = tech_profile.read_profile(user_id)
    fresh_terms, _ = _pick_query_terms(fresh_profile)
    fresh_fingerprint = _terms_fingerprint(fresh_terms)
    if fresh_fingerprint == approved_fingerprint:
        with _state_lock:
            _cache[(user_id, approved_fingerprint)] = {
                "fetched_at": payload["fetched_at"],
                "payload": payload,
            }
            _cache.move_to_end((user_id, approved_fingerprint))
            _evict_lru_cache_locked()
    return payload


def clear_dev_news_cache(user_id: str | None = None) -> dict:
    """Drop the user's cache slots and invalidate any outstanding preview
    tokens for that user. Codex r4 — no version counter to bump anymore;
    cache lookup is fingerprint-keyed, and a stale fingerprint mismatch
    on the next fetch rejects automatically. Token invalidation here is
    a courtesy: even without it, a token whose fingerprint diverges from
    the post-clear profile will be rejected at validation time.

    An already-authorized in-flight fetch may repopulate its identical
    fingerprint slot after this returns. That is safe: a concurrent profile
    change makes the post-fetch fingerprint check reject the write."""
    if user_id is None:
        with _state_lock:
            cleared_cache = len(_cache)
            cleared_tokens = len(_preview_tokens)
            _cache.clear()
            _preview_tokens.clear()
        return {"cleared_cache_entries": cleared_cache,
                "cleared_tokens": cleared_tokens}
    with _state_lock:
        # Drop every cache slot for this user (any fingerprint).
        to_drop_cache = [k for k in _cache if k[0] == user_id]
        for k in to_drop_cache:
            del _cache[k]
        # Drop every outstanding preview token for this user. They'd be
        # rejected at validation anyway (fingerprint mismatch after the
        # underlying profile changes), but explicit cleanup keeps the
        # token store compact.
        to_drop_tok = [t for t, e in _preview_tokens.items()
                       if e.get("user_id") == user_id]
        for t in to_drop_tok:
            del _preview_tokens[t]
    return {"cleared_cache_entries": len(to_drop_cache),
            "cleared_tokens": len(to_drop_tok),
            "user_id": user_id}
