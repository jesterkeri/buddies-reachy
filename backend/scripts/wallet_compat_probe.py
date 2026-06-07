"""#58 Step 0 — wallet-stack determinism gate.

Reads the probe artifact captured by the temporary `/api/_probe/wallet-
compat` endpoint and asserts the two signatures recorded across browser
sessions are byte-equal. PASS → wallet stack is deterministic → v1
wallet-derived design is viable. FAIL → ABORT v1; pivot to wrapped-key
v2.

The probe artifact is `BUDDIES_HOME/probe_artifacts/<wallet>.jsonl`. Each
line is a JSON object captured by the probe endpoint:

    {"wallet": "0x...", "signature": "0x...", "ts_ms": ..., "browser_session_id": "..."}

This script is a one-shot operator tool. It does NOT depend on any
crypto_helpers / wallet_key state at import time, and it does NOT write
anywhere. Safe to run repeatedly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path


def _home() -> Path:
    return Path(os.environ.get("BUDDIES_HOME", Path.home() / ".buddies"))


def _artifact_path(wallet: str) -> Path:
    return _home() / "probe_artifacts" / f"{wallet.lower()}.jsonl"


def _load_artifact(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(
            f"[probe] no artifact at {path}\n"
            "Run the frontend probe page (BUDDIES_PROBE=1 + "
            "VITE_BUDDIES_PROBE=1) at least twice in DIFFERENT browser "
            "sessions before invoking --verify.")
    entries = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            entries.append(json.loads(raw_line))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"[probe] malformed artifact line: {exc}") from exc
    return entries


def verify(wallet: str) -> int:
    entries = _load_artifact(_artifact_path(wallet))
    if len(entries) < 2:
        raise SystemExit(
            f"[probe] need at least 2 signatures, have {len(entries)}. "
            "Sign on the probe page in a SECOND browser session before "
            "re-running --verify.")
    sigs = [e.get("signature") for e in entries]
    sessions = [e.get("browser_session_id") for e in entries]
    unique_sigs = set(sigs)
    unique_sessions = set(sessions)
    if len(unique_sessions) < 2:
        raise SystemExit(
            "[probe] all captured signatures share a single browser "
            f"session_id ({sessions[0]!r}). Log out of the wallet "
            "provider, log back in, and sign again — the probe needs "
            "TWO independent sessions to test determinism.")
    if len(unique_sigs) == 1:
        sig_fp = hashlib.sha256(sigs[0].encode()).hexdigest()[:16]
        print(f"[probe] PASS — {len(entries)} signatures across "
              f"{len(unique_sessions)} browser sessions are byte-equal.")
        print(f"[probe] Signature fingerprint (for regression): {sig_fp}")
        print("[probe] Wallet stack is deterministic. Proceed with v1 "
              "wallet-derived design.")
        return 0
    # Failure.
    print("[probe] FAIL — captured signatures DIFFER across browser sessions.")
    print(f"[probe] Distinct signatures: {len(unique_sigs)} / {len(entries)}")
    for i, e in enumerate(entries):
        sig_short = (e.get('signature') or '')[:20] + '...'
        print(f"  [{i}] session={e.get('browser_session_id')!r}  "
              f"sig={sig_short}")
    print("[probe] Wallet stack is NON-DETERMINISTIC for this message.")
    print("[probe] ABORT v1 wallet-derived design. Pivot to wrapped-key v2.")
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Verify wallet probe artifact.")
    p.add_argument("--wallet", required=True,
                   help="0x-prefixed wallet address to verify.")
    p.add_argument("--verify", action="store_true",
                   help="Read the artifact and assert determinism.")
    args = p.parse_args(argv)
    if not args.verify:
        p.print_help()
        return 0
    return verify(args.wallet)


if __name__ == "__main__":
    sys.exit(main())
