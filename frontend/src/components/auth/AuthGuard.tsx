import { useEffect, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import LoginScreen from './LoginScreen';
import { getMe, demoSession, type AuthIdentity } from '../../auth/session';

export default function AuthGuard({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    // #93 shared-demo: try the no-wallet entry, then check identity. On a demo
    // backend (BUDDIES_DEMO=1) demoSession mints a session and getMe succeeds ->
    // straight into the app, no wallet wall. On a normal backend demoSession
    // 404s harmlessly and getMe fails -> the wallet login. The BACKEND flag is
    // the single source of truth (no build-time flag a TS cast can strip).
    const enter = async (): Promise<AuthIdentity | null> => {
      try { await demoSession(); } catch { /* not a demo backend — ignore */ }
      try {
        const me = await getMe();
        // CRITICAL: sync the frontend's stored entity id to the AUTHENTICATED
        // one. User-scoped endpoints (alerts, memory, tech-profile, AND
        // session-event which fires the standup) take a user_id param and the
        // backend 403s it unless it equals the session entity. The wallet flow
        // syncs this via resetForCanonicalIdentity; the demo flow must too, or
        // the standup never fires and Alerts/Memory 403.
        if (me?.entity_id) localStorage.setItem('buddies-entity-id', me.entity_id);
        return me;
      } catch { return null; }
    };
    enter().then((id) => { if (active) { setIdentity(id); setLoading(false); } });
    // SELF-HEALING: a 401 anywhere (the task poller after a stray sign-out, or a
    // transient drop) fires this. In the demo, re-mint and re-enter so a judge is
    // NEVER stranded at the wallet wall; only fall to login if re-entry fails
    // (i.e. a normal backend, where demoSession 404s and getMe 401s).
    const requireAuth = () => { enter().then((id) => { if (active) setIdentity(id); }); };
    window.addEventListener('buddies-auth-required', requireAuth);
    return () => { active = false; window.removeEventListener('buddies-auth-required', requireAuth); };
  }, []);

  if (loading) return <div className="min-h-screen grid place-items-center bg-slate text-paper font-mono">STARTING...</div>;
  if (!identity) return <LoginScreen queryClient={queryClient} onAuthenticated={setIdentity} />;
  return children;
}
