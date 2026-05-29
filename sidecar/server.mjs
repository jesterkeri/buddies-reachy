// Buddies storage sidecar (P1.4). HTTP daemon on localhost:3007 exposing a
// minimal storage API that the Python backend (backend/storage_client.py) calls.
// Backend is pluggable: local-FS in Phase 1, real 0G Storage after the P1.1
// smoke test answers what the SDK actually supports.

import express from 'express';
import { Local } from './backends/local.mjs';

const PORT = parseInt(process.env.SIDECAR_PORT || '3007', 10);
const BACKEND = process.env.STORAGE_BACKEND || 'local';
const HOME = process.env.HOME || process.env.USERPROFILE || '.';
const ROOT = process.env.STORAGE_ROOT || `${HOME}/.buddies/storage`;

let backend;
if (BACKEND === 'local') {
  backend = new Local({ root: ROOT });
} else {
  // 0g backend lands in P1.4b after smoke test.
  throw new Error(`unknown STORAGE_BACKEND='${BACKEND}' (only 'local' implemented in Phase 1)`);
}
await backend.init();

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

app.get('/health', (_req, res) => {
  res.json({ ok: true, backend: BACKEND, root: BACKEND === 'local' ? ROOT : undefined });
});

app.listen(PORT, () => {
  console.log(`[sidecar] backend=${BACKEND} root=${BACKEND === 'local' ? ROOT : 'n/a'} :${PORT}`);
});
