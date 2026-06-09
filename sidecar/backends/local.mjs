// Local-FS storage backend (Phase 1 stub). Same surface as the 0G backend will
// have, so memory.py / DELETE / END summarizer can be built against this and
// swap transparently once 0G's API is settled by the P1.1 smoke test.

import { promises as fs } from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

export class Local {
  constructor({ root }) {
    this.root = root;
    this.blobsDir = path.join(root, 'blobs');
    this.metaDir = path.join(root, 'meta');
  }

  async init() {
    await fs.mkdir(this.blobsDir, { recursive: true });
    await fs.mkdir(this.metaDir, { recursive: true });
    console.log(`[local] storage root: ${this.root}`);
  }

  _blobPath(h) { return path.join(this.blobsDir, h); }
  _metaPath(h) { return path.join(this.metaDir, `${h}.json`); }

  async put({ ciphertext_b64, content_type, logical_key }) {
    const buf = Buffer.from(ciphertext_b64, 'base64');
    // Content-addressed root_hash (sha256 of ciphertext) — matches the spirit of
    // 0G Storage's content addressing, so logic built on this is portable.
    const root_hash = crypto.createHash('sha256').update(buf).digest('hex');
    // Resilience: ensure parent dirs exist on every put. init() runs at startup
    // but the dirs can disappear out from under us (operator wipes
    // ~/.buddies/storage to reset state; antivirus quarantines them; user
    // mid-runs a tmpfs swap). Without this, every subsequent put fails with
    // ENOENT and memory finalize crashes silently. mkdir -p is idempotent and
    // fast enough to do on every write.
    await fs.mkdir(this.blobsDir, { recursive: true });
    await fs.mkdir(this.metaDir, { recursive: true });
    await fs.writeFile(this._blobPath(root_hash), buf);
    const meta = {
      logical_key: logical_key ?? null,
      content_type: content_type ?? 'application/octet-stream',
      ts: Date.now(),
      size: buf.length,
    };
    await fs.writeFile(this._metaPath(root_hash), JSON.stringify(meta));
    return root_hash;
  }

  async get(root_hash) {
    try {
      const buf = await fs.readFile(this._blobPath(root_hash));
      return { ciphertext_b64: buf.toString('base64') };
    } catch (e) {
      if (e && e.code === 'ENOENT') return null;
      throw e;
    }
  }

  async delete(root_hash) {
    // Local backend really deletes (vs 0G which may only unpin).
    try { await fs.unlink(this._blobPath(root_hash)); } catch (e) { if (e?.code !== 'ENOENT') throw e; }
    try { await fs.unlink(this._metaPath(root_hash)); } catch (e) { if (e?.code !== 'ENOENT') throw e; }
    return 'deleted';
  }

  async head(root_hash) {
    try {
      await fs.access(this._blobPath(root_hash));
      return true;
    } catch {
      return false;
    }
  }

  async list(prefix) {
    let files;
    try {
      files = await fs.readdir(this.metaDir);
    } catch (e) {
      if (e?.code === 'ENOENT') return [];
      throw e;
    }
    const out = [];
    for (const f of files) {
      if (!f.endsWith('.json')) continue;
      try {
        const raw = await fs.readFile(path.join(this.metaDir, f), 'utf8');
        const meta = JSON.parse(raw);
        if (!prefix || (meta.logical_key && meta.logical_key.startsWith(prefix))) {
          out.push({
            key: meta.logical_key ?? null,
            root_hash: f.replace(/\.json$/, ''),
            size: meta.size ?? null,
            ts: meta.ts ?? null,
          });
        }
      } catch {
        // skip unreadable meta
      }
    }
    out.sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0));
    return out;
  }
}
