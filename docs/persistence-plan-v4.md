# Buddies Persistence — Plan v4 ✅ LOCKED

**Status:** v4 — **implementation-ready, post-hackathon Phase 1.** Codex round 4 verdict: "Ship Phase 1 as designed" (no CRITICAL/MAJOR/MINOR, one NIT applied). 4 rounds of co-design + adversarial review. Gated on funding a fast 0G model (Qwen3 or gpt-oss-120b) and the §14 SDK smoke-test results.

## Changelog v3 → v4 (Codex r3 applied)

| r3 item | v4 fix |
|---|---|
| **MAJOR** Remote tombstone failure can still allow resurrection after local loss | §10: DELETE returns *"removed from active memory"* after the LOCAL tombstone; a separate **encrypted `~/.buddies/pending_tombstones.ndjson` queue** (Codex-K) drives remote tombstone creation with boot+timer retry. "Globally protected from rebuild" is only true once a remote tombstone OR a confirmed hard delete is durable. |
| **MINOR** Tombstone path inconsistent | §6.3 / §10 / §14: standardized everywhere on `forgotten/<userId>/<session_id>.json`. |
| **MINOR** INDEX_REBUILT watermark too complex | §6.4: simplified — **tombstones always override SESSION_WRITTEN regardless of ts**; latest event by ts only matters within non-tombstoned sessions. `watermark_ts` kept as a diagnostic field, not part of the fold rule. |
| **MINOR** Carry-forward backfill unbounded | §9.1: at most **one** on-the-fly `carry_forward_brief` generation per START for schema<2 sessions; the rest use structural fallback + queued background backfill. Protects the §13 ≤10s gate. |
| **Codex-L** UX copy constraint for append-only START | §8: placeholder phrasing is "Memory sync started…" (short + obviously provisional); final standup reads as the natural completion ("Standup synced from the last week…") — **never apologizes for the placeholder**. |

Round 1+2 fixes retained (lifecycle contract §2, YAML front matter §3, encrypted pending log §5, envelope encryption §4, NDJSON local-authoritative journal + remote snapshots §6, Chief carry-forward cached at END §9.1, split-latency START §8, sidecar §4.4, smoke test §14, expanded redactor §11, decrypt-failure notice §12).

## Changelog v2 → v3

| Codex r2 item | v3 fix |
|---|---|
| Codex-G + MAJOR remote-append underspecified | §6 reworked: **local journal is authoritative**, 0G hosts periodic encrypted snapshots. No "remote append." |
| Codex-H + CRITICAL rebuild resurrects forgotten sessions | §6.3 + §10 + §12: **durable tombstones outside the rebuildable scan** — local `~/.buddies/tombstones.ndjson` + per-session `forgotten/<session_id>.json` on 0G. Rebuild folds tombstones FIRST; never resurrects. |
| Codex-I + MAJOR placeholder replace not supported by channel | §8: switched from "replace" to **append-only** — placeholder stays in history; the real Buddy standup posts as a new message. Matches `backend/channel.py:16-30` immutable IDs. |
| Codex-J + MINOR cache Chief brief at END | §9.1: Chief carry-forward brief is generated as the **last step of END** and stored in `carry_forward_brief` in the YAML front matter. START stitches the last 1-3 cached briefs instead of regenerating. Cuts 1 LLM call per START. |
| MAJOR pending logs plaintext at rest | §5: pending log is **encrypted at rest** (per-line with the same local root key); only in-memory plaintext. |
| MAJOR SaaS day-1 wallet-key story | §4 + §16: `~/.buddies/key.bin` is **labelled local/dev only**. SaaS launch is **gated on wallet-derived or client-held** keys. |
| MINOR redactor pattern gaps | §11 expanded: GitHub PAT, AWS, JWT, HF, Anthropic, npm, Slack, Google, OpenAI sk-proj-, more. |
| MINOR decrypt failure should surface | §12: emits a non-blocking System/Buddy line ("One prior session could not be read, using the rest.") instead of silent skip. |

