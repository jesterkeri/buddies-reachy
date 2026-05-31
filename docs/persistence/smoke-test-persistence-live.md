# Live persistence smoke test (P1.2–P1.8, end-to-end through the app)

This exercises the whole memory layer in the running app: session START standup,
the encrypted write-ahead log, session END → encrypted `.md` write, the 7-day
read window, user-driven delete = true forget, and crash recovery.

> This is the **integration** smoke test (the app + sidecar + journal working
> together). It is separate from `smoke-test-p1.1.md`, which probes the real 0G
> Storage SDK in your terminal. Here the sidecar runs the **local-fs** backend,
> so no 0G key is needed for persistence. (0G is only used for *chat* replies.)

## 0. What's running

Three processes (Claude has these up in the background):

| Process  | Port        | Command                                                   |
|----------|-------------|-----------------------------------------------------------|
| Sidecar  | 3007        | `cd sidecar && STORAGE_BACKEND=local node server.mjs`     |
| Backend  | 3000 + 3001 | `.venv/Scripts/python.exe -X utf8 backend/api.py`         |
| Frontend | 5173        | `cd frontend && npm run dev`                              |

All paths default to `~/.buddies/` (`C:\Users\hr\.buddies`):
- `key.bin` — AES-256 root key (LOCAL DEV ONLY)
- `pending/<session_id>.ndjson` — encrypted write-ahead log (one per live session)
- `index/<user_id>.ndjson` — encrypted journal (SESSION_WRITTEN / SESSION_FORGOTTEN)
- `tombstones/<user_id>.ndjson`, `pending_tombstones/<user_id>.ndjson`
- `storage/blobs/<hash>` + `storage/meta/<hash>.json` — the sidecar's content-addressed store

**Open the app:** http://localhost:5173

**The inspector** (decrypts + dumps real state — read-only). Run from the repo root:
```
.venv/Scripts/python.exe -X utf8 backend/inspect_memory.py            # all users
.venv/Scripts/python.exe -X utf8 backend/inspect_memory.py <user_id>  # one user
```
Your `user_id` is the browser's `buddies-entity-id` (DevTools → Application →
Local Storage → http://localhost:5173). You usually don't need it — the inspector
lists every user automatically.

> Chat caveat: replies come from 0G. On GLM-5 a reply takes ~29s; if `.env` is
> unfunded, chat returns "(agent unavailable…)". **Persistence works either way** —
> the standup + the user's typed turn + war-room events are all logged regardless.

---

## Step 1 — START: the standup appears

1. In the app, click **START SESSION** (header).
2. **Expect** in chat: Buddy greets you ("Morning Joshua! Whole squad's online…").
   In the war-room (0G LEDGER / war-room timeline): Chief, Hawk, Radar, Bounty
   Hunter each post a one-line standup.
3. This is the **templated** roster (flag is OFF — the default). No LLM call fired,
   so it's instant.

**Verify the write-ahead log started:**
```
.venv/Scripts/python.exe -X utf8 backend/inspect_memory.py
```
**Expect:** `active pending logs (unfinalized sessions): ['sess-…']` with a count
of events (lifecycle + the 5 standup `channel` events).

---

## Step 2 — Chat: the log grows, and it's encrypted

1. Send a message, e.g. **"@Hawk review this contract for reentrancy"**.
   (Reply may take ~29s on GLM, or be "unavailable" if unfunded — fine either way.)
