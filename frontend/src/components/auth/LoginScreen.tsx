import { useState } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import { ApiError, apiJson } from '../../api/apiFetch';
import { buildSiweMessage } from '../../auth/siwe';
import { connectAndSign } from '../../auth/wallet';
import { getBootstrap, logout, resetForCanonicalIdentity, type AuthIdentity } from '../../auth/session';
import { getUserEntityId } from '../../types';

interface Props {
  queryClient: QueryClient;
  onAuthenticated: (identity: AuthIdentity) => void;
}

export default function LoginScreen({ queryClient, onAuthenticated }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState<AuthIdentity | null>(null);

  const signIn = async () => {
    setBusy(true);
    setError('');
    try {
      const bootstrap = await getBootstrap();
      const { nonce } = await apiJson<{ nonce: string }>('/api/auth/nonce');
      const signed = await connectAndSign((address, chainId) => {
        if (!bootstrap.chain_allowlist.includes(String(chainId))) {
          throw new Error(`Wallet chain ${chainId} is not allowed`);
        }
        return buildSiweMessage({
          domain: bootstrap.domain,
          uri: bootstrap.uri,
          address,
          chainId,
          nonce,
        });
      });
      const identity = await apiJson<AuthIdentity & { entity_id_changed: boolean }>('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: signed.message,
          signature: signed.signature,
          claimed_entity_id: getUserEntityId(),
        }),
      });
      if (identity.entity_id_changed) {
        setPending(identity);
      } else {
        localStorage.setItem('buddies-entity-id', identity.entity_id);
        onAuthenticated(identity);
      }
    } catch (cause) {
      const err = cause as ApiError;
      setError(err.code === 'OWNER_LOCKED' ? 'This Buddies instance belongs to another wallet.' : err.message);
    } finally {
      setBusy(false);
    }
  };

  const acceptCanonical = async () => {
    if (!pending) return;
    await resetForCanonicalIdentity(pending.entity_id, queryClient);
    onAuthenticated(pending);
    setPending(null);
  };

  const cancelCanonical = async () => {
    await logout().catch(() => {});
    setPending(null);
    setError('Sign-in cancelled. Your local identity was not changed.');
  };

  return (
    <main className="min-h-screen grid place-items-center p-6 bg-slate">
      <section className="panel w-full max-w-xl p-6 gap-5">
        <div>
          <p className="font-mono text-xs font-bold text-teal">LOCAL OWNER AUTH</p>
          <h1 className="font-display text-4xl mt-2">Buddies</h1>
          <p className="font-mono text-sm mt-3">
            Your wallet proves who owns this local Buddies instance. The first login may bind your existing local entity ID.
          </p>
        </div>
        {error && <p className="border-2 border-red p-3 text-sm font-bold">{error}</p>}
        <button className="bg-teal border-4 border-ink px-4 py-3 font-bold" disabled={busy} onClick={signIn}>
          {busy ? 'WAITING FOR WALLET...' : 'SIGN IN WITH 0G WALLET'}
        </button>
      </section>
      {pending && (
        <div className="fixed inset-0 bg-black/70 grid place-items-center p-5 z-50">
          <section className="panel max-w-lg p-5 gap-4">
            <h2 className="font-display text-2xl">Use bound identity?</h2>
            <p className="font-mono text-sm">
              This wallet is already bound to <strong>{pending.entity_id}</strong>. Your current browser identity's local memory,
              alerts, and tech profile will remain separate.
            </p>
            <div className="flex gap-3 flex-wrap">
              <button className="bg-teal border-2 border-ink px-3 py-2 font-bold" onClick={acceptCanonical}>CONTINUE</button>
              <button className="bg-paper border-2 border-ink px-3 py-2 font-bold" onClick={cancelCanonical}>CANCEL AND LOG OUT</button>
            </div>
          </section>
        </div>
      )}
    </main>
  );
}