Round-1 fixes from v1 → v2 retained (lifecycle contract §2, YAML front matter §3, NDJSON event types §6, pending log §5, encryption §4, Chief brief §9.1, split latency §8/§13, sidecar §4, smoke test §14).

---

## 0. Goal
Give each agent durable, encrypted, per-session memory backed by 0G Storage so the standup and ongoing conversation reference real prior context — open items, decisions, per-agent work — without prompt bloat, persona bleed, or breakable delete promises, and so a "forget this session" click really removes it from active memory.

## 1. Locked decisions (unchanged)
1. Storage = **0G Storage** (durable snapshot target; Phase 1 may shim with local FS during dev).
2. Granularity = **one Markdown file per session** with YAML front matter (§3).
3. Read window = **last 7 days, time-based, rolling**.
4. Delete = **user-driven**, with honest UX language (§4 / §10) that matches whatever the SDK smoke test (§14) finds.
5. Persistence is **gated on a fast model funded**.

## 2. Session identity — lifecycle contract (CRITICAL r1.1)

Frontend `notifyBackend('start' | 'end')` payload:
```json
{
  "event": "start" | "end",
  "session_id": "<frontend activeSessionId>",
  "user_id":   "<localStorage buddies-entity-id; later wallet address>",
  "started_at": <epoch ms>,
  "ended_at":   <epoch ms | null>
}
```
Backend keeps an in-memory map `session_id → (user_id, started_at, channel_msgs[], chat_msgs[])` so END writes the right session's data to the right user's namespace.

## 3. Data model — YAML front matter + Markdown body

Path on 0G Storage (logical): `sessions/<userId>/session-<session_id>.md` (the actual storage key is whatever the SDK uses; mapping in §6).

```markdown
---
schema_version: 2
session_id: <string>
user_id:    <string>
started_at: <ms>
ended_at:   <ms>
duration_min: 36
agents_seen: [Chief, Hawk, Radar, Bounty Hunter, Buddy]
hash_prev: <previous session's content hash or null>
user_focus: "vault contract audit, then SDK migration"
open_items:
  Chief:  ["SDK migration scoping next session"]
  Hawk:   ["review fix for reentrancy in withdraw()"]
  Radar:  ["watch CVE-2026-XXXX in libZ"]
  Bounty_Hunter: []
  Buddy:  ["nudge break after 90min next session"]
carry_forward_brief: |
  Last session you focused on vault contract audit, then SDK migration scoping.
  Open across the team: Hawk has a reentrancy fix pending review; Radar is
  watching CVE-2026-XXXX; Bounty Hunter shortlisted XPRIZE. Cross-agent
  decisions: Chief promoted the vault audit to P0, SDK migration to P1.
---

## Decisions (cross-agent)
- Chief promoted vault audit to P0; SDK migration to P1.

## Per-agent contributions
### Chief
- ...
### Hawk
- ...
### Radar
- ...
### Bounty Hunter
- ...
### Buddy
- ...

## Chat tail (redacted, last 20 turns)
> YOU: review my solidity contract
> BUDDY: [voice-relay] Hawk found a critical reentrancy...

## War-room tail (last 30 events)
> CHIEF → TEAM: ...
```

YAML is the machine contract; Markdown body is for raw recall when an agent is explicitly asked. `carry_forward_brief` is cached here (Codex-J) so START doesn't pay for a Chief LLM call.

## 4. Encryption + storage layer (CRITICAL r1.2 + MAJOR r2 SaaS posture)

### 4.1 Envelope encryption (Phase 1, dev/single-user)
- AES-256-GCM, per-session random data key.
- Data key wrapped by a **user root key**, currently `~/.buddies/key.bin`.
- **`key.bin` is explicitly LOCAL DEV ONLY** — it lives on Joshua's laptop. SaaS posture is laid out in §4.3.
- Storage providers see only ciphertext for `.md` files, the `index.ndjson` snapshots, the `forgotten/*.json` tombstones, and the pending log on disk.

