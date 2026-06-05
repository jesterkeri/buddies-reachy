/**
 * P2.2 — Dev Info tab.
 *
 * Four panels for the user to see what the system actually knows + does:
 *   1. Connected repo at-a-glance + compact recent events (PRs + issues)
 *   2. Agent access matrix (honest — what each agent can/can't do)
 *   3. Tech profile view (calls GET /api/tech-profile)
 *   4. Curated dev news ranked by tech profile (GET /api/dev-news)
 *
 * Lives between INTEL and 0G LEDGER in TopNav. Read-only views; the GitHub
 * repo connector + 0G memory management stay in SETTINGS to avoid churn.
 */

import { useEffect, useState } from 'react';
import { useProjectSession } from '../session/sessionProjectStore';
import {
  getTechProfileSummary,
  getDevNews,
  getDevNewsPreview,
  PreviewStaleError,
  type TechProfileSummary,
  type DevNewsPayload,
  type DevNewsPreview,
} from '../../api/hooks';
import { AGENT_NAMES, getAgentColor } from '../../types';

// ── Agent access matrix (honest static description) ────────────────────
// The TRUTH about what each agent has access to. Update this when new
// real tools land (e.g., Bounty Hunter got Devpost in P3B; Hawk + Radar got
// repo files + diff in P2.1; everyone got persistent memory in Phase 1).

interface AgentAccessRow {
  name: string;
  role: string;
  has: string[];        // real, working capabilities
  hasNot: string[];     // explicit gaps so we don't over-claim
}

const AGENT_ACCESS: AgentAccessRow[] = [
  {
    name: 'Chief',
    role: 'Orchestrator / reprioritization',
    has: [
      'Persistent memory (cross-session recall)',
      'Reprioritizes when Hawk flags a CRITICAL (war-room trigger)',
    ],
    hasNot: ['Direct repo read', 'Live web fetch', 'Voicing to chat (Buddy does that)', 'Task store (planned)'],
  },
  {
    name: 'Hawk',
    role: 'Code review / security',
    has: [
      'Repo metadata (P2.1)',
      'Pinned file bodies (P2.1)',
      'Active diff: branch compare or selected PR (P2.1)',
      'User tech profile (P2.4)',
      'Persistent memory',
    ],
    hasNot: ['Arbitrary file reads (must be pinned)', 'Live CVE feeds (P2.3 planned)'],
  },
  {
    name: 'Radar',
    role: 'Deps / docs / CVEs',
    has: [
      'Repo metadata + pinned files + diff (P2.1)',
      'User tech profile (P2.4)',
      'Persistent memory',
    ],
    hasNot: [
      'Live OSV / GitHub Advisory feed (P2.3 planned)',
      'npm / PyPI registry version lookup (P2.3 planned)',
    ],
  },
  {
    name: 'Bounty Hunter',
    role: 'Opportunities',
    has: [
      'Live Devpost hackathon listings (real fetch, no fabrication)',
      'Persistent memory',
    ],
    hasNot: ['Repo access', 'Tech profile context (off-role for hunting)'],
  },
  {
    name: 'Buddy',
    role: 'Voice / receptionist',
    has: ['Persistent memory', 'Relays the team to the user via voice + chat'],
    hasNot: ['Repo access', 'Live web fetch', 'Specialist tools'],
  },
];

// ── Tiny inline panel chrome (matches SessionPage / SettingsTab style) ──

function PanelHeader({ title, hint, color }: { title: string; hint?: string; color: string }) {
  return (
    <div className="px-4 py-2 border-b-2 border-[--color-ink] flex items-center justify-between" style={{ backgroundColor: '#0a0a0a' }}>
      <span className="font-display text-sm" style={{ color }}>{title}</span>
      {hint && <span className="text-[9px] font-mono text-white/40">{hint}</span>}
    </div>
  );
}

function Panel({ children }: { children: React.ReactNode }) {
  return (
    <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
      {children}
    </div>
  );
}

// ── 1. Connected repo at-a-glance + compact recent events ──────────────

