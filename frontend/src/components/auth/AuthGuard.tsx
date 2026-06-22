import { useEffect, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import LoginScreen from './LoginScreen';
import { getMe, isDemoMode, demoSession, type AuthIdentity } from '../../auth/session';

export default function AuthGuard({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const boot = async () => {
      // #93 shared-demo: mint the no-wallet session BEFORE checking identity so a
      // judge lands straight in the app. If the backend isn't in demo mode the
      // mint 404s and we fall through to the normal getMe()/login path.
      if (isDemoMode()) {
        try { await demoSession(); } catch { /* fall back to login */ }
      }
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

  if (loading) return <div className="min-h-screen grid place-items-center bg-slate text-paper font-mono">{isDemoMode() ? 'STARTING DEMO...' : 'CHECKING OWNER SESSION...'}</div>;
  if (!identity) return <LoginScreen queryClient={queryClient} onAuthenticated={setIdentity} />;
  return children;
}