### 4.2 Honest UX language for delete (§10):
> "Removed from your active memory. The encrypted ciphertext may persist on storage providers until garbage collection, but it's unreadable without your key — which we never see and which you can rotate from Settings."
The SDK smoke test (§14) confirms whether 0G Storage delete is hard or unpin/GC; final wording aligns with what's actually true.

### 4.3 SaaS launch gate (Codex r2 MAJOR — SaaS encryption story)
- **`key.bin` is NOT shippable for SaaS**: a hosted backend holds the key → server can read user data → "we never see your data" claim fails.
- **SaaS launch is gated on one of**:
  (a) **Wallet-derived key**: user signs a deterministic message at login → derived key never leaves the browser. Backend stores + serves ciphertext only.
  (b) **Client-held key**: passphrase + KDF; same shape, no wallet dependency.
- Phase 2 build. Phase 1 single-user dev ships with `key.bin` for Joshua's own laptop only.

### 4.4 Long-lived Node sidecar (Codex-F, retained)
Primary 0G Storage SDK is JS (`@0glabs/0g-storage-client`). Run a tiny localhost daemon on `:3007`:
- `POST   /put { ciphertext_b64, content_type }` → `{ root_hash }`
- `GET    /get/:root_hash` → `{ ciphertext_b64 }`
- `DELETE /delete-or-unpin/:root_hash` → `{ status: "deleted" | "unpinned" }`
- `HEAD   /head/:root_hash` → `200 | 404`
- `GET    /list?prefix=sessions/<userId>/` → `[{ key, root_hash, size, ts }]`

Python `backend/memory.py` calls these over HTTP. No subprocess startup cost.

## 5. Local pending event log — encrypted at rest (Codex-B + MAJOR r2 pending plaintext)

During an active session, every channel publish + chat message is **appended in real time** to `~/.buddies/pending/<session_id>.ndjson`.

**Encryption at rest (MAJOR r2 fix):**
- File-level: data key derived from the local root key; the on-disk file is ciphertext.
- Append model: each new line is JSON-encoded → encrypted with a fresh nonce → base64 → written as one line. Reads decrypt line-by-line; corrupted lines are skipped + logged.
- Plaintext only ever lives in process memory.

On END (sequence — Codex r2 §5 question "encrypt-then-upload vs upload-then-encrypt"):
1. Frontend POST `/session-event end` → backend **returns 202 immediately**.
2. Background:
   a. Read + decrypt pending log into memory.
   b. Fast-model **JSON-mode summarizer** → contributions + open_items + user_focus + decisions blocks. Retry once on malformed output; then fall back to structural template.
   c. Render Markdown body with front matter (§3).
   d. **Generate `carry_forward_brief`** as a final fast call (Codex-J) → embed in front matter.
   e. **Redact** tails (§11).
   f. **Encrypt** the full .md (§4.1).
   g. Sidecar `PUT /put` → `root_hash`.
   h. Append `SESSION_WRITTEN` event to **local** `~/.buddies/index.ndjson` (§6.1) — this is the authoritative write.
   i. (Periodic — not per-session) snapshot the local journal to 0G Storage (§6.2).
   j. On full success: delete the pending log.
3. **Failure**: leave the pending log intact; retry on next backend boot + a 5-minute timer. The session is never lost.

Always encrypt before upload — even a transient ciphertext on 0G is safer than racing the encrypt step against an upload retry.

## 6. Index — local authoritative journal + encrypted 0G snapshots (Codex-G + CRITICAL r2 + MAJOR r2 append)

### 6.1 Local authoritative journal
Path: `~/.buddies/index.ndjson` — append-only, **encrypted at rest** like the pending log.

Event types:
```
{ ts, kind: "SESSION_WRITTEN",   session_id, root_hash, started_at, ended_at, schema_version }
{ ts, kind: "SESSION_FORGOTTEN", session_id, root_hash }
{ ts, kind: "INDEX_REBUILT",     from_count, to_count, watermark_ts }
```
Folding rule: per `session_id`, take the LATEST event by `ts`. Forgotten is terminal. (See §6.3 for tombstones, which sit OUTSIDE this rule.)

