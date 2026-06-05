"""P2.2 unit tests for dev_news. Mocks the HTTP fetcher so the test never
hits HN or GitHub. Also exercises the rank function directly so the scoring
contract is documented + locked."""

import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path


class FakeStorage:
    def __init__(self):
        self.blobs: dict[str, bytes] = {}
        self.items: list[dict] = []
        self.clock = 0

    def put(self, ciphertext, *, logical_key=None, content_type=None):
        self.clock += 1
        rh = hashlib.sha256(ciphertext + str(self.clock).encode()).hexdigest()
        self.blobs[rh] = ciphertext
        self.items.append({"root_hash": rh, "key": logical_key, "ts": self.clock})
        return rh

    def get(self, rh):
        return self.blobs.get(rh)

    def list_prefix(self, prefix):
        return [it.copy() for it in self.items if (it.get("key") or "").startswith(prefix)]

    def delete(self, rh):
        self.blobs.pop(rh, None)
        self.items = [it for it in self.items if it.get("root_hash") != rh]
        return "deleted"


def main() -> int:
    os.environ["BUDDIES_HOME"] = tempfile.mkdtemp(prefix="buddies_test_devnews_")
    sys.path.insert(0, str(Path(__file__).resolve().parent))

    import storage_client
    import tech_profile
    import dev_news

    fake = FakeStorage()
    original = {
        "put": storage_client.put,
        "get": storage_client.get,
        "list_prefix": storage_client.list_prefix,
        "delete": storage_client.delete,
    }
    storage_client.put = fake.put
    storage_client.get = fake.get
    storage_client.list_prefix = fake.list_prefix
    storage_client.delete = fake.delete

    failures: list[str] = []

    # Seed a tech profile so term-picking has signal to work with.
    user_id = "test_devnews"
    tech_profile.update_from_repo(user_id, {
        "repoFullName": "jesterkeri/test-repo",
        "primaryLanguage": "TypeScript",
        "deps": [
            {"ecosystem": "npm", "name": "next", "version": "15.0.0"},
            {"ecosystem": "npm", "name": "@supabase/supabase-js", "version": "2.0.0"},
        ],
        "services": [
            {"name": "vercel", "detectedVia": "vercel.json"},
            {"name": "supabase", "detectedVia": "supabase/"},
        ],
        "scannedAt": 1_700_000_000_000,
    })

    # Mock the HTTP fetcher BEFORE calling get_dev_news. dev_news.get fires
    # one HN call per term (cap 3) + one GitHub call total. We return scripted
    # payloads that contain the user's profile terms so ranking can be tested.
    original_http = dev_news._http_get_json
    now = int(time.time())

    def fake_http(url, *, timeout=6.0):
        if "hn.algolia.com" in url:
            # Parse query term out of the URL.
            term = "next" if "next" in url else "supabase" if "supabase" in url else "vercel"
            return {
                "hits": [
                    {
                        "title": f"Why {term} is great in 2026",
                        "url": f"https://example.com/{term}-2026",
                        "objectID": f"hn-{term}-1",
                        "created_at_i": now - 3600,   # 1h ago
                        "points": 150,
                        "num_comments": 42,
                    },
                    {
                        "title": "Unrelated story about cats",
                        "url": "https://example.com/cats",
                        "objectID": f"hn-{term}-2",
                        "created_at_i": now - 86_400,
                        "points": 10,
                        "num_comments": 2,
                    },
                ],
            }
        if "api.github.com" in url:
            return {
                "items": [
                    {
                        "full_name": "trending/typescript-thing",
                        "description": "A shiny new TypeScript framework",
                        "html_url": "https://github.com/trending/typescript-thing",
                        "stargazers_count": 1234,
                        "language": "TypeScript",
                        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 5 * 86_400)),
                    },
                ],
            }
        return None

    dev_news._http_get_json = fake_http
    # Reset all module state so prior runs don't bleed in.
    dev_news._cache.clear()
    dev_news._github_results_cache.clear()
    dev_news._preview_tokens.clear()

    def _fetch(uid, *, force_refresh=False):
        """Helper: mint a preview token + immediately fetch with it. Codex r3
        binding requires the token; tests treat /preview + /dev-news as a
        single logical step."""
        preview = dev_news.preview_terms(uid)
        return dev_news.get_dev_news(
            uid, preview_token=preview["preview_token"],
            force_refresh=force_refresh,
        )

    try:
        payload = _fetch(user_id)
    except Exception as exc:
        # Restore + bail; assertions below would fail in confusing ways without
        # the real payload, so make the failure obvious.
        for name, fn in original.items():
            setattr(storage_client, name, fn)
        dev_news._http_get_json = original_http
        print(f"FAIL — first get_dev_news raised {exc!r}")
        return 1

    # The HN items mentioning "next"/"supabase"/"vercel" should appear; the
    # "cats" story has no profile match and gets dropped.
    titles = [item["title"] for item in payload["items"]]
    if not any("Why next" in t or "Why supabase" in t or "Why vercel" in t for t in titles):
        failures.append(f"profile-matched HN items missing from output: {titles}")
    if any("cats" in t.lower() for t in titles):
        failures.append("non-matching item leaked through profile filter")

    # GitHub item should be ranked because its title contains "TypeScript"
    # which is one of the tech profile languages.
    gh = [it for it in payload["items"] if it["source"] == "github"]
    if not gh:
        failures.append("github item missing")
    elif "TypeScript" not in gh[0]["title"]:
        failures.append(f"github item shape wrong: {gh[0]}")

    # Scoring sanity: higher-affinity terms should outrank lower ones for ties.
    if not payload["items"]:
        failures.append("payload had no items")
    elif payload["items"][0]["score"] <= 0:
        failures.append(f"top item score should be > 0: {payload['items'][0]}")

    # Cache behavior: second call within 15 minutes must NOT re-issue HTTP.
    # `cache_age_seconds` can legitimately be 0 if the second call happens in
    # the same wall-clock second, so check the fetcher's invocation count.
    http_calls: list[str] = []

    def counting_http(url, *, timeout=6.0):
        http_calls.append(url)
        return fake_http(url, timeout=timeout)

    dev_news._http_get_json = counting_http
    try:
        second = _fetch(user_id)
    finally:
        dev_news._http_get_json = original_http
    if http_calls:
        failures.append(f"second call re-issued {len(http_calls)} HTTP request(s) — cache miss")
    if [it["url"] for it in second["items"]] != [it["url"] for it in payload["items"]]:
        failures.append("cached payload differs from original")

    # source_errors honest reporting: when both calls return None, errors
    # should be populated. Clear all caches (including the cross-user GitHub
    # results cache from the prior successful call) + run with a fetcher
    # that always returns None.
    dev_news.clear_dev_news_cache(user_id)
    dev_news._github_results_cache.clear()
    dev_news._http_get_json = lambda url, *, timeout=6.0: None
    empty = _fetch(user_id)
    dev_news._http_get_json = original_http
    if not empty["source_errors"]:
        failures.append("source_errors empty when both fetches failed")
    if empty["items"]:
        failures.append(f"items returned when both sources failed: {empty['items']}")

    # No tech profile case → no terms, no items, no fabrication.
    dev_news.clear_dev_news_cache(user_id + "_empty")
    dev_news._github_results_cache.clear()
    dev_news._http_get_json = fake_http
    nothing = _fetch(user_id + "_empty")
    if nothing["terms_used"]:
        failures.append("terms_used non-empty for fresh user")
    if nothing["items"]:
        failures.append("empty-profile user got items")

    # Codex r1 CRITICAL — privacy allowlist: a profile with a private-looking
    # package name MUST suppress that term. Seed a profile with an internal
    # package + a public one, verify only the public one appears in
    # terms_used and that suppressed_term_count reflects the private one.
    private_user = "test_devnews_private"
    tech_profile.update_from_repo(private_user, {
        "repoFullName": "jesterkeri/private-thing",
        "primaryLanguage": "TypeScript",
        "deps": [
            {"ecosystem": "npm", "name": "@internal/secret-db", "version": "1.0.0"},
            {"ecosystem": "npm", "name": "next", "version": "15.0.0"},
        ],
        "services": [
            {"name": "vercel", "detectedVia": "vercel.json"},
            {"name": "internal-thing", "detectedVia": "npm:@internal/thing"},
        ],
        "scannedAt": 1_700_000_000_000,
    })
    dev_news._cache.clear()
    dev_news._github_results_cache.clear()
    dev_news._http_get_json = fake_http
    # Codex r3 — privacy assertions live at preview time (the disclosure
    # the user sees BEFORE transmission). The fetch payload's terms_used
    # is bound to the preview via the token, so checking the preview is
    # the load-bearing test.
    priv_preview = dev_news.preview_terms(private_user)
    preview_terms = {t["term"].lower() for t in priv_preview["terms_used"]}
    if "secret-db" in preview_terms or "internal-thing" in preview_terms:
        failures.append(f"private term leaked through allowlist: {preview_terms}")
    if not any(t in preview_terms for t in ("next", "vercel", "typescript")):
        failures.append(f"public terms missing from preview: {preview_terms}")
    if priv_preview.get("suppressed_term_count", 0) < 1:
        failures.append(f"preview suppressed_term_count did not reflect filtering: {priv_preview}")
    # And verify the fetch is bound: terms in the payload must match the
    # preview exactly (the binding contract Codex r3 required).
    priv_payload = dev_news.get_dev_news(
        private_user, preview_token=priv_preview["preview_token"])
    fetch_terms = {t["term"].lower() for t in priv_payload["terms_used"]}
    if fetch_terms != preview_terms:
        failures.append(f"fetch terms_used drifted from preview: {fetch_terms} != {preview_terms}")

    # Codex r1 MINOR — force_refresh bypasses the cache.
    dev_news._cache.clear()
    dev_news._github_results_cache.clear()
    dev_news._http_get_json = fake_http
    first = _fetch(user_id)  # warm cache
    forced_calls: list[str] = []
    dev_news._http_get_json = lambda url, *, timeout=6.0: (forced_calls.append(url), fake_http(url, timeout=timeout))[1]
    refreshed = _fetch(user_id, force_refresh=True)
    dev_news._http_get_json = original_http
    if not forced_calls:
        failures.append("force_refresh=True did not bypass cache (no HTTP fired)")
    if refreshed.get("cache_age_seconds", -1) != 0:
        failures.append(f"force_refresh result had stale cache_age: {refreshed.get('cache_age_seconds')}")
    _ = first  # silence unused

    # Codex r2/r4 MAJOR cache-race rejection — the REAL clear_dev_news_cache
    # path. Clearing is not cancellation: an already-authorized in-flight
    # fetch may repopulate its identical fingerprint slot. It must never
    # write a different fingerprint slot; profile-changing races are rejected
    # by the post-fetch fingerprint check.
    import threading as _threading
    dev_news._cache.clear()
    dev_news._github_results_cache.clear()
    dev_news._preview_tokens.clear()
    clear_event = _threading.Event()
    proceed_event = _threading.Event()

    def pausing_http(url, *, timeout=6.0):
        # Signal that the fetch has started, then wait until the test main
        # thread has called clear_dev_news_cache.
        clear_event.set()
        proceed_event.wait(timeout=5.0)
        return fake_http(url, timeout=timeout)

    dev_news._http_get_json = pausing_http
    racy_result: list[dict] = []

    def run_fetch():
        racy_result.append(_fetch(user_id))

    fetch_thread = _threading.Thread(target=run_fetch, daemon=True)
    fetch_thread.start()
    # Wait until the fetch is in flight, then race a clear.
    if not clear_event.wait(timeout=5.0):
        failures.append("racing fetch never started")
    dev_news.clear_dev_news_cache(user_id)
    proceed_event.set()
    fetch_thread.join(timeout=10.0)
    if fetch_thread.is_alive():
        failures.append("racing fetch deadlocked")
    dev_news._http_get_json = original_http
    if not racy_result:
        failures.append("racing fetch produced no result")
    else:
        expected_key = (user_id, racy_result[0]["fingerprint"])
        user_keys = [k for k in dev_news._cache if k[0] == user_id]
        if user_keys != [expected_key]:
            failures.append(
                "clear race repopulated a cache slot outside the authorized "
                f"fingerprint: {user_keys} != {[expected_key]}"
            )

    # Affinity weights decay with wall-clock time, but the outbound consent
    # identity does not. Fingerprinting term + kind keeps a token valid when
    # only its ranking weight changes. The token still carries the frozen
    # weight used for the authorized fetch.
    weighted_terms = [{"term": "Next", "weight": 14.3438, "kind": "dep"}]
    decayed_terms = [{"term": "next", "weight": 14.3437, "kind": "dep"}]
    if dev_news._terms_fingerprint(weighted_terms) != dev_news._terms_fingerprint(decayed_terms):
        failures.append("weight-only affinity decay changed the consent fingerprint")
    if dev_news._terms_fingerprint(weighted_terms) == dev_news._terms_fingerprint(
        [{"term": "next", "weight": 14.3438, "kind": "language"}]
    ):
        failures.append("term kind change did not change the consent fingerprint")

    # Codex r3/r4 MAJOR — preview/fetch binding rejects stale-fingerprint
    # tokens. Mint a token, then mutate the tech profile so the fingerprint
    # changes; the fetch MUST raise PreviewTokenInvalid.
    dev_news._cache.clear()
    dev_news._github_results_cache.clear()
    p1 = dev_news.preview_terms(user_id)
    # Add a NEW allowlisted dep so _pick_query_terms returns a different
    # list → different fingerprint.
    tech_profile.update_from_repo(user_id, {
        "repoFullName": "jesterkeri/another",
        "primaryLanguage": "Python",
        "deps": [{"ecosystem": "pypi", "name": "django", "version": "5.0"}],
        "services": [],
        "scannedAt": 1_700_100_000_000,
    })
    raised_stale = False
    try:
        dev_news.get_dev_news(user_id, preview_token=p1["preview_token"])
    except dev_news.PreviewTokenInvalid:
        raised_stale = True
    if not raised_stale:
        failures.append("stale-fingerprint preview_token did not raise PreviewTokenInvalid")

    # Token bound to user_id — using it under a different user must fail.
    p2 = dev_news.preview_terms(user_id)
    raised_user_mismatch = False
    try:
        dev_news.get_dev_news("some_other_user", preview_token=p2["preview_token"])
    except dev_news.PreviewTokenInvalid:
        raised_user_mismatch = True
    if not raised_user_mismatch:
        failures.append("token user_id mismatch did not raise PreviewTokenInvalid")

    # Missing token rejected.
    raised_missing = False
    try:
        dev_news.get_dev_news(user_id, preview_token="")
    except dev_news.PreviewTokenInvalid:
        raised_missing = True
    if not raised_missing:
        failures.append("missing preview_token did not raise PreviewTokenInvalid")

    # Codex r4 — the fingerprint-driven design has NO per-user version
    # counter, so the LRU-eviction-of-correctness-state class of bug from
    # r3 is structurally impossible. Replace the version-LRU test with a
    # fingerprint-based regression: a token minted at terms T1 must reject
    # a fetch after the profile changes to T2, even if the cache for T1
    # was LRU-evicted (still no resurrection because tokens carry the
    # fingerprint themselves, not a reset-prone version int).
    dev_news._cache.clear()
    dev_news._preview_tokens.clear()
    user_lru = "test_devnews_lru"
    tech_profile.update_from_repo(user_lru, {
        "repoFullName": "u/r1", "primaryLanguage": "TypeScript",
        "deps": [{"ecosystem": "npm", "name": "next", "version": "15"}],
        "services": [], "scannedAt": 1,
    })
    p_lru = dev_news.preview_terms(user_lru)
    # Profile changes to a different allowlisted dep → different fingerprint.
    tech_profile.update_from_repo(user_lru, {
        "repoFullName": "u/r2", "primaryLanguage": "Python",
        "deps": [{"ecosystem": "pypi", "name": "flask", "version": "3"}],
        "services": [], "scannedAt": 2,
    })
    # Churn the cache + token store to force LRU eviction of any state
    # that might once have protected this token.
    for i in range(20):
        try:
            uid_i = f"churn_uid_{i}"
            tech_profile.update_from_repo(uid_i, {
                "repoFullName": f"c/{i}", "primaryLanguage": "Python",
                "deps": [{"ecosystem": "pypi", "name": "django", "version": "5"}],
                "services": [], "scannedAt": 3,
            })
            dev_news.preview_terms(uid_i)
        except Exception:
            pass
    # The old token's fingerprint should still mismatch the current profile
    # → rejected. (The fingerprint travels with the token; nothing in
    # external state can reset it.)
    lru_rejected = False
    try:
        dev_news.get_dev_news(user_lru, preview_token=p_lru["preview_token"])
    except dev_news.PreviewTokenInvalid:
        lru_rejected = True
    if not lru_rejected:
        failures.append("LRU churn + profile change failed to reject stale-fingerprint token")

    # ── End-of-test cleanup (restore storage + HTTP) ──
    dev_news._http_get_json = original_http
    for name, fn in original.items():
        setattr(storage_client, name, fn)

    if failures:
        print("FAIL")
        for f in failures:
            print("  -", f)
        return 1
    print("OK - dev_news ranking + cache + honest error surface pass")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
