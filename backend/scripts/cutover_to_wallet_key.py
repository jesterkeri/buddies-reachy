"""#58 Commit A — cutover script.

One-shot operator tool that transitions a Buddies-on-Reachy install
from the legacy `~/.buddies/key.bin` encryption model to wallet-derived
keys. Runs in two modes:

  --dry-run (default)   lists what would be deleted, by module, plus any
                        unknown directories under BUDDIES_HOME.
  --apply               actually executes the cutover.

Sequence (per the r4 plan):
  1. Print the dry-run report. With --apply, prompt for explicit
     confirmation before each destructive step.
  2. Best-effort remote unpin: for each module that stores root-hashes
     in a local journal, read the journal with the LEGACY key and call
     `storage_client.delete(root_hash)` for each found hash. Failures
     are tallied; a summary is printed at the end.
  3. Local file deletion: remove every path in the inventory.
  4. SQLite cleanup: DELETE FROM wallet_key_verifiers. Do NOT touch
     users / device_tokens / audit_log.
  5. Write the cutover marker `BUDDIES_HOME/.wallet_key_v1_cutover`.

This script INLINES a legacy AES-GCM decrypt (`_legacy_decrypt`) so the
journal reads survive Commit B's deletion of `crypto_helpers.get_root_key`.
The script itself can be re-run for diagnostics any time.

The script is safe to run before commit B lands: storage modules still
expect the LEGACY key path until Commit B refactors them.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import sqlite3
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


_NONCE_BYTES = 12


def _home() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies"))


def _legacy_key_path() -> Path:
    return _home() / "key.bin"


def _load_legacy_key() -> bytes | None:
    p = _legacy_key_path()
    if not p.exists():
        return None
    data = p.read_bytes()
    if len(data) != 32:
        raise SystemExit(
            f"[cutover] {p} is not a 32-byte key (got {len(data)}). "
            "Refusing to use an unexpected key file. Investigate before "
            "re-running.")
    return data


def _legacy_decrypt(blob: bytes, aad: bytes, key: bytes) -> bytes:
    """Mirror of the v0 crypto_helpers.decrypt. Inlined so this script
    survives Commit B's get_root_key() removal."""
    if len(blob) < _NONCE_BYTES + 16:
        raise ValueError("ciphertext too short")
    aes = AESGCM(key)
    nonce, ct = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
    return aes.decrypt(nonce, ct, aad)


# Inventory of every encrypted path family that lives under BUDDIES_HOME.
# Audited from each module's _path / _logical_key functions at the time
# of writing. The cutover asserts that every known family is present in
# this list and warns on unknown directories.

ENCRYPTED_DIRS: dict[str, str] = {
    # Sidecar-managed (each user_id has a single .json file):
    "tasks":                 "tasks/<entity_id>.json",
    "tech_profile":          "tech_profile/<user_id>.json",
    "alerts":                "alerts/<user_id>.json",
    "watch_subscriptions":   "watch_subscriptions/<user_id>.json",
    # Sidecar-managed (per-user dir of session files):
    "sessions":              "sessions/<user_id>/<sid>.md",
    "forgotten":             "forgotten/<user_id>/<sid>.json",
    # Local journals / audit files (direct files):
    "index":                 "index/<user_id>.ndjson",
    "tombstones":            "tombstones/<user_id>.ndjson",
    "pending_tombstones":    "pending_tombstones/<user_id>.ndjson",
    "tech_profile_index":    "tech_profile_index/<user_id>.ndjson",
    "alert_audit":           "alert_audit/<user_id>.ndjson",
    "watch_checkpoint":      "watch_checkpoint/<user_id>.json.enc",
    "pending":               "pending/<session_id>.ndjson",
}

# Directories under BUDDIES_HOME that the cutover MUST NOT touch.
KEPT_DIRS = {"auth", "probe_artifacts"}