### 6.2 Encrypted 0G snapshot (durable backup, future cross-device sync)
On a timer (e.g. on END + every 10 minutes if changed): encrypt the current local journal and PUT it to a known path on 0G Storage. Store the resulting root_hash in `~/.buddies/index_remote.json` (one line, last known good remote pointer).

This sidesteps the "append on content-addressed storage" problem entirely: every snapshot is a new content-addressed object; the local journal is what we actually append to.

### 6.3 Durable tombstones (CRITICAL r2 + r3 MINOR path standardize)
A tombstone is an out-of-band marker that survives index rebuild. Two layers:

- **Local tombstone journal**: `~/.buddies/tombstones.ndjson` — append-only encrypted; one `{ session_id, root_hash, forgotten_at }` per line. NEVER rebuildable from object listings.
- **Remote tombstone marker** (defensive, durable across device reinstall): `forgotten/<userId>/<session_id>.json` on 0G Storage (encrypted). Standardized path used everywhere (§10, §14).

The remote marker is created via the **pending tombstone queue** (§10 + Codex-K) — never fire-and-forget — so a transient sidecar/network failure during DELETE does not silently break the resurrection guarantee.

**Rebuild semantics (CRITICAL fix, simplified per r3 MINOR):**
```
rebuild_index(user_id):
  candidates   = sidecar.list(prefix="sessions/<user_id>/")
  tombs_local  = read(~/.buddies/tombstones.ndjson)
  tombs_remote = sidecar.list(prefix="forgotten/<user_id>/")
  forbidden    = {t.session_id for t in tombs_local ∪ tombs_remote}
  fresh_journal = []
  for obj in candidates:
    sid = parse_session_id_from(obj)
    if sid in forbidden: skip      # tombstones ALWAYS WIN, no timestamp logic needed
    fresh_journal.append(SESSION_WRITTEN event reconstructed)
  fresh_journal.append(INDEX_REBUILT event { watermark_ts: now })
  write atomically
```

Invariant (simpler than v3): **tombstones override every SESSION_WRITTEN regardless of timestamp.** Latest-event-by-ts only matters within the set of non-tombstoned sessions.

### 6.4 INDEX_REBUILT
Carries `watermark_ts` as a diagnostic field only. Folding rule:
1. Build the tombstone set from `tombs_local ∪ tombs_remote`.
2. For each `session_id` not in the tombstone set, take the latest event by ts.
A SESSION_FORGOTTEN at ts T blocks resurrection of any SESSION_WRITTEN for the same session_id (any ts), because the tombstone set covers it. No corner cases.

## 7. Write path — END (full sequence)
See §5 step 2. Key invariants:
- 202 returned immediately; UX never blocks on the background.
- Pending log is the write-ahead log; only deleted after every step succeeds.
- Encrypt before upload; only ciphertext touches the network.
- `SESSION_WRITTEN` lands in the LOCAL journal first; the 0G snapshot is on a separate timer.

## 8. Read path — START (append-only handoff, Codex-I)

**Replaces v2's "replace placeholder" — append-only matches channel semantics in `backend/channel.py:16-30`.**

Stage 1 — within **≤ 3s** (acceptance gate):
- Frontend POST `/session-event start`.
- Backend reads local journal, filters `ended_at >= now - 7d`, applies tombstones (§6.3).
- If empty window → templated honest-roster standup (current `_STANDUP_REPORTS`). Done.
- Otherwise → publish a Buddy line: *"Memory sync started…"* (short, obviously provisional; Codex-L). Its own immutable channel message that stays in history.

Stage 2 — within **≤ 10s** (acceptance gate):
- Parallel: sidecar GETs of the last 1–3 .md files → decrypt → parse YAML front matter.
- Stitch the cached `carry_forward_brief`s (§9.1) — no Chief LLM call.
- 4 parallel specialist standup calls (each on its own slice; §9.2) + 1 Buddy summary call.
- Publish all 5 channel messages (Chief/Hawk/Radar/Bounty Hunter → Team; Buddy → User). The placeholder stays as a prior message; the real Buddy summary appends as a new one — **phrased as the natural completion**, never as an apology for the placeholder: *"Standup synced from the last week: …"* (Codex-L UX constraint).
- If decrypt of any file fails: publish a **System/Buddy notice** (MINOR r2): *"One prior session couldn't be read; using the rest."* Non-blocking.

