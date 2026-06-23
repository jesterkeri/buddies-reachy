// Buddies storage sidecar (P1.4). HTTP daemon on localhost:3007 exposing a
// minimal storage API that the Python backend (backend/storage_client.py) calls.
// Backend is pluggable: local-FS in Phase 1, real 0G Storage after the P1.1
// smoke test answers what the SDK actually supports.
//
// P2.4 v2 adds:
//   POST /cas-put — CAS-with-expected-root for the tech-profile pointer layer
//   POST /current — fetch the current pointer for a logical_key
//   GET  /health — extended to include nonce + root + pid + start_ts + version
//   STORAGE_ROOT-scoped single-instance lock at startup

import express from 'express';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { Local } from './backends/local.mjs';
import {
  currentRootForExactKey,
  writePointer,
  PointerCorrupt,
  PointerWriteFailed,
} from './pointer.mjs';
import {
  claimSidecarLock,
  releaseSidecarLock,
  SidecarLockError,
} from './lock.mjs';

const PORT = parseInt(process.env.SIDECAR_PORT || '3007', 10);
const BACKEND = process.env.STORAGE_BACKEND || 'local';
const HOME = process.env.HOME || process.env.USERPROFILE || '.';
const ROOT = process.env.STORAGE_ROOT || `${HOME}/.buddies/storage`;

// Read version from package.json so /health can report it.
let SIDECAR_VERSION = 'unknown';
try {
  const pkgPath = path.join(
    path.dirname(fileURLToPath(import.meta.url)),
    'package.json',
  );
  SIDECAR_VERSION = JSON.parse(await readFile(pkgPath, 'utf8')).version || 'unknown';
} catch {
  // Optional; non-fatal.
}

let backend;
if (BACKEND === 'local') {
  backend = new Local({ root: ROOT });
} else {
  // 0g backend lands in P1.4b after smoke test.
  throw new Error(
    `unknown STORAGE_BACKEND='${BACKEND}' (only 'local' implemented in Phase 1)`,
  );
}
await backend.init();

// P2.4 v2 — claim the per-STORAGE_ROOT lock BEFORE binding any port. The
// claim refuses if another sidecar is already running against this root.
let lockMeta;
try {
  lockMeta = await claimSidecarLock({
    storageRoot: ROOT,
    port: PORT,
    version: SIDECAR_VERSION,
  });
} catch (err) {
  if (err instanceof SidecarLockError) {
    console.error(`[sidecar] ${err.message}`);
    process.exit(1);
  }
  throw err;
}

// Best-effort lock release on exit signals; the .lock file is reclaimable on
// next start if the process dies before we get here.
// Pass our nonce so we only release a lock we still own (if a newer sidecar
// took ours over, we must not delete theirs on shutdown).
const cleanup = () => releaseSidecarLock(ROOT, lockMeta.nonce);
process.on('exit', cleanup);
process.on('SIGINT', () => {
  cleanup();
  process.exit(130);
});
process.on('SIGTERM', () => {
  cleanup();
  process.exit(143);
});

// P2.4 v2 — per-logical-key Mutex map. Lazily populated. Each /cas-put serial-
// izes the read-pointer + write-blob + write-pointer sequence for one key.
const keyMutexes = new Map();
async function withKeyMutex(logical_key, fn) {
  const prev = keyMutexes.get(logical_key) || Promise.resolve();
  let release;
  const next = new Promise((r) => (release = r));
  // Codex r1 MAJOR — capture the inserted promise ONCE. `prev.then(() => next)`
  // creates a fresh Promise object each time it is evaluated, so the cleanup
  // identity check below would always be false and the map would leak per
  // distinct logical_key. Same chain semantics, no leak.
  const inserted = prev.then(() => next);
  keyMutexes.set(logical_key, inserted);
  try {
    await prev;
    return await fn();
  } finally {
    release();
    if (keyMutexes.get(logical_key) === inserted) {
      keyMutexes.delete(logical_key);
    }
  }
}

const app = express();
app.use(express.json({ limit: '10mb' }));

app.post('/put', async (req, res) => {
  try {
    const { ciphertext_b64, content_type, logical_key } = req.body || {};
    if (typeof ciphertext_b64 !== 'string' || !ciphertext_b64) {
      return res.status(400).json({ error: 'missing ciphertext_b64' });
    }
    const root_hash = await backend.put({ ciphertext_b64, content_type, logical_key });
    res.json({ root_hash });
  } catch (e) {
    console.error('[put]', e);
    res.status(500).json({ error: String(e?.message || e) });
  }
});