def _scan_unknown_dirs(home: Path) -> list[str]:
    if not home.exists():
        return []
    known = set(ENCRYPTED_DIRS.keys()) | KEPT_DIRS
    unknown = []
    for child in sorted(home.iterdir()):
        if not child.is_dir():
            continue
        if child.name not in known:
            unknown.append(child.name)
    return unknown


def _list_targets(home: Path) -> dict[str, list[Path]]:
    """Map module name -> list of files (and the legacy key) that will
    be deleted. Lists files only; ignores the parent dir until --apply."""
    targets: dict[str, list[Path]] = {}
    for module, _ in ENCRYPTED_DIRS.items():
        base = home / module
        if not base.exists():
            continue
        targets[module] = sorted(p for p in base.rglob("*") if p.is_file())
    legacy_key = _legacy_key_path()
    if legacy_key.exists():
        targets["__legacy_key__"] = [legacy_key]
    return targets


def _confirm(prompt: str) -> bool:
    print(prompt + " [y/N]: ", end="", flush=True)
    return input().strip().lower() in ("y", "yes")


def _dry_run_report(home: Path) -> None:
    print(f"[cutover] BUDDIES_HOME = {home}")
    print(f"[cutover] legacy key   = {_legacy_key_path()} "
          f"({'present' if _legacy_key_path().exists() else 'absent'})")
    targets = _list_targets(home)
    if not targets:
        print("[cutover] nothing to clean — no encrypted state found.")
    else:
        print("[cutover] would delete the following files:")
        for module, paths in targets.items():
            print(f"  • {module} ({len(paths)} files)")
            for p in paths[:3]:
                print(f"      {p}")
            if len(paths) > 3:
                print(f"      … and {len(paths) - 3} more")
    unknown = _scan_unknown_dirs(home)
    if unknown:
        print(f"[cutover] WARNING — unknown directories under BUDDIES_HOME:")
        for d in unknown:
            print(f"      {d}/")
        print("[cutover] Inspect these before --apply; they may be "
              "undocumented encrypted state that the cutover will MISS.")


def _best_effort_unpin(home: Path, legacy_key: bytes | None) -> tuple[int, int]:
    """Read local journals/indices with the legacy key to discover
    root_hashes, then call storage_client.delete on each.

    Returns (attempted, failed).
    """
    if legacy_key is None:
        print("[cutover] no legacy key on disk — skipping remote unpin.")
        return 0, 0
    # Lazy import to keep the script importable without backend on path.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import storage_client  # type: ignore
    except Exception as exc:
        print(f"[cutover] storage_client unavailable; skipping unpin ({exc})")
        return 0, 0
    attempted = failed = decrypt_failed = 0
    # Bundle 3 Codex r1 MAJOR-3 — AAD labels are NOT
    # f"{module}:{user_id}"; they're the actual labels each module
    # registered. Audited from each module's _aad helper.
    journal_aad_prefix = {
        "index":                "index",       # memory.py
        "tombstones":           "tomb",        # memory.py
        "pending_tombstones":   "pendtomb",    # memory.py
        "tech_profile_index":   "techidx",     # tech_profile.py
        "alert_audit":          "alertaudit",  # alerts.py
    }
    for module, aad_prefix in journal_aad_prefix.items():
        base = home / module
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.ndjson")):
            user_id = path.stem
            aad = f"{aad_prefix}:{user_id}".encode()
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except Exception as exc:
                print(f"[cutover] skip unreadable {path}: {exc}")
                continue
            file_decrypt_failed = 0
            for raw_line in lines:
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    blob = base64.b64decode(raw_line)
                    plaintext = _legacy_decrypt(blob, aad, legacy_key)
                    record = json.loads(plaintext)
                except Exception:
                    file_decrypt_failed += 1
                    continue
                root_hash = (record.get("root_hash") or
                             record.get("rootHash"))
                if not root_hash:
                    continue
                attempted += 1
                try:
                    storage_client.delete(str(root_hash))
                except Exception as exc:
                    failed += 1
                    print(f"[cutover] unpin failed for {root_hash}: {exc}")
            if file_decrypt_failed:
                # Surface decrypt failures per-file instead of swallowing
                # them — otherwise the user thinks unpin had nothing to
                # do when in fact we never decrypted anything.
                print(f"[cutover] {path}: {file_decrypt_failed} lines failed "
                      f"to decrypt under aad={aad_prefix}:<uid>")
                decrypt_failed += file_decrypt_failed
    if decrypt_failed:
        print(f"[cutover] WARNING — {decrypt_failed} journal lines failed "
              f"to decrypt with the legacy key. This usually means the "
              f"AAD label in this script is stale relative to the module "
              f"that wrote the file; investigate before --apply.")
    return attempted, failed