## 9. Per-agent slicing — Chief brief cached at END (Codex-J)

### 9.1 carry_forward_brief — cached at END, not regenerated at START
Generated as the final step of END (one fast LLM call, ~2s on fast model). Stored in YAML front matter (§3). START stitches the last 1–3 sessions' cached briefs — saves an LLM call and shaves seconds off Stage 2.

**Bounded backfill on schema migration (r3 MINOR fix):** sessions with `schema_version < 2` (no `carry_forward_brief`) trigger:
- At most **ONE** on-the-fly generation per START (the newest schema<2 in the window). Protects the §13 ≤10s gate.
- The remaining schema<2 sessions in the window contribute only their `user_focus` + `open_items` as a structural fallback (no LLM call).
- A `BACKFILL_QUEUED` task is enqueued for the others; a background worker generates the missing briefs and writes back the .md files (via a normal write path with a new content hash; the index gets a new SESSION_WRITTEN superseding the prior one).

### 9.2 Per-specialist standup prompt context = ONLY:
- The stitched `carry_forward_brief` lines from the last 1–3 sessions.
- The agent's own `### <Agent>` section from those sessions.
- `open_items` lines tagged to that agent.
- `user_focus` from the most recent session.

NEVER:
- Another specialist's `### Y` section.
- Raw chat/war-room tails (reserved for explicit recall).
- More than 3 sessions of history (token cap < 1500).

### 9.3 Buddy's summary prompt
- The 4 specialist standup lines + stitched carry-forward + `user_focus`.
- Persona-guard suffix already in Buddy's prompt: "Speak as yourself. Do not adopt another agent's tone or persona."

## 10. Delete path — local-first, remote retry queue (Codex-K + MAJOR r3)

UI: HISTORY ✕ → `DELETE /api/sessions/<session_id>`. Backend, in order:

**Local-authoritative phase (synchronous, must succeed before return):**
1. Look up the most recent SESSION_WRITTEN for this session_id in the local journal → `root_hash`.
2. Append `SESSION_FORGOTTEN` to the local journal.
3. Append a `{ session_id, root_hash, forgotten_at }` line to `~/.buddies/tombstones.ndjson`.
4. Append a job to `~/.buddies/pending_tombstones.ndjson` (encrypted, same shape as the pending session log): `{ session_id, root_hash, queued_at, attempts: 0 }`.
5. **Return success to the frontend** with the local-only language:
   > *"Removed from your active memory. Encrypted ciphertext may persist on storage providers until garbage collection; it's unreadable without your key. Full takedown queued."*

**Remote-protected phase (background, retried until durable):**
6. Worker loop drains `pending_tombstones.ndjson`. Per entry:
   a. Sidecar `DELETE /delete-or-unpin/:root_hash` — if the response is `{status:"deleted"}` (hard delete), the remote tombstone is not strictly required, but we still write it as audit trail.
   b. Sidecar `PUT /put` of an encrypted tombstone marker to `forgotten/<userId>/<session_id>.json`.
   c. On both success → remove the entry from `pending_tombstones.ndjson`; the session is now **globally protected from rebuild** even after local-loss + reinstall.
   d. On failure → exponential backoff, retry on next backend boot + 5-min timer.

The plan no longer claims "globally forgotten" until step 6c lands. UI can optionally surface the queued state as a tiny inline badge ("⏳ takedown queued") on items still in `pending_tombstones.ndjson`; deferred to Phase 1.5 polish.

**Why this matters:** without the retry queue, a sidecar/network blip during DELETE plus a later local-loss event (laptop wipe) would allow a forgotten session to resurrect from object listing. With the queue, the worst case is "audit trail incomplete for a while." **Once the queue drains, forgotten data cannot reappear after rebuild** (r4 NIT — exact wording).

