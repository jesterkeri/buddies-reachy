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

// Probe the sidecar recorded in the lock. Returns a discriminated result so the
// caller can tell "a real sibling is serving this root" (refuse) from "nothing
// is listening on the recorded port" (the recorded sidecar is gone — stale lock):
//   'match'     — /health returned our recorded nonce+root: a true sibling.
//   'mismatch'  — something answered the port but not with our nonce: be
//                 conservative and refuse (could be another sidecar/attacker).
//   'refused'   — connection refused: NOTHING is listening, so no sidecar is
//                 serving this root → the lock is stale, safe to take over.
//   'unverified'— timeout / other transport error: ambiguous → refuse.
async function probeSiblingHealth(existing) {
  const url = `http://127.0.0.1:${existing.port}/health`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    const r = await fetch(url, { signal: controller.signal });
    if (!r.ok) return 'mismatch';
    const body = await r.json();
    return (body.nonce === existing.nonce && body.root === existing.root)
      ? 'match' : 'mismatch';
  } catch (err) {
    // Node's fetch wraps the socket error; the real code is on err.cause.
    const code = err?.cause?.code || err?.code;
    return code === 'ECONNREFUSED' ? 'refused' : 'unverified';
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
      const health = await probeSiblingHealth(existing);
      if (health === 'match') {
        throw new SidecarLockError(
          `Sidecar already running for STORAGE_ROOT=${storageRoot} ` +
            `(pid=${existing.pid}, port=${existing.port}). Refusing to start.`,
        );
      }
      if (health !== 'refused') {
        // Something answered the recorded port with the wrong nonce, or we
        // couldn't verify in time. A sidecar MAY be serving this root — refuse.
        // (PID-recycle / attacker defense: a lock drop must never be forceable
        // while a real responder is on the port.)
        throw new SidecarLockError(
          `Sidecar lock at ${p} references live pid=${existing.pid} but its ` +
            `/health does not match. PID likely recycled; remove the lock ` +
            `manually if you are SURE no sidecar is running.`,
        );
      }
      // health === 'refused': PID is alive but NOTHING is listening on the
      // recorded port, so the sidecar that wrote this lock is gone. This is the
      // container-redeploy case — the host recycles a low PID (e.g. pid 4) and
      // the persistent volume kept the previous boot's lock, so process.kill
      // reports "alive" for an unrelated process. No live sibling can corrupt
      // the store, so the lock is stale: fall through to take it over.
    }

    // PID dead, OR alive-but-nothing-listening: stale lock. Take over via atomic
    // unlink + retry.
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
