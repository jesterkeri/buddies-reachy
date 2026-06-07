import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { createWalletClient, custom } from 'viem';
import { apiJson, type MemoryLockedDetail, type WrongKeyDetail } from '../../api/apiFetch';

/**
 * #58 unlock UI. Listens for `buddies-memory-locked` (412 from any
 * encrypted storage endpoint) and `buddies-wrong-key` (409 from a
 * decrypt attempt under the wrong wallet). On lock, the modal asks the
 * connected wallet to sign the canonical message returned by the
 * backend, POSTs the signature to `/api/encryption/derive`, and
 * invalidates all queries so consumers re-fetch with the unlocked key.
 *
 * The wrong-key case is informational — the user typically can't
 * recover by signing again (they're holding the wrong wallet, or the
 * data was sealed under a key that no longer matches). We surface the
 * server's reason and a manual dismiss; no auto-retry.
 */
export default function MemoryLockGuard() {
  const queryClient = useQueryClient();
  const [lockedState, setLockedState] = useState<MemoryLockedDetail | null>(null);
  const [wrongKey, setWrongKey] = useState<WrongKeyDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const onLocked = (event: Event) => {
      const detail = (event as CustomEvent<MemoryLockedDetail>).detail;
      if (!detail?.unlockMessage) return;
      // Replace any prior state so a fresh 412 always supersedes; the
      // unlock_message is wallet-bound so the most recent one is the
      // truth. Codex r1 MINOR — also clear any stale wrong-key state
      // so the previous 409 doesn't reappear after a successful unlock.
      setLockedState(detail);
      setWrongKey(null);
      setError('');
    };
    const onWrongKey = (event: Event) => {
      const detail = (event as CustomEvent<WrongKeyDetail>).detail;
      if (!detail) return;
      setWrongKey(detail);
    };
    window.addEventListener('buddies-memory-locked', onLocked);
    window.addEventListener('buddies-wrong-key', onWrongKey);
    return () => {
      window.removeEventListener('buddies-memory-locked', onLocked);
      window.removeEventListener('buddies-wrong-key', onWrongKey);
    };
  }, []);

  const unlock = async () => {
    if (!lockedState) return;
    setBusy(true);
    setError('');
    try {
      if (!window.ethereum) throw new Error('No injected EVM wallet available');
      const client = createWalletClient({ transport: custom(window.ethereum) });
      const [address] = await client.requestAddresses();
      // Defense in depth: the connected wallet must match the wallet
      // the server told us the locked entity belongs to. If they don't
      // match, the user has the wrong wallet active in the extension.
      if (lockedState.wallet && address.toLowerCase() !== lockedState.wallet.toLowerCase()) {
        throw new Error(
          `Connected wallet ${address.slice(0, 6)}…${address.slice(-4)} does not own this memory. Switch to the wallet you used to sign in.`,
        );
      }
      const signature = await client.signMessage({
        account: address,
        message: lockedState.unlockMessage,
      });
      await apiJson('/api/encryption/derive', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ signature }),
      });
      // Unlocked. Invalidate every query so consumers re-fetch with
      // the cached key in place AND dispatch a public event so non-
      // react-query callers (sessionStore lifecycle, the chat send
      // path, raw apiFetch sites) can replay whatever they failed.
      // Codex r1 MINOR — without this, only TanStack consumers get
      // the post-unlock re-run.
      await queryClient.invalidateQueries();
      window.dispatchEvent(new CustomEvent('buddies-memory-unlocked'));
      setLockedState(null);
      setWrongKey(null);
    } catch (cause) {
      const err = cause as { message?: string; code?: string };
      if (err.code === 'KEY_VERIFIER_MISMATCH') {
        setError(
          'This wallet returned a different signature than the one recorded for your memory. ' +
            'Your wallet may be non-deterministic — contact the operator.',
        );
      } else {
        setError(err.message || 'Unlock failed');
      }
    } finally {
      setBusy(false);
    }
  };

  const dismissWrongKey = () => setWrongKey(null);

  if (!lockedState && !wrongKey) return null;

  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-slate/80 backdrop-blur-sm">
      <div className="max-w-md w-full mx-4 bg-slate border border-paper/20 rounded-lg p-6 shadow-2xl">
        {lockedState && (
          <>
            <h2 className="text-paper font-mono text-lg mb-2">MEMORY LOCKED</h2>
            <p className="text-paper/70 text-sm mb-4">
              Your wallet needs to sign one message to unlock your encrypted memory for this
              session. The backend verifies the signature server-side and keeps only the
              derived key in RAM — never on disk. The signature itself is discarded after the
              key is computed.
            </p>
            <pre className="bg-black/40 text-paper/60 text-xs font-mono p-3 rounded mb-4 whitespace-pre-wrap break-all">
              {lockedState.unlockMessage}
            </pre>
            {error && (
              <p className="text-red-400 text-sm mb-3 font-mono">{error}</p>
            )}
            <button
              onClick={unlock}
              disabled={busy}
              className="w-full bg-paper text-slate font-mono py-2 rounded hover:bg-paper/90 disabled:opacity-50"
            >
              {busy ? 'Waiting for wallet...' : 'Sign to unlock'}
            </button>
          </>
        )}
        {!lockedState && wrongKey && (
          <>
            <h2 className="text-paper font-mono text-lg mb-2">WRONG WALLET</h2>
            <p className="text-paper/70 text-sm mb-4">
              The wallet currently unlocked in this session can't decrypt this data. This
              usually means you're holding the wrong wallet — switch to the one you used to
              create the memory and sign in again.
            </p>
            <p className="text-paper/50 text-xs font-mono mb-4">{wrongKey.error}</p>
            <button
              onClick={dismissWrongKey}
              className="w-full bg-paper text-slate font-mono py-2 rounded hover:bg-paper/90"
            >
              Dismiss
            </button>
          </>
        )}
      </div>
    </div>
  );
}