## 11. Secret redaction on tails (MINOR r1.8 + r2 patterns)

Patterns redacted before writing chat / war-room tails:
- Wallet/contract addresses: `0x[a-fA-F0-9]{40,}`
- 0G API tokens: `app-sk-[A-Za-z0-9_-]{20,}`
- OpenAI keys: `sk-[A-Za-z0-9_-]{20,}`, `sk-proj-[A-Za-z0-9_-]{20,}`, `sk-ant-[A-Za-z0-9_-]{20,}` (Anthropic)
- GitHub: `ghp_[A-Za-z0-9]{36,}`, `github_pat_[A-Za-z0-9_]{20,}`
- AWS: `AKIA[0-9A-Z]{16}`, `ASIA[0-9A-Z]{16}`, plus secret-pair line proximity ("aws_secret_access_key")
- HuggingFace: `hf_[A-Za-z0-9]{20,}`
- npm: `npm_[A-Za-z0-9]{30,}`
- Slack: `xox[abps]-[A-Za-z0-9-]+`
- Google: `AIza[0-9A-Za-z_-]{30,}`
- JWT: `eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+`
- Private key blocks: `-----BEGIN [A-Z ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+PRIVATE KEY-----`

Replaced with `[redacted:<type>]`. Code blocks pasted intentionally are not redacted by default but flagged so a Phase-2 user setting (`"redact pasted code"`) is a one-line toggle.

## 12. Failure modes (concrete)

| Failure | Handled by |
|---|---|
| 0G Storage unreachable on END | Pending log left intact + retry on boot/timer. |
| Local journal unreadable on START | Rebuild via `sidecar.list(prefix=sessions/<userId>/)` — but FOLD TOMBSTONES FIRST (§6.3) so forgotten sessions cannot resurrect. Append `INDEX_REBUILT` event with watermark. |
| 1 of N file fetches fails | Skip; emit Buddy/System note (MINOR r2 fix): "One prior session couldn't be read; using the rest." Standup still runs. |
| Summarizer LLM returns malformed JSON | One retry; then structural template fallback. .md still gets written. |
| Sidecar daemon dead | Memory ops 503; frontend shows "memory layer offline; agents will work without prior-session context." Chat unaffected. |
| Wrong session_id on END | Reject; log; don't write. |
| Decrypt failure on one file | Skip + Buddy notice (above). |
| Backend crash mid-encrypt | Pending log intact → next boot rebuilds + retries. |
| Two concurrent ENDs for the same session_id | Idempotent on session_id; second call no-ops if `SESSION_WRITTEN` already exists. |

## 13. Concrete cost/latency gates (MINOR r1.10)

Accept gates:
- Session `.md` after compaction: **≤ 40 KB** (ciphertext ≤ ~55 KB).
- START Stage 1 (placeholder visible): **≤ 3s p95**.
- START Stage 2 (full real standup posted): **≤ 10s p95** (4 parallel fast calls + sidecar fetches for up to 7 files).
- END returns 202: **≤ 500ms p95** (background does the rest).
- DELETE returns: **≤ 1s p95**.
- 0G Storage cost per session: target **< $0.001**.
- LLM cost per START on fast model: target **< $0.01**.

If any gate fails after the SDK smoke test (§14), narrow the read window (e.g. just 1 session) or precompute more at END.

## 14. SDK smoke test (Phase 1 step 1) — round-2 §6 review-completeness

Must answer:
1. **Prefix listing**: does `sessions/<userId>/` AND `forgotten/<userId>/` listing work cleanly (standardized r3 MINOR)? Pagination behavior?
2. **Delete vs unpin** semantics → final UX wording (§4.2 / §10).
3. **Latency**: round-trip for write (50KB ciphertext), read (50KB), list (50 entries).
4. **Cost**: 100 write+read+delete cycles → per-session + per-month-of-use.
5. **Concurrency**: two concurrent writes from one user — clobber risk?
6. **CAS / object versioning** primitive? (Defense-in-depth.)
7. **Object metadata** support? (User-defined tags for `session_id`, `schema_version`.)
8. **Max object size + count limits**, if any.
9. **Authentication** model — per-call signature or session token? Cost of that.

