# Sidecar recovery

Operator runbook for the sidecar's two manual-repair surfaces:

1. **Pointer corruption** (`HTTP 500 pointer_corrupt`)
2. **Stale sidecar lock** (sidecar refuses to start with "Sidecar already running")

The sidecar deliberately fails closed in both cases. Silent recovery would
either lose user data (resurrected lineage post-corruption) or allow two
sidecars to race on the same storage root (per-key CAS corruption). Recovery
is an explicit, audited action.

## Pointer corruption

The CAS layer at `sidecar/pointer.mjs` stores `{root_hash, seq, logical_key}`
in `${STORAGE_ROOT}/meta/current/<sha256>.json` and a previous-version
backup at `<sha256>.json.bak`. If the main pointer is corrupt — invalid
JSON, bad shape, or `logical_key` mismatch — the sidecar returns 500 with
`{"error": "pointer_corrupt", "detail": "..."}` and refuses to serve
`/cas-put` or `/current` for that key.

### Steps

1. Identify the corrupt file (the sidecar log prints the path).
   ```
   cd $STORAGE_ROOT/meta/current
   ls -la <sha>.json <sha>.json.bak
   ```
2. If `<sha>.json.bak` exists, restore it:

   **POSIX (bash / zsh):**
   ```bash
   mv "<sha>.json" "<sha>.json.broken"
   cp "<sha>.json.bak" "<sha>.json"
   ```

   **Windows (PowerShell, with safety guards):**
   ```powershell
   if (Test-Path "$sha.json.bak") {
     # Verify the backup is itself valid JSON before clobbering the broken main.
     Get-Content "$sha.json.bak" | ConvertFrom-Json | Out-Null
     if (Test-Path "$sha.json") {
       Move-Item "$sha.json" "$sha.json.broken"
     }
     Copy-Item "$sha.json.bak" "$sha.json"
   } else {
     Write-Host "No .bak — manual reconstruction required (see below)."
   }
   ```
3. Restart the sidecar (or wait for the next request — pointer reads are
   per-request and will pick up the restored file).

### No `.bak` available

If only the corrupt `<sha>.json` exists (e.g. first-ever write crashed
before the second), the profile for that logical_key must be re-detected
from the connected repo. The sidecar will continue returning 500
`pointer_corrupt` until either:
- the corrupt `.json` is removed (next CAS treats it as cold-path) — this
  intentionally LOSES the prior lineage. Only do this if you've confirmed
  no user data is salvageable; OR
- a `.json` containing the previously-good `{root_hash, seq, logical_key}`
  is reconstructed from the operator's records.

A `sidecar/scripts/repair-pointer.mjs` admin tool that automates
reconstruction from `meta/<root_hash>.json` history is on the roadmap.
For MVP, manual repair is the contract.

## Stale sidecar lock

The sidecar claims `${STORAGE_ROOT}/.sidecar.lock` atomically at startup
via `fs.openSync(path, 'wx')`. If the lock exists, the sidecar inspects
it:

- **PID alive + `/health` matches**: another sidecar is genuinely running.
  Refuse to start. Use the running one.
- **PID alive + `/health` mismatch**: PID has been recycled to an
  unrelated process. Refuse to start; require manual cleanup so a PID
  collision can't be engineered into a lock drop.
- **PID dead**: stale lock from a crashed previous run. Auto-claim.

### Steps for manual cleanup

```
cat $STORAGE_ROOT/.sidecar.lock
```

You'll see something like:
```
{"pid":12345,"start_ts":1717881234567,"port":3007,"root":"/abs/path","nonce":"...","version":"0.4.0"}
```

1. If you believe NO sidecar is running:
   ```bash
   # POSIX
   rm $STORAGE_ROOT/.sidecar.lock
   # Windows
   Remove-Item "$STORAGE_ROOT\.sidecar.lock"
   ```
2. If the PID looks live, verify what process it is:
   ```bash
   ps -p <PID>            # POSIX
   ```
   ```powershell
   Get-Process -Id <PID>  # Windows
   ```
   - If it IS a sidecar (`node` running `server.mjs`), DON'T remove the
     lock — connect to the running sidecar on `port` instead.
   - If it's an unrelated process (browser, terminal, etc.), the PID has
     been recycled. Remove the lock.
3. Restart the sidecar.

## Windows-specific durability notes

POSIX systems get true dentry durability via `fs.open(dir, 'r')` + `fsync`
after every pointer rename. Windows does NOT expose directory fsync via
Node's fs API; the `.bak` discipline is the recovery anchor.

Under a hard power loss on Windows:
- The pointer's CONTENTS are durable (the temp file is fsynced before
  rename).
- The pointer's DENTRY (the directory entry for `<sha>.json`) is on a
  best-effort path via NTFS journaling.

If a power loss leaves `<sha>.json` missing while `<sha>.json.bak` is
intact, restore the `.bak` per the corruption section above. NTFS
journaling usually saves recent dentries; the `.bak` is the worst-case
backstop.
