// P2.4 v2 — STORAGE_ROOT-scoped single-sidecar lock.
//
// Two sidecars running against the same STORAGE_ROOT corrupt the per-key CAS
// pointer: each holds its own in-process Mutex map, so their "exclusive"
// writes interleave. Port-bind alone doesn't help — a second sidecar on a
// different port + same root is exactly the unsafe configuration we must
// refuse.
//
// The guard claims ${STORAGE_ROOT}/.sidecar.lock atomically via
// fs.openSync(path, 'wx'). EEXIST means a lock is already there; we inspect
// it. If the recorded PID is alive AND its /health endpoint returns the
// same nonce we recorded, refuse — there's a real sibling sidecar. If the
// PID is alive but health doesn't match, refuse anyway (PID-recycle
// defense). Only auto-claim when the PID is genuinely dead.

import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

const HEALTH_TIMEOUT_MS = 500;

export class SidecarLockError extends Error {
  constructor(message) {
    super(message);
    this.name = 'SidecarLockError';
  }
}

function lockPath(storageRoot) {
  return path.join(storageRoot, '.sidecar.lock');
}

async function verifySiblingHealth(existing) {
  const url = `http://127.0.0.1:${existing.port}/health`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    const r = await fetch(url, { signal: controller.signal });
    if (!r.ok) return false;
    const body = await r.json();
    return body.nonce === existing.nonce && body.root === existing.root;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Claim the sidecar lock for storageRoot. Returns the lock metadata
 * (including the nonce, exposed via /health) on success. Throws
 * SidecarLockError on refusal.
 *
 * The caller is responsible for releasing the lock on shutdown.
 */
export async function claimSidecarLock({ storageRoot, port, version }) {
  fs.mkdirSync(storageRoot, { recursive: true });
  const p = lockPath(storageRoot);
  const nonce = crypto.randomBytes(16).toString('hex');
  const me = {
    pid: process.pid,
    start_ts: Date.now(),
    port,
    root: path.resolve(storageRoot),
    nonce,
    version,
  };

  for (let attempt = 0; attempt < 2; attempt++) {
    let fd;
    try {
      // Atomic exclusive create — wins exactly one process on a race.
      fd = fs.openSync(p, 'wx');
      fs.writeSync(fd, JSON.stringify(me));
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      return me;
    } catch (err) {
      if (err.code !== 'EEXIST') throw err;
    }

    let existing;
    try {
      existing = JSON.parse(fs.readFileSync(p, 'utf8'));
    } catch {
      // Corrupt lock — refuse and require manual cleanup. Do NOT auto-claim,
      // since we can't tell whether a real sidecar is running.
      throw new SidecarLockError(
        `Sidecar lock at ${p} is corrupt. Remove manually if you are SURE no ` +
          `sidecar is running against this storage root.`,
      );
    }

    let alive = false;
    try {
      process.kill(existing.pid, 0);
      alive = true;
    } catch {}

    if (alive) {
      const matches = await verifySiblingHealth(existing);
      if (matches) {
        throw new SidecarLockError(
          `Sidecar already running for STORAGE_ROOT=${storageRoot} ` +
            `(pid=${existing.pid}, port=${existing.port}). Refusing to start.`,
        );
      }
      // PID alive but health mismatch — recycled PID belongs to an unrelated
      // process. Refuse anyway; an attacker mustn't be able to force a lock
      // drop by engineering a PID collision.
      throw new SidecarLockError(
        `Sidecar lock at ${p} references live pid=${existing.pid} but its ` +
          `/health does not match. PID likely recycled; remove the lock ` +
          `manually if you are SURE no sidecar is running.`,
      );
    }

    // PID is dead. Stale lock; take over via atomic unlink + retry.
    try {
      fs.unlinkSync(p);
    } catch (err) {
      if (err.code !== 'ENOENT') throw err;
    }
  }
  throw new SidecarLockError('Failed to claim sidecar lock after 2 attempts');
}

export function releaseSidecarLock(storageRoot) {
  try {
    fs.unlinkSync(lockPath(storageRoot));
  } catch {}
}
