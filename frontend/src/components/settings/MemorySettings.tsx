import { useState, useEffect, useCallback } from 'react';
import { getStoredSessions, recallMemory, forgetStoredSession, type StoredSession } from '../../api/hooks';
import { getAgentColor } from '../../types';

// Settings > 0G MEMORY. The clean replacement for the old (hidden) provider/
// key-config Settings page — this app runs all-0G with bundled inference, so
// there is intentionally NO bring-your-own-key UI here. This panel surfaces the
// persistent memory layer: recall on demand, and forget any stored session.
export default function MemorySettings() {
  const [sessions, setSessions] = useState<StoredSession[]>([]);
  const [failed, setFailed] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [recalling, setRecalling] = useState(false);
  const [recap, setRecap] = useState<string>('');

  const refresh = useCallback(async () => {
    setLoading(true);
    const { sessions, decrypt_failed } = await getStoredSessions();
    setSessions(sessions);
    setFailed(decrypt_failed || []);
    setLoading(false);
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  const onRecall = async () => {
    setRecalling(true);
    const res = await recallMemory();
    setRecap(res.text || '');
    setSessions(res.sessions || []);
    setRecalling(false);
  };

  const onForget = async (sessionId: string) => {
    await forgetStoredSession(sessionId);
    setSessions((prev) => prev.filter((s) => s.session_id !== sessionId));
  };

  return (
    <div className="h-full flex flex-col overflow-hidden">
      <div className="flex-1 overflow-y-auto p-6">
        <div style={{ maxWidth: 880, margin: '0 auto' }} className="space-y-4">

          {/* Header */}
          <div className="panel p-3 border-2 border-[--color-ink] flex items-center justify-between" style={{ backgroundColor: '#2BB6B3' }}>
            <div>
              <p className="font-display text-lg text-[--color-ink]">0G STORAGE · MEMORY</p>
              <p className="text-[10px] font-mono text-[--color-ink]/70 mt-0.5">
                Sessions are saved to 0G storage as encrypted notes. The team recalls the last 7 days so they pick up where you left off.
              </p>
            </div>
            <button
              onClick={onRecall}
              disabled={recalling}
              className="px-4 py-2 font-display text-sm uppercase border-2 border-[--color-ink] transition-all hover:translate-x-[2px] hover:translate-y-[2px] hover:shadow-none disabled:opacity-50"
              style={{ backgroundColor: '#F9D616', color: '#0a0a0a', boxShadow: '3px 3px 0px #0a0a0a' }}
            >
              {recalling ? 'RECALLING…' : '🔵 0G RECALL'}
            </button>
          </div>

          {/* Recap from the last recall press */}
          {recap && (
            <div className="border-2 border-[--color-ink] p-3" style={{ backgroundColor: '#1a1d27', borderLeftWidth: 5, borderLeftColor: getAgentColor('Chief') }}>
              <p className="font-display text-xs tracking-wider mb-1" style={{ color: getAgentColor('Chief') }}>CHIEF · RECALL</p>
              <p className="text-[12px] font-mono text-white/80 whitespace-pre-line">{recap}</p>
            </div>
          )}

          {/* Decrypt-failure notice (honest) */}
          {failed.length > 0 && (
            <div className="border-2 border-[#E41937] p-2.5" style={{ backgroundColor: 'rgba(228,25,55,0.1)' }}>
              <p className="text-[11px] font-mono" style={{ color: '#E41937' }}>
                {failed.length} session{failed.length !== 1 ? 's' : ''} couldn’t be decrypted (skipped — nothing lost from the others).
              </p>
            </div>
          )}

          {/* Stored sessions */}
          <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden">
            <div className="px-3 py-2 border-b-2 border-[--color-ink] flex items-center justify-between" style={{ backgroundColor: '#0a0a0a' }}>
              <span className="font-display text-sm" style={{ color: '#F9D616' }}>STORED SESSIONS · LAST 7 DAYS</span>
              <span className="text-[10px] font-mono text-white/40">{sessions.length} saved</span>
            </div>

            <div className="p-2 space-y-2" style={{ backgroundColor: '#14171f' }}>
              {loading ? (
                <p className="text-[11px] font-mono text-white/40 p-2">Reading 0G storage…</p>
              ) : sessions.length === 0 ? (
                <p className="text-[11px] font-mono text-white/40 p-2">
                  Nothing stored yet. Finish a session (END) and it’ll appear here for next time.
                </p>
              ) : (
                sessions.map((s) => (
                  <div key={s.session_id} className="border-2 border-white/10 p-2.5" style={{ backgroundColor: '#1a1d27' }}>
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-[11px] font-display text-white tracking-wider">{s.date}</span>
                          {(s.topics || []).map((t) => (
                            <span key={t} className="text-[8px] font-mono px-1.5 py-0.5 border border-white/20 text-white/60">{t}</span>
                          ))}
                        </div>
                        <p className="text-[11px] font-mono text-white/70 mt-1">{s.brief || '(no brief)'}</p>
                        <div className="flex items-center gap-1 mt-1.5">
                          {(s.agents || []).map((a) => (
                            <span
                              key={a}
                              title={a}
                              className="w-4 h-4 border border-[--color-ink] flex items-center justify-center text-[8px] font-display"
                              style={{ backgroundColor: getAgentColor(a), color: '#0a0a0a' }}
                            >
                              {a[0]}
                            </span>
                          ))}
                        </div>
                      </div>
                      <button
                        onClick={() => onForget(s.session_id)}
                        className="shrink-0 px-2 py-1 text-[9px] font-display uppercase border-2 border-[#E41937] transition-all hover:bg-[#E41937] hover:text-white"
                        style={{ color: '#E41937', backgroundColor: 'rgba(228,25,55,0.1)' }}
                      >
                        FORGET
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>

          <p className="text-[9px] font-mono text-white/30 text-center">
            Forget = true delete. The note is removed from 0G storage and the team stops recalling it. This cannot be undone.
          </p>
        </div>
      </div>
    </div>
  );
}