function RepoOverviewPanel() {
  const session = useProjectSession();
  if (!session.repoConnected || !session.repoInfo) {
    return (
      <Panel>
        <PanelHeader title="CONNECTED REPO" color="#2BB6B3" />
        <div className="p-4">
          <p className="text-[11px] font-mono text-white/40">
            No repo connected. Open <strong style={{ color: '#F9D616' }}>SETTINGS</strong> to connect your GitHub
            repo (Hawk &amp; Radar will then have read access to metadata, pinned files,
            and the active diff).
          </p>
        </div>
      </Panel>
    );
  }
  const info = session.repoInfo;
  const lastPushMs = Date.parse(info.lastPush);
  const days = Number.isFinite(lastPushMs) ? Math.max(0, Math.floor((Date.now() - lastPushMs) / 86_400_000)) : null;
  const lastPushLabel = days === null ? '?' : days === 0 ? 'today' : days === 1 ? '1 day ago' : `${days} days ago`;
  const openPrs = session.pullRequests.filter((p) => p.state === 'open');
  const openIssues = session.issues.filter((i) => i.state === 'open');

  return (
    <Panel>
      <PanelHeader title="CONNECTED REPO" hint="read-only summary" color="#2BB6B3" />
      <div className="p-4 space-y-3">
        <div className="flex flex-wrap items-baseline gap-3">
          <span className="font-display text-base text-white">{info.fullName}</span>
          {info.isPrivate && (
            <span className="text-[9px] font-mono font-bold px-1.5 py-0.5 border" style={{ borderColor: '#F9D616', color: '#F9D616' }}>PRIVATE</span>
          )}
          <span className="text-[10px] font-mono text-white/40">{info.language || 'unknown'}</span>
          <span className="text-[10px] font-mono text-white/40">{info.stars} stars</span>
          <span className="text-[10px] font-mono text-white/40">last push: {lastPushLabel}</span>
        </div>
        {info.description && (
          <p className="text-[11px] font-mono text-white/60">{info.description}</p>
        )}
        <div className="grid grid-cols-3 gap-2 text-center">
          <div className="border-2 border-white/10 p-2">
            <div className="font-display text-base" style={{ color: '#22c55e' }}>{session.branches.length}</div>
            <div className="text-[9px] font-mono uppercase text-white/40">branches</div>
          </div>
          <div className="border-2 border-white/10 p-2">
            <div className="font-display text-base" style={{ color: '#E41937' }}>{openIssues.length}</div>
            <div className="text-[9px] font-mono uppercase text-white/40">open issues</div>
          </div>
          <div className="border-2 border-white/10 p-2">
            <div className="font-display text-base" style={{ color: '#a855f7' }}>{openPrs.length}</div>
            <div className="text-[9px] font-mono uppercase text-white/40">open PRs</div>
          </div>
        </div>

        {/* Compact recent events: top 3 PRs + top 3 issues */}
        <div className="grid grid-cols-2 gap-3">
          <div>
            <div className="text-[10px] font-mono uppercase text-white/40 mb-1">recent PRs</div>
            {openPrs.length === 0 && <div className="text-[10px] font-mono text-white/20">none open</div>}
            {openPrs.slice(0, 3).map((pr) => (
              <div key={pr.number} className="text-[10px] font-mono text-white/70 truncate">
                <span className="text-white/30">#{pr.number}</span> {pr.title}
                {pr.draft && <span className="ml-1 text-[8px]" style={{ color: '#F9D616' }}>(draft)</span>}
              </div>
            ))}
          </div>
          <div>
            <div className="text-[10px] font-mono uppercase text-white/40 mb-1">recent issues</div>
            {openIssues.length === 0 && <div className="text-[10px] font-mono text-white/20">none open</div>}
            {openIssues.slice(0, 3).map((issue) => (
              <div key={issue.number} className="text-[10px] font-mono text-white/70 truncate">
                <span className="text-white/30">#{issue.number}</span> {issue.title}
              </div>
            ))}
          </div>
        </div>

        <p className="text-[9px] font-mono text-white/30">
          Manage the connection (PAT, branches, pinned files, diff source) in <strong style={{ color: '#F9D616' }}>SETTINGS</strong>.
        </p>
      </div>
    </Panel>
  );
}