app.get('/get/:root_hash', async (req, res) => {
  try {
    const blob = await backend.get(req.params.root_hash);
    if (!blob) return res.status(404).json({ error: 'not found' });
    res.json(blob);
  } catch (e) {
    console.error('[get]', e);
    res.status(500).json({ error: String(e?.message || e) });
  }
});

app.delete('/delete-or-unpin/:root_hash', async (req, res) => {
  try {
    const status = await backend.delete(req.params.root_hash);
    res.json({ status });
  } catch (e) {
    console.error('[delete]', e);
    res.status(500).json({ error: String(e?.message || e) });
  }
});

app.head('/head/:root_hash', async (req, res) => {
  const exists = await backend.head(req.params.root_hash);
  res.status(exists ? 200 : 404).end();
});

app.get('/list', async (req, res) => {
  try {
    const prefix = (req.query.prefix || '').toString();
    const items = await backend.list(prefix);
    res.json(items);
  } catch (e) {
    console.error('[list]', e);
    res.status(500).json({ error: String(e?.message || e) });
  }
});

// P2.4 v2 — POST body (not GET path) so logical_keys with '/' don't need
// path-segment encoding gymnastics.
app.post('/current', async (req, res) => {
  try {
    const { logical_key } = req.body || {};
    if (typeof logical_key !== 'string' || !logical_key) {
      return res.status(400).json({ error: 'missing logical_key' });
    }
    const result = await currentRootForExactKey(ROOT, logical_key);
    res.json(result);
  } catch (e) {
    if (e instanceof PointerCorrupt) {
      console.error('[current] pointer_corrupt', e.message);
      return res
        .status(500)
        .json({ error: 'pointer_corrupt', detail: e.message });
    }
    console.error('[current]', e);
    res.status(500).json({ error: String(e?.message || e) });
  }
});

// P2.4 v2 — POST /cas-put with expected_root_hash precondition. The
// per-logical-key Mutex serializes the read-pointer + put + writePointer
// sequence so two concurrent CAS attempts can't both pass the precondition.
app.post('/cas-put', async (req, res) => {
  try {
    const { logical_key, expected_root_hash, content_type, ciphertext_b64 } =
      req.body || {};
    if (typeof logical_key !== 'string' || !logical_key) {
      return res.status(400).json({ error: 'missing logical_key' });
    }
    if (typeof ciphertext_b64 !== 'string' || !ciphertext_b64) {
      return res.status(400).json({ error: 'missing ciphertext_b64' });
    }
    if (
      expected_root_hash !== null &&
      typeof expected_root_hash !== 'string'
    ) {
      return res.status(400).json({ error: 'invalid expected_root_hash' });
    }
    const result = await withKeyMutex(logical_key, async () => {
      const current = await currentRootForExactKey(ROOT, logical_key);
      if (current.root_hash !== expected_root_hash) {
        return {
          status: 409,
          body: {
            error: 'stale',
            current_root_hash: current.root_hash,
            current_seq: current.seq,
          },
        };
      }
      const root_hash = await backend.put({
        ciphertext_b64,
        content_type,
        logical_key,
      });
      const seq = current.seq + 1;
      await writePointer(ROOT, logical_key, root_hash, seq);
      return { status: 200, body: { root_hash, seq } };
    });
    res.status(result.status).json(result.body);
  } catch (e) {
    if (e instanceof PointerCorrupt) {
      console.error('[cas-put] pointer_corrupt', e.message);
      return res
        .status(500)
        .json({ error: 'pointer_corrupt', detail: e.message });
    }
    if (e instanceof PointerWriteFailed) {
      console.error('[cas-put] ambiguous_commit', e.message);
      return res
        .status(500)
        .json({ error: 'ambiguous_commit', detail: e.message });
    }
    console.error('[cas-put]', e);
    res.status(500).json({ error: String(e?.message || e) });
  }
});

app.get('/health', (_req, res) => {
  res.json({
    ok: true,
    backend: BACKEND,
    root: BACKEND === 'local' ? ROOT : undefined,
    pid: lockMeta.pid,
    nonce: lockMeta.nonce,
    start_ts: lockMeta.start_ts,
    version: lockMeta.version,
  });
});

app.listen(PORT, () => {
  console.log(
    `[sidecar] backend=${BACKEND} root=${BACKEND === 'local' ? ROOT : 'n/a'} :${PORT}`,
  );
});