Output: one-page report → unblock Phase 1 steps 2-9.

## 15. Phase 1 — the 60% that delivers headline value (Codex cut-line)

| # | Step | Effort | Acceptance |
|---|---|---|---|
| 1 | **SDK smoke test (§14)** | half-day | one-page report; gates everything below |
| 2 | **Lifecycle contract change (§2)** | 1h | backend logs show correct session_id end-to-end |
| 3 | **Encrypted local pending log (§5)** | 2h | kill -9 mid-session → next boot replays cleanly |
| 4 | **Node sidecar + envelope encryption (§4)** | half-day | round-trip 50KB ciphertext through PUT/GET/DELETE/list |
| 5 | **`backend/memory.py`** — write/read/delete + local NDJSON journal + tombstones + **pending tombstone retry queue** (§10) + rebuild (§6.3) | half-day | unit tests: write→read; delete→rebuild→no resurrect; rebuild from empty journal honors tombstones; pending tombstone retried after sidecar failure |
| 6 | **Session-end summarizer + carry-forward brief cached (§5/§9.1)** | 1h | two consecutive sessions → second's standup uses first's cached brief |
| 7 | **START two-stage append-only standup (§8) + System/Buddy notice on decrypt failure** | 1h | <3s placeholder, <10s full; corrupted file → graceful notice |
| 8 | **DELETE endpoint** + wire `deleteSession()` (`hooks.ts:244`) | 30 min | delete → rebuild → confirmed gone |
| 9 | **Codex round 3** ([[feedback-codex-review-pattern]]) | iteration |

**Total: ~2 days post-hackathon, gated on a fast 0G model funded.**

## 16. Phase 2 (NOT in the 60%)
- **Wallet-derived / client-held encryption keys** — SaaS launch gate (§4.3).
- Multi-user partitioning + per-tenant key isolation.
- Vector embeddings of session summaries for semantic recall.
- `@Chief recap last week` power feature (data model supports it; new UI flow).
- Periodic journal compaction.
- "Redact pasted code blocks" user setting.
- Cross-device sync conflict resolution.
- INDEX_REBUILT consensus across devices.

## 17. Acceptance criteria (revised)
- Two consecutive sessions: second's standup references real artifacts from the first (open items, decisions, contributions) via stitched cached briefs + per-agent slices.
- Deleting a session removes it from the next standup's context AND ciphertext is deleted-or-unpinned per honest UX wording.
- **Delete + rebuild test (CRITICAL r2 contract)**: delete session S; wait for `pending_tombstones.ndjson` to drain (remote tombstone written); wipe local journal AND local tombstones; rebuild from object listing → S MUST NOT resurrect (remote tombstone covers it).
- **Pending tombstone retry test**: delete session S with sidecar offline → DELETE returns success with queued language; bring sidecar online → background worker drains the queue and writes the remote tombstone.
- Empty 7-day window → templated honest-roster standup, zero LLM cost.
- Stage 1 latency ≤ 3s p95; Stage 2 ≤ 10s p95.
- END click never loses a session (kill -9 test passes).
- Pending log on disk is encrypted (cannot read raw chat from a stolen disk).
- No agent's standup references another agent's first-person history.
- One unreadable session triggers a non-blocking notice, not silent data loss.
- Codex round 3 declares ship-ready, or one more iteration.

## 18. Remaining open questions for round 3 (small)
- Should the **carry_forward_brief** be regenerated if the user manually edits an `open_items` entry post-hoc? (Probably yes; mark as v.next.)
- Should the remote tombstone `forgotten/<session_id>.json` itself ever be deleted, or is it permanent ledger? (Permanent feels right — even after the user wipes everything, the act of forgetting is part of the audit trail. Cost is tiny.)
- Multi-device Phase 2: when local journals diverge, what wins? (LWW per session_id by ts is the simple answer; defer.)
