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

// A just-claimed lock whose port isn't answering yet is NOT stale — server.mjs
// claims the lock BEFORE it binds /health (app.listen), so there's a startup
// window where the rightful owner is alive but ECONNREFUSED. Only take over a
// "refused" lock once it's older than this grace window; within it, refuse, or
// two sidecars could run against one STORAGE_ROOT and corrupt the CAS pointer
// (Codex r2 MAJOR). Generous vs the real claim→listen gap (a few ms).
const STARTUP_GRACE_MS = 10_000;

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
      // health === 'refused': PID alive but NOTHING is listening on the recorded
      // port. Two sub-cases, split by lock age:
      const ageMs = Date.now() - (Number(existing.start_ts) || 0);
      if (!(ageMs > STARTUP_GRACE_MS)) {
        // FRESH lock — the owner just claimed it and hasn't bound its port yet
        // (claim-before-listen). Taking over now would put two sidecars on one
        // root. Refuse. (`!(>)` so a missing/NaN start_ts -> huge age -> falls
        // through to takeover, matching pre-grace behaviour for foreign locks.)
        throw new SidecarLockError(
          `Sidecar lock at ${p} was claimed ${ageMs}ms ago and its port is not ` +
            `yet listening — the owner is likely still starting. Refusing to start.`,
        );
      }
      // OLD lock + nothing listening: the sidecar that wrote it is gone (the
      // container-redeploy case — the host recycles a low PID e.g. 4 and the
      // persistent volume kept the previous boot's lock, so process.kill reports
      // "alive" for an unrelated process). A real sidecar would have bound its
      // port well within the grace window, so this lock is stale: fall through.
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

export function releaseSidecarLock(storageRoot, nonce) {
  const p = lockPath(storageRoot);
  try {
    if (nonce !== undefined) {
      // Nonce-aware release: only unlink if WE still own the lock. If our lock
      // was taken over (a newer owner rewrote it with a different nonce), we
      // must NOT delete theirs on our shutdown (Codex r2). A corrupt/unreadable
      // lock is garbage — clear it.
      let owner;
      try {
        owner = JSON.parse(fs.readFileSync(p, 'utf8'));
      } catch {
        // Can't parse → can't prove it's ours, so leave it. At release time an
        // unparseable lock is most likely a NEWER owner's in-progress write (a
        // torn read while they take ours over), not garbage — deleting it would
        // strand them. A genuinely corrupt lock is handled at claim time (refuse
        // + manual cleanup), not here. (Codex r3 MINOR.)
        return;
      }
      if (owner && owner.nonce !== nonce) return; // a newer owner holds it — don't touch
    }
    fs.unlinkSync(p);
  } catch {}
}