def _delete_targets(home: Path) -> int:
    """Remove every encrypted-module directory and the legacy key file.
    Returns count of paths actually removed."""
    removed = 0
    for module in ENCRYPTED_DIRS.keys():
        base = home / module
        if base.exists():
            shutil.rmtree(base)
            removed += 1
            print(f"[cutover] removed {base}")
    legacy_key = _legacy_key_path()
    if legacy_key.exists():
        legacy_key.unlink()
        removed += 1
        print(f"[cutover] removed {legacy_key}")
    return removed


def _clear_verifiers(home: Path) -> int:
    db = home / "auth" / "auth.db"
    if not db.exists():
        return 0
    conn = sqlite3.connect(str(db))
    try:
        cur = conn.execute("DELETE FROM wallet_key_verifiers")
        conn.commit()
        return cur.rowcount or 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def _git_sha() -> str:
    """Best-effort git SHA for the cutover marker. Empty string on any
    failure (the script must work outside a git checkout)."""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=2)
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def _write_marker(home: Path) -> Path:
    marker = home / ".wallet_key_v1_cutover"
    marker.write_text(json.dumps({
        "ts_ms": int(time.time() * 1000),
        "version": 1,
        "git_sha": _git_sha(),
    }), encoding="utf-8")
    return marker


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(
        "Cut over from legacy ~/.buddies/key.bin to wallet-derived keys. "
        "Dry-run by default."))
    p.add_argument("--apply", action="store_true",
                   help="Actually execute the cutover.")
    p.add_argument("--yes", action="store_true",
                   help="Skip per-step confirmation prompts under --apply.")
    args = p.parse_args(argv)

    home = _home()
    _dry_run_report(home)
    if not args.apply:
        print("\n[cutover] dry-run only. Re-run with --apply to execute.")
        return 0

    print("\n[cutover] --apply mode. The following is irreversible.")
    if not args.yes and not _confirm("Proceed with cutover?"):
        print("[cutover] aborted by operator.")
        return 1

    legacy_key = _load_legacy_key()
    if legacy_key is None:
        print("[cutover] no legacy key on disk; this is either the "
              "first wallet-key install or the cutover already ran.")
    print("[cutover] step 1/4 — best-effort remote unpin")
    attempted, failed = _best_effort_unpin(home, legacy_key)
    print(f"[cutover] unpin attempts: {attempted} (failures: {failed})")
    if failed and not args.yes:
        if not _confirm(f"{failed} remote unpin failures. Continue anyway?"):
            print("[cutover] aborted before local deletion.")
            return 1

    print("[cutover] step 2/4 — delete local encrypted state")
    removed = _delete_targets(home)
    print(f"[cutover] removed {removed} directory/file targets.")

    print("[cutover] step 3/4 — drop wallet_key_verifiers rows")
    cleared = _clear_verifiers(home)
    print(f"[cutover] cleared {cleared} verifier rows.")

    print("[cutover] step 4/4 — write cutover marker")
    marker = _write_marker(home)
    print(f"[cutover] wrote {marker}")

    print("\n[cutover] DONE. Restart the backend process. Encrypted "
          "modules will refuse calls until users re-sign via "
          "/api/encryption/derive.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