2. Re-run the inspector → the active pending log's event count should **increase**
   (`chat_user`, the specialist's `channel` post, `chat_reply`).

**Encryption-at-rest spot check** (PowerShell) — the log is unreadable ciphertext:
```
Get-Content "$env:USERPROFILE\.buddies\pending\<session_id>.ndjson" -TotalCount 2
```
**Expect:** base64 gibberish, one line per event. No readable message text.

---

## Step 3 — END: the encrypted .md is written, pending log cleared

1. Click **END SESSION** in the header.
2. The backend finalizes **in the background** (so a slow summary never blocks the
   UI). Give it a moment (instant when flag OFF; ~60s if you later turn the flag ON
   on GLM).
3. Re-run the inspector:
```
.venv/Scripts/python.exe -X utf8 backend/inspect_memory.py
```
**Expect:**
- `active pending logs … : (none)` — the write-ahead log was deleted on success.
- A `=== USER <id> ===` block with `7-day window: 1 live session(s)` showing
  `agents`, `topics`, `brief`, and a `summary` line — all decrypted from storage.

**Verify the blob is ciphertext but the logical key is visible** (PowerShell):
```
Get-ChildItem "$env:USERPROFILE\.buddies\storage\meta" | Select-Object -First 1 | Get-Content
Get-ChildItem "$env:USERPROFILE\.buddies\storage\blobs" | Select-Object -First 1 | Get-Content -TotalCount 1
```
**Expect:** the meta JSON shows `logical_key: "sessions/<uid>/<sid>.md"` (keys are
not secret — they namespace the user); the blob itself is unreadable ciphertext.

> Empty-session check (optional): START then immediately END without chatting.
> The inspector should show **no new** window entry — empty sessions are skipped
> so they don't pollute the 7-day window. The pending log is still cleared.

---

## Step 4 — START again: memory-aware standup (flag ON)

This shows the real payoff: the next standup recalls the last session. It needs
the flag on. Because the carry-forward brief was **cached** at END, START needs no
LLM call — it's instant even on GLM.

1. Stop the backend (Claude does this), then restart it with the flag:
   ```
   $env:BUDDIES_REAL_STANDUP = "1"
   .venv/Scripts/python.exe -X utf8 backend/api.py
   ```
2. In the app, click **START SESSION** again.
3. **Expect:** first a Buddy line "Memory sync started — catching up…", then a
   standup where **Chief references last time** ("caught up on our history. Last
   time: …") and Buddy says "Welcome back, Joshua! (1 session in the last 7 days.)".

> With the flag ON *and* a funded fast model, END would also produce an
> LLM-written summary + brief instead of the deterministic one. On GLM that END
> call is ~30s (runs in the background, doesn't block the UI). The deterministic
> path (flag OFF) is the demo default.

---

## Step 5 — DELETE: true forget

1. In the app's **HISTORY** dropdown, click the ✕ on the session you just created.
   (You cannot delete the *active* session — end it first.)
2. The frontend fires `DELETE /api/sessions/<id>?user_id=<uid>`; the backend writes
   a tombstone, queues + drains the remote takedown.
3. Re-run the inspector:
```
.venv/Scripts/python.exe -X utf8 backend/inspect_memory.py
```
**Expect:**
- `tombstoned (forgotten) sessions: ['sess-…']` now lists it.
- `7-day window: 0 live session(s)` — it's gone from recall.

**Verify the remote tombstone + blob removal** (PowerShell):
```
Get-ChildItem "$env:USERPROFILE\.buddies\storage\meta" | Get-Content | Select-String "forgotten/"
```
**Expect:** a `forgotten/<uid>/<sid>.json` logical key exists; the original
`sessions/<uid>/<sid>.md` blob has been deleted from the store.

**No-resurrect check (the core invariant):** even if the local journal is wiped,
a rebuild from the object listing must NOT bring the session back. The tombstone
always wins. (This is asserted in the unit-level test; here it's enough that the
deleted session stays out of the window.)

---

## Step 6 — Crash recovery (optional, the robustness beat)

1. Click **START SESSION**, send one message, then **kill the backend hard**
   (Ctrl-C / Stop-Process) WITHOUT clicking END. The pending log survives on disk.
2. Confirm the orphan is on disk:
   ```
   .venv/Scripts/python.exe -X utf8 backend/inspect_memory.py
   ```
   **Expect:** `active pending logs … : ['sess-…']` (the survivor).
3. Restart the backend. On startup `recover_orphans()` finalizes it.
   **Expect** in the backend log: `[memory] recovering orphan session sid=…`, and
   the inspector now shows it in the 7-day window with the pending log cleared.

---

## Pass criteria

- [ ] START publishes the standup (templated when flag OFF).
- [ ] Chatting grows the encrypted pending log; raw lines are unreadable.
- [ ] END writes a decryptable `.md` to storage and deletes the pending log.
- [ ] Empty session writes nothing to the window.
- [ ] Flag ON → standup recalls the prior session (Chief "Last time: …").
- [ ] DELETE removes the session from the window + writes a `forgotten/` tombstone.
- [ ] Killed-mid-session log is finalized on the next boot.

Anything that fails here goes straight into the P1.9 Codex prompt as a repro.
