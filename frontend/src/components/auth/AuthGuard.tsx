import { useEffect, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import LoginScreen from './LoginScreen';
import { getMe, type AuthIdentity } from '../../auth/session';

export default function AuthGuard({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    getMe().then(setIdentity).catch(() => setIdentity(null)).finally(() => setLoading(false));
    const requireAuth = () => setIdentity(null);
    window.addEventListener('buddies-auth-required', requireAuth);
    return () => window.removeEventListener('buddies-auth-required', requireAuth);
  }, []);

  if (loading) return <div className="min-h-screen grid place-items-center bg-slate text-paper font-mono">CHECKING OWNER SESSION...</div>;
  if (!identity) return <LoginScreen queryClient={queryClient} onAuthenticated={setIdentity} />;
  return children;
}
