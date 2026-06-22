import { useEffect, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import LoginScreen from './LoginScreen';
import { getMe, demoSession, type AuthIdentity } from '../../auth/session';

export default function AuthGuard({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const boot = async () => {
      // #93 shared-demo: ALWAYS try the no-wallet demo entry on boot, then check
      // identity. On a demo backend (BUDDIES_DEMO=1) this mints a session and
      // getMe() then succeeds -> straight into the app, no wallet wall. On a
      // normal backend it 404s harmlessly and we fall through to the wallet
      // login. The BACKEND's flag is the single source of truth — no build-time
      // env flag to bake (which a TS cast can silently strip from the bundle).
      try { await demoSession(); } catch { /* not a demo backend — ignore */ }
      try {
        setIdentity(await getMe());
      } catch {
        setIdentity(null);
      } finally {
        setLoading(false);
      }
    };
    boot();
    const requireAuth = () => setIdentity(null);
    window.addEventListener('buddies-auth-required', requireAuth);
    return () => window.removeEventListener('buddies-auth-required', requireAuth);
  }, []);

  if (loading) return <div className="min-h-screen grid place-items-center bg-slate text-paper font-mono">STARTING...</div>;
  if (!identity) return <LoginScreen queryClient={queryClient} onAuthenticated={setIdentity} />;
  return children;
}
