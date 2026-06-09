// P2.4 v2 — durable per-logical-key pointer files for the CAS layer.
//
// The local backend's content-addressed put() writes blob+meta but offers no
// linearizable "current version" pointer. P2.4 v1 sorted meta files by
// timestamp to find the latest, which loses correctness on same-millisecond
// ties and undefined fs.readdir order. v2 adds an explicit pointer file:
//
//   ${root}/meta/current/<sha256_of_logical_key>.json   { root_hash, seq, logical_key }
//   ${root}/meta/current/<sha256_of_logical_key>.json.bak   previous pointer (recovery anchor)
//
// Writes go through writePointerFile() which does open-wx + fsync + rename +
// dir-fsync-where-supported. Both the main pointer and .bak share this path
// so .bak is durable on POSIX (best-effort on Windows where dir fsync is
// unavailable in Node).
//
// Read semantics are FAIL-CLOSED: a corrupt pointer raises PointerCorrupt
// rather than returning null. Returning null on corruption would let the
// next CAS treat the corrupt state as "no prior version" and silently
// overwrite the lineage. Recovery is an explicit operator action (see
// docs/SIDECAR_RECOVERY.md).

import { promises as fs } from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

export class PointerCorrupt extends Error {
  constructor(message) {
    super(message);
    this.name = 'PointerCorrupt';
  }
}

export class PointerWriteFailed extends Error {
  constructor(message) {
    super(message);
    this.name = 'PointerWriteFailed';
  }
}

function sha256Hex(input) {
  return crypto.createHash('sha256').update(input).digest('hex');
}

export function pointerDir(storageRoot) {
  return path.join(storageRoot, 'meta', 'current');
}

export function pointerPath(storageRoot, logical_key) {
  return path.join(pointerDir(storageRoot), `${sha256Hex(logical_key)}.json`);
}

export function backupPath(storageRoot, logical_key) {
  return `${pointerPath(storageRoot, logical_key)}.bak`;
}

/**
 * Read the current pointer for a logical_key.
 * Returns { root_hash, seq } where root_hash is null for "no prior version".
 * Raises PointerCorrupt on parse/shape/key-mismatch failures (fail-closed).
 */
export async function currentRootForExactKey(storageRoot, logical_key) {
  const p = pointerPath(storageRoot, logical_key);
  let buf;
  try {
    buf = await fs.readFile(p);
  } catch (err) {
    if (err.code === 'ENOENT') return { root_hash: null, seq: 0 };
    throw err;
  }
  let parsed;
  try {
    parsed = JSON.parse(buf);
  } catch (err) {
    throw new PointerCorrupt(`pointer JSON at ${p}: ${err.message}`);
  }
  if (
    typeof parsed !== 'object' ||
    parsed === null ||
    (parsed.root_hash !== null && typeof parsed.root_hash !== 'string') ||
    typeof parsed.seq !== 'number' ||
    !Number.isInteger(parsed.seq) ||
    parsed.seq < 0 ||
    typeof parsed.logical_key !== 'string'
  ) {
    throw new PointerCorrupt(`pointer shape at ${p}`);
  }
  if (parsed.logical_key !== logical_key) {
    // sha256 collision is astronomical; this is the canary for filesystem
    // corruption or a hand-edited pointer that points at the wrong key.
    throw new PointerCorrupt(
      `pointer at ${p} is for ${JSON.stringify(parsed.logical_key)}, ` +
        `not ${JSON.stringify(logical_key)}`,
    );
  }
  return { root_hash: parsed.root_hash, seq: parsed.seq };
}

/**
 * Durable atomic write of a JSON object to targetPath.
 * Used for BOTH the main pointer and its .bak.
 *
 *   open-wx temp → write → fsync → close → rename → dir-fsync-where-supported
 *
 * On Windows, dir fsync is unsupported by Node fs; the rename is atomic but
 * dentry durability falls back to NTFS journaling. See SIDECAR_RECOVERY.md.
 */
async function writePointerFile(targetPath, contents) {
  const dir = path.dirname(targetPath);
  const temp = path.join(dir, `.tmp.${crypto.randomUUID()}.json`);
  let fh;
  try {
    fh = await fs.open(temp, 'wx');
    await fh.writeFile(JSON.stringify(contents));
    await fh.sync();
  } finally {
    if (fh) await fh.close().catch(() => {});
  }

  // Windows rename can transiently EPERM/EBUSY under AV scans. Retry briefly.
  let lastErr;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      await fs.rename(temp, targetPath);
      lastErr = null;
      break;
    } catch (err) {
      lastErr = err;
      if (err.code !== 'EPERM' && err.code !== 'EBUSY') break;
      await new Promise((r) => setTimeout(r, 25));
    }
  }
  if (lastErr) {
    try {
      await fs.unlink(temp);
    } catch {}
    throw new PointerWriteFailed(
      `rename failed: ${lastErr.code}: ${lastErr.message}`,
    );
  }

  // Parent directory fsync for dentry durability on POSIX.
  // Windows: fs.open(dir) is EISDIR; skip and rely on .bak + journaling.
  if (process.platform !== 'win32') {
    let dirFh;
    try {
      dirFh = await fs.open(dir, 'r');
      await dirFh.sync();
    } catch (err) {
      if (dirFh) await dirFh.close().catch(() => {});
      throw new PointerWriteFailed(
        `dir fsync failed: ${err.code}: ${err.message}`,
      );
    } finally {
      if (dirFh) await dirFh.close().catch(() => {});
    }
  }
}

/**
 * Write a new pointer. Backs up the existing pointer to <name>.json.bak via
 * the same durable path before installing the new value.
 */
export async function writePointer(storageRoot, logical_key, root_hash, seq) {
  const final = pointerPath(storageRoot, logical_key);
  const bak = backupPath(storageRoot, logical_key);
  const dir = path.dirname(final);
  await fs.mkdir(dir, { recursive: true });

  // Back up the existing pointer via the SAME durable write path so .bak is
  // fsynced + atomic (r6 MAJOR — copyFile is not durable on its own).
  let existingBytes = null;
  try {
    existingBytes = await fs.readFile(final);
  } catch (err) {
    if (err.code !== 'ENOENT') {
      throw new PointerWriteFailed(
        `read existing for backup: ${err.code}: ${err.message}`,
      );
    }
  }
  if (existingBytes !== null) {
    let parsed;
    try {
      parsed = JSON.parse(existingBytes);
    } catch {
      // Existing pointer is corrupt; skip the .bak write. The corrupt
      // pointer will surface via PointerCorrupt on the next read and the
      // operator resolves manually per SIDECAR_RECOVERY.md.
      parsed = null;
    }
    if (parsed) {
      await writePointerFile(bak, parsed);
    }
  }

  // Install the new pointer.
  await writePointerFile(final, { root_hash, seq, logical_key });
}