// ── 2. Agent access matrix ─────────────────────────────────────────────

function AgentMatrixPanel() {
  return (
    <Panel>
      <PanelHeader title="AGENT ACCESS MATRIX" hint="real tools + explicit gaps" color="#F9D616" />
      <div className="p-3 space-y-2">
        {AGENT_ACCESS.map((agent) => {
          const color = getAgentColor(agent.name);
          return (
            <div key={agent.name}
                 className="border-2 border-[--color-ink] p-3"
                 style={{ borderLeftWidth: '4px', borderLeftColor: color }}>
              <div className="flex items-center gap-2 mb-2">
                <div className="w-7 h-7 border-2 border-[--color-ink] flex items-center justify-center text-[10px] font-display"
                     style={{ backgroundColor: color, color: '#0a0a0a' }}>
                  {agent.name[0]}
                </div>
                <div>
                  <span className="text-xs font-display text-white tracking-wider">{agent.name.toUpperCase()}</span>
                  <p className="text-[9px] font-mono text-white/40">{agent.role}</p>
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 mt-1">
                <div>
                  <div className="text-[9px] font-mono uppercase mb-1" style={{ color: '#22c55e' }}>has</div>
                  <ul className="space-y-0.5">
                    {agent.has.map((cap) => (
                      <li key={cap} className="text-[10px] font-mono text-white/70 flex gap-1">
                        <span style={{ color: '#22c55e' }}>✓</span> <span>{cap}</span>
                      </li>
                    ))}
                  </ul>
                </div>
                <div>
                  <div className="text-[9px] font-mono uppercase mb-1" style={{ color: '#E41937' }}>can&apos;t (yet)</div>
                  <ul className="space-y-0.5">
                    {agent.hasNot.map((gap) => (
                      <li key={gap} className="text-[10px] font-mono text-white/50 flex gap-1">
                        <span style={{ color: '#E41937' }}>×</span> <span>{gap}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            </div>
          );
        })}
        <p className="text-[9px] font-mono text-white/30 mt-2">
          This list is the ground truth — agents are prompted to be honest about what they can&apos;t do
          rather than fabricate (per the no-fallbacks rule). If you see an agent claim a capability
          not in &quot;has&quot;, that&apos;s a hallucination; report it.
        </p>
        <p className="text-[8px] font-mono text-white/20">
          {AGENT_NAMES.length} agents wired in this build.
        </p>
      </div>
    </Panel>
  );
}

// ── 3. Tech profile view (calls /api/tech-profile) ─────────────────────

function TechProfilePanel() {
  const [data, setData] = useState<TechProfileSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>('');

  const load = async () => {
    setLoading(true);
    setError('');
    try {
      const summary = await getTechProfileSummary();
      setData(summary);
    } catch (e: any) {
      // Codex r1 MAJOR — honest failure state. We DO NOT fall back to an
      // empty payload that would falsely claim "nothing observed".
      setError(e?.message || 'backend unreachable');
      setData(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const isEmpty = !error && !!data && data.deps.length === 0 && data.services.length === 0 && data.languages.length === 0;

  return (
    <Panel>
      <PanelHeader title="TECH PROFILE" hint="observed affinity (not invented expertise)" color="#a855f7" />
      <div className="p-4 space-y-3">
        <div className="flex justify-between items-baseline">
          <p className="text-[10px] font-mono text-white/40">
            Aggregated from {data?.repos_seen ?? 0} connected repo(s). Hawk &amp; Radar see this in every chat send.
          </p>
          <button
            onClick={() => void load()}
            disabled={loading}
            className="px-2 py-0.5 text-[9px] font-display uppercase border-2 border-white/30 text-white/60 hover:text-white hover:border-white transition-all disabled:opacity-30"
          >
            {loading ? '...' : 'REFRESH'}
          </button>
        </div>

        {error && (
          <p className="text-[10px] font-mono" style={{ color: '#E41937' }}>
            ⚠ {error} — couldn&apos;t reach the backend; this is NOT the same as &quot;nothing observed&quot;.
          </p>
        )}

        {!loading && !error && isEmpty && (
          <p className="text-[11px] font-mono text-white/40">
            Nothing observed yet. Connect a repo in SETTINGS — manifests get scanned client-side
            (PAT stays in the browser) and a deps/services/languages snapshot is merged here.
          </p>
        )}

        {/* Languages — small pills */}
        {data && data.languages.length > 0 && (
          <div>
            <div className="text-[10px] font-mono uppercase text-white/40 mb-1">Languages</div>
            <div className="flex flex-wrap gap-1">
              {data.languages.slice(0, 8).map((l) => (
                <span key={l.name} className="text-[10px] font-mono px-2 py-0.5 border border-white/15 text-white/80">
                  {l.name} <span className="text-white/30">({l.repo_count}r)</span>
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Services — split by evidence strength */}
        {data && data.services.length > 0 && (
          <div>
            <div className="text-[10px] font-mono uppercase text-white/40 mb-1">Services</div>
            <div className="space-y-1">
              {data.services.slice(0, 10).map((s) => (
                <div key={s.name} className="flex items-baseline justify-between border border-white/10 px-2 py-1">
                  <div className="flex items-baseline gap-2">
                    <span className="text-[11px] font-mono text-white/80">{s.name}</span>
                    <span className="text-[8px] font-display font-bold px-1 py-0.5 border"
                          style={{ borderColor: s.evidence === 'config' ? '#22c55e' : '#F9D616',
                                   color: s.evidence === 'config' ? '#22c55e' : '#F9D616' }}>
                      {s.evidence === 'config' ? 'CONFIG' : 'DEP-INFERRED'}
                    </span>
                  </div>
                  <span className="text-[9px] font-mono text-white/30">
                    {s.repo_count}r · {s.detected_via.slice(0, 2).join(', ') || '(legacy)'}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Top deps */}
        {data && data.deps.length > 0 && (
          <div>
            <div className="text-[10px] font-mono uppercase text-white/40 mb-1">
              Top dependencies {data.deps_total ? `(${data.deps_total} total)` : ''}
            </div>
            <div className="border border-white/10 max-h-48 overflow-y-auto">
              {data.deps.slice(0, 15).map((d) => (
                <div key={d.key} className="px-2 py-1 border-b border-white/5 last:border-b-0 flex items-baseline justify-between">
                  <span className="text-[10px] font-mono text-white/70 truncate">
                    <span className="text-white/30">{d.ecosystem}:</span>{d.name}
                  </span>
                  <span className="text-[9px] font-mono whitespace-nowrap ml-2">
                    <span className="text-white/40">{d.versions.slice(-2).join(',') || '?'}</span>
                    <span className="text-white/50 ml-2">·</span>
                    <span className="text-white/40 ml-2">{d.repo_count}r</span>
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </Panel>
  );
}

// ── 4. Curated dev news ────────────────────────────────────────────────

function DevNewsPanel() {
  const [preview, setPreview] = useState<DevNewsPreview | null>(null);
  const [data, setData] = useState<DevNewsPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(true);
  const [error, setError] = useState<string>('');
  const [errorKind, setErrorKind] = useState<'unreachable' | 'preview_stale' | null>(null);

  const loadPreview = async () => {
    setPreviewLoading(true);
    try {
      const p = await getDevNewsPreview();
      setPreview(p);
    } catch (e: any) {
      setError(e?.message || 'preview failed');
      setErrorKind('unreachable');
    } finally {
      setPreviewLoading(false);
    }
  };

  // Codex r2 CRITICAL/MAJOR — DO NOT auto-fetch on mount. The preview
  // endpoint computes what WOULD be sent without contacting HN/GitHub;
  // the user must explicitly click Fetch to authorize transmission.
  // Codex r3 MAJOR — fetch carries the preview_token so server can
  // prove transmitted terms matched the disclosure. 409 (PreviewStale)
  // means profile changed since we showed the disclosure; re-preview.
  const fetchNews = async (refresh = false) => {
    let token = preview?.preview_token;
    if (!token) {
      setError('no preview token; re-loading preview');
      setErrorKind('preview_stale');
      await loadPreview();
      return;
    }
    setLoading(true);
    setError('');
    setErrorKind(null);
    try {
      const payload = await getDevNews({ previewToken: token, refresh });
      setData(payload);
    } catch (e: any) {
      if (e instanceof PreviewStaleError) {
        // Profile changed between disclosure and fetch. Re-preview so the
        // user sees the NEW outbound terms before any retry — never silently
        // transmit a different set than the user approved.
        setData(null);
        setError('Your profile changed since you saw the disclosure. New terms shown below — review and click Fetch again.');
        setErrorKind('preview_stale');
        await loadPreview();
      } else {
        setError(e?.message || 'backend unreachable');
        setErrorKind('unreachable');
        setData(null);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadPreview();
  }, []);

  const fetchedLabel = data?.fetched_at
    ? `fetched ${data.cache_age_seconds === 0 ? 'just now' : `${Math.floor(data.cache_age_seconds / 60)}m ago (cached)`}`
    : '';

  const allSourcesFailed = !!data && data.items.length === 0 && data.source_errors.length > 0;
  const hasItems = !!data && data.items.length > 0;
  const noProfile = (!!data && data.terms_used.length === 0) || (!!preview && preview.terms_used.length === 0);
  const hasAllowedTerms = (preview?.terms_used.length || 0) > 0;

  return (
    <Panel>
      <PanelHeader title="CURATED DEV NEWS" hint={fetchedLabel || 'opt-in fetch from HN + GitHub'} color="#1f6feb" />
      <div className="p-4 space-y-3">
        <p className="text-[10px] font-mono text-white/40">
          Hacker News + GitHub Search are keyless PUBLIC services; query terms are visible to them.
          Nothing is sent until you click <strong style={{ color: '#1f6feb' }}>FETCH NEWS</strong>.
        </p>

        {/* Codex r2 CRITICAL — the preview shows what WOULD be transmitted
            BEFORE the user authorizes the call. Renders on mount; fetch
            only fires on explicit click. */}
        {previewLoading && (
          <p className="text-[10px] font-mono text-white/30">Loading outbound-term preview...</p>
        )}

        {!previewLoading && preview && (
          <div className="border-2 p-2"
               style={{ borderColor: '#F9D616', backgroundColor: 'rgba(249,214,22,0.06)' }}>
            <div className="text-[10px] font-mono" style={{ color: '#F9D616' }}>
              ⚠ If you fetch, these terms will be transmitted to Hacker News + GitHub:
            </div>
            <div className="text-[10px] font-mono mt-1">
              {preview.terms_used.length === 0 ? (
                <span className="text-white/40">(none — your profile is empty or no entry matched our public-term allowlist)</span>
              ) : (
                preview.terms_used.map((t, i) => (
                  <span key={t.term}>
                    <span style={{ color: '#a855f7' }}>{t.term}</span>
                    {t.kind && <span className="text-white/30 text-[8px]"> [{t.kind}]</span>}
                    {i < preview.terms_used.length - 1 ? ', ' : ''}
                  </span>
                ))
              )}
            </div>
            {preview.suppressed_term_count > 0 && (
              <div className="text-[9px] font-mono text-white/40 mt-1">
                {preview.suppressed_term_count} profile entry/entries were withheld
                because they aren&apos;t in our public-term allowlist. This covers internal
                package names (intentional privacy filter) but also some public-but-niche
                tech (e.g. bun, deno, htmx) we just haven&apos;t added yet.
              </div>
            )}
          </div>
        )}

        <div className="flex gap-2">
          <button
            onClick={() => void fetchNews(false)}
            disabled={loading || !hasAllowedTerms}
            className="px-3 py-1 text-[10px] font-display uppercase border-2 transition-all disabled:opacity-30"
            style={{ backgroundColor: '#1f6feb', borderColor: '#0a0a0a', color: 'white',
                     boxShadow: '2px 2px 0px #0a0a0a' }}
          >
            {loading ? '...' : data ? 'FETCH AGAIN' : 'FETCH NEWS'}
          </button>
          {data && (
            <button
              onClick={() => void fetchNews(true)}
              disabled={loading}
              className="px-2 py-1 text-[9px] font-display uppercase border-2 border-white/30 text-white/60 hover:text-white hover:border-white transition-all disabled:opacity-30"
              title="Bypass the 15-min cache"
            >
              REFRESH
            </button>
          )}
        </div>

        {error && errorKind === 'unreachable' && (
          <p className="text-[10px] font-mono" style={{ color: '#E41937' }}>
            ⚠ {error} — couldn&apos;t reach the backend.
          </p>
        )}

        {error && errorKind === 'preview_stale' && (
          <p className="text-[10px] font-mono" style={{ color: '#F9D616' }}>
            {error}
          </p>
        )}

        {data && !error && data.source_errors.length > 0 && (
          <p className="text-[10px] font-mono" style={{ color: '#F9D616' }}>
            ⚠ Source errors: {data.source_errors.join(', ')}. {hasItems
              ? 'Showing only what successfully fetched (no fabrication).'
              : 'No items returned from either source — try REFRESH later (no fabrication).'}
          </p>
        )}

        {!loading && !error && noProfile && !data && (
          <p className="text-[11px] font-mono text-white/40">
            No allowlisted profile terms yet. Connect a repo whose stack matches a well-known
            framework / language / service (Next, React, TypeScript, Supabase, etc.) so we can
            rank news against it.
          </p>
        )}

        {!loading && !error && data && data.items.length === 0 && !noProfile && !allSourcesFailed && (
          <p className="text-[11px] font-mono text-white/40">
            No items in the last 7 days that mentioned any of your profile terms. Both sources
            responded but had nothing relevant.
          </p>
        )}

        <div className="space-y-1">
          {data?.items.map((item, idx) => {
            const ageDays = item.posted_at ? Math.max(0, Math.floor((Date.now() / 1000 - item.posted_at) / 86_400)) : null;
            const ageLabel = ageDays === null ? '' : ageDays === 0 ? 'today' : `${ageDays}d ago`;
            const sourceColor = item.source === 'hn' ? '#ff6600' : '#F9D616';
            return (
              <a key={`${item.url}-${idx}`} href={item.url} target="_blank" rel="noopener noreferrer"
                 className="block border border-white/10 px-2 py-1.5 hover:border-white/30 transition-colors">
                <div className="flex items-baseline gap-2">
                  <span className="text-[8px] font-display font-bold px-1 py-0.5 border"
                        style={{ borderColor: sourceColor, color: sourceColor }}>
                    {item.source === 'hn' ? 'HN' : 'GH'}
                  </span>
                  <span className="text-[11px] font-mono text-white/80 flex-1 truncate">{item.title}</span>
                </div>
                <div className="flex items-baseline gap-2 mt-1 text-[9px] font-mono text-white/30">
                  <span>{ageLabel}</span>
                  {item.source === 'hn' && item.points != null && <span>· {item.points} pts · {item.comments} comments</span>}
                  {item.source === 'github' && item.stars != null && <span>· {item.stars} stars · {item.language}</span>}
                  <span className="ml-auto">
                    matched: {item.profile_matches.map((m) => (
                      <span key={m} style={{ color: '#a855f7' }}>{m} </span>
                    ))}
                  </span>
                </div>
              </a>
            );
          })}
        </div>
      </div>
    </Panel>
  );
}

// ── DevInfoTab ──────────────────────────────────────────────────────────

export default function DevInfoTab() {
  return (
    <div className="h-full overflow-y-auto p-3">
      {/* Header banner — short and informational */}
      <div className="panel p-3 mb-4 border-2 border-[--color-ink]" style={{ backgroundColor: '#a855f7' }}>
        <p className="font-display text-lg text-[--color-ink]">DEV INFO</p>
        <p className="text-[10px] font-mono text-[--color-ink]/70 mt-0.5">
          What the team knows about you + what they can do with it.
        </p>
      </div>

      <div className="space-y-4">
        <RepoOverviewPanel />
        <AgentMatrixPanel />
        <TechProfilePanel />
        <DevNewsPanel />
      </div>
    </div>
  );
}
