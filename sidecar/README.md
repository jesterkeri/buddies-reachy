# Buddies storage sidecar

Node HTTP daemon on `localhost:3007` that the Python backend
(`backend/storage_client.py`) calls for all persistence I/O. Hides the storage
backend so memory.py / DELETE / END summarizer don't care whether bytes land in
local FS or on 0G Storage.

## Backends

| Backend | When | Status |
|---|---|---|
| `local` | Phase 1 dev / Phase 1 tests | implemented (`backends/local.mjs`) |
| `0g`    | After P1.1 smoke test settles SDK shape | TBD |

## Run

```bash
cd sidecar
npm install
npm start                # default: STORAGE_BACKEND=local, root ~/.buddies/storage
# or for live-reload:
npm run dev
```

Env:
- `SIDECAR_PORT` (default 3007)
- `STORAGE_BACKEND` (`local` only for now)
- `STORAGE_ROOT` (default `~/.buddies/storage`)

## API

```
POST   /put                  { ciphertext_b64, content_type?, logical_key? } -> { root_hash }
GET    /get/:root_hash       -> { ciphertext_b64 } | 404
DELETE /delete-or-unpin/:root_hash -> { status: "deleted" | "unpinned" }
HEAD   /head/:root_hash      -> 200 | 404
GET    /list?prefix=X        -> [{ key, root_hash, size, ts }]   (newest first)
GET    /health               -> { ok, backend, root? }
```

`logical_key` is opaque to the sidecar — it's how callers tag objects for
prefix listing (e.g. `sessions/<userId>/session-<sid>.md`,
`forgotten/<userId>/<sid>.json`). The sidecar never inspects it.

Ciphertext is bytes; encryption is upstream of the sidecar (memory.py owns the
local root key per plan v4 §4.1).
