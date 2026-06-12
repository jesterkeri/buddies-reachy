import { useState } from 'react';
import {
  useProjectSession,
  setGithubToken,
  setRepoUrl,
  connectRepo,
  disconnectRepo,
  switchBranch,
  fetchDirectory,
  fetchFileContent,
  pinFile,
  unpinFile,
  clearPinned,
  pinnedDispatchStats,
  setDiffSource,
  refreshDiff,
  type FileEntry,
  type PinnedFile,
} from './sessionProjectStore';
import { getAgentColor } from '../../types';

// The agents that receive connected-repo context in chat (must match the
// backend's REPO_ACCESS_AGENTS gate in api.py).
const REPO_AGENTS: { name: string; role: string }[] = [
  { name: 'Hawk', role: 'Code review / security' },
  { name: 'Radar', role: 'Deps / docs / CVEs' },
];

function timeAgo(dateStr: string): string {
  const diff = Date.now() - new Date(dateStr).getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

export default function SessionPage() {
  const session = useProjectSession();
  const [showToken, setShowToken] = useState(false);

  return (
        <div className="space-y-4">

          {/* Header */}
          <div className="panel p-3 border-2 border-[--color-ink]" style={{ backgroundColor: '#2BB6B3' }}>
            <p className="font-display text-lg text-[--color-ink]">PROJECT SESSION</p>
            <p className="text-[10px] font-mono text-[--color-ink]/60 mt-0.5">
              Connect a GitHub repo — Hawk &amp; Radar get read-only access
            </p>
          </div>

          {/* GitHub Connection Card */}
          <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#0d1117' }}>
            <div className="px-4 py-3 border-b-2 border-[--color-ink] flex items-center justify-between" style={{ backgroundColor: '#161b22' }}>
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 border-2 border-[--color-ink] flex items-center justify-center text-sm" style={{ backgroundColor: '#1f6feb', boxShadow: '2px 2px 0px #0a0a0a' }}>
                  G
                </div>
                <div>
                  <span className="font-display text-sm text-white tracking-wider">GITHUB</span>
                  {session.repoConnected && (
                    <span className="ml-2 text-[8px] font-mono font-bold px-1.5 py-0.5 bg-[#22c55e] text-[#0a0a0a] border border-[--color-ink]">
                      CONNECTED
                    </span>
                  )}
                  <p className="text-[9px] font-mono text-white/40">
                    {session.repoConnected ? session.repoInfo?.fullName : 'Connect your repository'}
                  </p>
                </div>
              </div>
              {session.repoConnected && (
                <button
                  onClick={disconnectRepo}
                  className="px-2 py-0.5 text-[9px] font-display uppercase border-2 border-[#E41937] hover:bg-[#E41937] hover:text-white transition-all"
                  style={{ color: '#E41937' }}
                >
                  DISCONNECT
                </button>
              )}
            </div>

            {!session.repoConnected && (
              <div className="px-5 py-5 space-y-4">
                {/* How it works */}
                <div className="p-4 border-2" style={{ borderColor: '#1f6feb', backgroundColor: 'rgba(31,111,235,0.08)' }}>
                  <p className="font-display text-sm mb-2" style={{ color: '#1f6feb' }}>HOW IT WORKS</p>
                  <ol className="space-y-2 text-sm font-mono text-white/70 list-decimal pl-4">
                    <li>Create a <strong style={{ color: '#F9D616' }}>fine-grained Personal Access Token</strong> on GitHub, scoped to ONE repo, read-only</li>
                    <li>Paste your token and repository URL below</li>
                    <li>Click <strong style={{ color: '#1f6feb' }}>Connect Repo</strong> — Hawk &amp; Radar get read-only access</li>
                    <li>Browse the file tree, pin files for Hawk &amp; Radar to review, and pick a diff source (branch or PR)</li>
                  </ol>
                  <details className="mt-3" open>
                    <summary className="text-xs font-mono cursor-pointer hover:text-white/70" style={{ color: '#1f6feb' }}>
                      How to create a fine-grained token (safe: single repo, read-only, expires)
                    </summary>
                    <ol className="mt-2 space-y-1.5 pl-4 text-xs font-mono text-white/50 list-decimal">
                      <li>Go to <strong>GitHub.com</strong> &gt; click your avatar &gt; <strong>Settings</strong></li>
                      <li>Scroll down to <strong>Developer settings</strong> &gt; <strong>Personal access tokens</strong> &gt; <strong>Fine-grained tokens</strong></li>
                      <li>Click <strong>"Generate new token"</strong>, name it like <strong>"Buddies"</strong>, set <strong>Expiration</strong> (7–30 days)</li>
                      <li>Repository access: <strong>Only select repositories</strong> &gt; pick the ONE repo you want to connect</li>
                      <li>Repository permissions — set these three to <strong>Read-only</strong>: <strong>Contents</strong>, <strong>Issues</strong>, <strong>Pull requests</strong></li>
                      <li>Click <strong>Generate token</strong> and copy it (starts with <code className="px-1 bg-white/10">github_pat_</code>)</li>
                    </ol>
                    <p className="mt-2 pl-4 text-xs font-mono" style={{ color: '#E41937' }}>
                      Avoid classic tokens with the <strong>repo</strong> scope — they grant read/write to ALL your
                      repositories (private included). A scoped read-only token is worth little to an attacker — at
                      worst it can read that one repo until it expires; a classic repo-scope token is your whole
                      GitHub account.
                    </p>
                  </details>
                </div>

                {/* PAT input */}
                <div>
                  <label className="text-xs font-mono font-bold uppercase tracking-wider text-white/40 block mb-1.5">
                    PERSONAL ACCESS TOKEN
                  </label>
                  <div className="flex gap-2">
                    <input
                      type={showToken ? 'text' : 'password'}
                      value={session.githubToken}
                      onChange={(e) => setGithubToken(e.target.value)}
                      placeholder="github_pat_xxxxxxxxxxxxxxxxxxxx"
                      className="flex-1 px-3 py-2 text-sm font-mono border-2 border-white/15 bg-black/30 text-white placeholder-white/20 focus:outline-none focus:border-[#1f6feb] rounded"
                    />
                    <button
                      onClick={() => setShowToken(!showToken)}
                      className="px-3 text-xs font-mono font-bold border-2 border-white/15 text-white/40 hover:text-white hover:border-white/30 transition-colors"
                    >
                      {showToken ? 'HIDE' : 'SHOW'}
                    </button>
                  </div>
                </div>

                {/* Repo URL input */}
                <div>
                  <label className="text-xs font-mono font-bold uppercase tracking-wider text-white/40 block mb-1.5">
                    REPOSITORY URL
                  </label>
                  <input
                    type="text"
                    value={session.repoUrl}
                    onChange={(e) => setRepoUrl(e.target.value)}
                    placeholder="https://github.com/owner/repo"
                    className="w-full px-3 py-2 text-sm font-mono border-2 border-white/15 bg-black/30 text-white placeholder-white/20 focus:outline-none focus:border-[#1f6feb] rounded"
                  />
                </div>

                {/* Error */}
                {session.error && (
                  <p className="text-sm font-mono" style={{ color: '#E41937' }}>{session.error}</p>
                )}

                {/* Connect button */}
                <button
                  onClick={connectRepo}
                  disabled={session.loading || !session.githubToken || !session.repoUrl}
                  className="w-full py-3 font-display text-base uppercase border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] hover:shadow-[1px_1px_0px_var(--color-ink)] hover:translate-x-[2px] hover:translate-y-[2px] disabled:opacity-30 disabled:cursor-not-allowed transition-all"
                  style={{ backgroundColor: '#1f6feb', color: 'white' }}
                >
                  {session.loading ? 'CONNECTING...' : 'CONNECT REPO'}
                </button>
              </div>
            )}
          </div>

          {/* Connected: Repo Overview */}
          {session.repoConnected && session.repoInfo && (
            <>
              {/* Repo Info Card */}
              <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                  <span className="font-display text-sm" style={{ color: '#F9D616' }}>REPO OVERVIEW</span>
                </div>
                <div className="p-4 space-y-3">
                  <div className="flex items-center gap-4 flex-wrap">
                    <span className="text-sm font-display text-white">{session.repoInfo.fullName}</span>
                    {session.repoInfo.isPrivate && (
                      <span className="text-[8px] font-mono font-bold px-1.5 py-0.5 border" style={{ borderColor: '#F9D616', color: '#F9D616' }}>PRIVATE</span>
                    )}
                    <span className="text-[10px] font-mono text-white/40">{session.repoInfo.language}</span>
                    <span className="text-[10px] font-mono text-white/40">{session.repoInfo.stars} stars</span>
                    <span className="text-[10px] font-mono text-white/40">Last push: {timeAgo(session.repoInfo.lastPush)}</span>
                  </div>
                  {session.repoInfo.description && (
                    <p className="text-[11px] font-mono text-white/60">{session.repoInfo.description}</p>
                  )}
                </div>
              </div>

              {/* Branches */}
              {session.branches.length > 0 && (
                <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                  <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                    <span className="font-display text-sm" style={{ color: '#22c55e' }}>BRANCHES</span>
                    <span className="text-xs font-mono text-white/30 ml-2">{session.branches.length}</span>
                  </div>
                  <div className="p-3 flex flex-wrap gap-2">
                    {session.branches.map((b) => {
                      const isActive = session.activeBranch
                        ? session.activeBranch === b.name
                        : b.isDefault;
                      return (
                        <button
                          key={b.name}
                          onClick={() => switchBranch(b.name)}
                          className="text-xs font-mono px-2.5 py-1 border-2 cursor-pointer hover:opacity-80 transition-all"
                          style={{
                            borderColor: isActive ? '#F9D616' : b.isDefault ? '#22c55e' : 'rgba(255,255,255,0.15)',
                            color: isActive ? '#F9D616' : b.isDefault ? '#22c55e' : 'rgba(255,255,255,0.6)',
                            backgroundColor: isActive ? 'rgba(249,214,22,0.15)' : b.isDefault ? 'rgba(34,197,94,0.05)' : 'transparent',
                            boxShadow: isActive ? '2px 2px 0px #0a0a0a' : 'none',
                          }}
                        >
                          {b.name}{b.isDefault ? ' (default)' : ''}{b.isProtected ? ' 🔒' : ''}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* P2.1 — Diff Source (Branch compare vs PR) */}
              <DiffSourcePanel />

              {/* P2.1 — Pinned files for Hawk + Radar */}
              <PinnedFilesPanel />

              {/* File Tree */}
              {session.fileTree.length > 0 && (
                <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                  <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                    <span className="font-display text-sm" style={{ color: '#2BB6B3' }}>FILE TREE</span>
                  </div>
                  <div className="p-3">
                    <FileTreeView entries={session.fileTree} depth={0} />
                  </div>
                </div>
              )}

              {/* Two column: Issues + PRs */}
              <div className="grid grid-cols-2 gap-4">
                {/* Open Issues */}
                <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                  <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                    <span className="font-display text-sm" style={{ color: '#E41937' }}>OPEN ISSUES</span>
                    <span className="text-[9px] font-mono text-white/30 ml-2">{session.issues.length}</span>
                  </div>
                  <div className="p-2 space-y-1 max-h-60 overflow-y-auto">
                    {session.issues.length === 0 && (
                      <p className="text-[10px] font-mono text-white/20 text-center py-4">No open issues</p>
                    )}
                    {session.issues.map((issue) => (
                      <div key={issue.number} className="px-2 py-1.5 border border-white/5 hover:border-white/15 transition-colors">
                        <div className="flex items-baseline gap-2">
                          <span className="text-[9px] font-mono text-white/30">#{issue.number}</span>
                          <span className="text-[11px] font-mono text-white/80">{issue.title}</span>
                        </div>
                        <div className="flex items-center gap-2 mt-0.5">
                          {issue.labels.map((l) => (
                            <span key={l} className="text-[8px] font-mono px-1 py-0.5 border border-white/15 text-white/40">{l}</span>
                          ))}
                          <span className="text-[8px] font-mono text-white/20 ml-auto">{timeAgo(issue.createdAt)}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Recent PRs */}
                <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                  <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                    <span className="font-display text-sm" style={{ color: '#a855f7' }}>PULL REQUESTS</span>
                    <span className="text-[9px] font-mono text-white/30 ml-2">{session.pullRequests.length}</span>
                  </div>
                  <div className="p-2 space-y-1 max-h-60 overflow-y-auto">
                    {session.pullRequests.length === 0 && (
                      <p className="text-[10px] font-mono text-white/20 text-center py-4">No pull requests</p>
                    )}
                    {session.pullRequests.map((pr) => (
                      <div key={pr.number} className="px-2 py-1.5 border border-white/5 hover:border-white/15 transition-colors">
                        <div className="flex items-baseline gap-2">
                          <span className="text-[9px] font-mono text-white/30">#{pr.number}</span>
                          <span className="text-[11px] font-mono text-white/80">{pr.title}</span>
                        </div>
                        <div className="flex items-center gap-2 mt-0.5">
                          <span className="text-[8px] font-mono px-1 py-0.5 border" style={{
                            borderColor: pr.state === 'open' ? '#22c55e' : '#a855f7',
                            color: pr.state === 'open' ? '#22c55e' : '#a855f7',
                          }}>
                            {pr.draft ? 'DRAFT' : pr.state.toUpperCase()}
                          </span>
                          <span className="text-[8px] font-mono text-white/20">by {pr.author}</span>
                          <span className="text-[8px] font-mono text-white/20 ml-auto">{timeAgo(pr.createdAt)}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              {/* README Preview */}
              {session.readme && (
                <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                  <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                    <span className="font-display text-sm text-white">README.md</span>
                  </div>
                  <div className="p-4 max-h-80 overflow-y-auto">
                    <pre className="text-[11px] font-mono text-white/60 whitespace-pre-wrap">{session.readme}</pre>
                  </div>
                </div>
              )}

              {/* Agent Access — only the two code-facing agents read the repo */}
              <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
                <div className="px-4 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: '#0a0a0a' }}>
                  <span className="font-display text-sm" style={{ color: '#F9D616' }}>AGENT ACCESS</span>
                  <span className="text-[9px] font-mono text-white/30 ml-2">read-only</span>
                </div>
                <div className="p-3 space-y-2">
                  {REPO_AGENTS.map(({ name, role }) => (
                    <div
                      key={name}
                      className="flex items-center justify-between px-3 py-2 border-2 border-[--color-ink]"
                      style={{ borderLeftWidth: '4px', borderLeftColor: getAgentColor(name) }}
                    >
                      <div className="flex items-center gap-2">
                        <div
                          className="w-7 h-7 border-2 border-[--color-ink] flex items-center justify-center text-[10px] font-display"
                          style={{ backgroundColor: getAgentColor(name), color: '#0a0a0a' }}
                        >
                          {name[0]}
                        </div>
                        <div>
                          <span className="text-xs font-display text-white tracking-wider">{name.toUpperCase()}</span>
                          <p className="text-[8px] font-mono text-white/30">{role}</p>
                        </div>
                      </div>
                      <span className="text-[9px] font-mono font-bold px-2 py-0.5 border-2 border-[--color-ink]" style={{ backgroundColor: '#22c55e', color: '#0a0a0a' }}>
                        READ
                      </span>
                    </div>
                  ))}
                  <p className="text-[10px] font-mono text-white/30 mt-1">
                    Hawk &amp; Radar receive repo metadata on every chat send, plus any pinned file bodies and the active diff (branch or selected PR).
                    Chief relays their findings; Bounty Hunter and Buddy don&apos;t get repo access.
                  </p>
                </div>
              </div>
            </>
          )}
        </div>
  );
}

// ── Expandable File Tree ──

function FileTreeView({ entries, depth }: { entries: FileEntry[]; depth: number }) {
  return (
    <div style={{ paddingLeft: depth > 0 ? 16 : 0 }}>
      {entries.map((entry) => (
        <FileTreeItem key={entry.path} entry={entry} depth={depth} />
      ))}
    </div>
  );
}

function FileTreeItem({ entry, depth }: { entry: FileEntry; depth: number }) {
  const session = useProjectSession();
  const [expanded, setExpanded] = useState(false);
  const [children, setChildren] = useState<FileEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [fileContent, setFileContent] = useState<string | null>(null);
  const [pinning, setPinning] = useState(false);

  const isPinned = entry.type === 'file' && session.pinnedFiles.some((f) => f.path === entry.path);

  const handleClick = async () => {
    if (entry.type === 'dir') {
      if (expanded) {
        setExpanded(false);
        return;
      }
      if (children.length === 0) {
        setLoading(true);
        const entries = await fetchDirectory(entry.path);
        setChildren(entries);
        setLoading(false);
      }
      setExpanded(true);
    } else {
      // Toggle file content preview
      if (fileContent !== null) {
        setFileContent(null);
        return;
      }
      if (entry.size && entry.size > 100000) return; // Skip large files
      setLoading(true);
      const content = await fetchFileContent(entry.path);
      setFileContent(content.slice(0, 2000)); // First 2000 chars
      setLoading(false);
    }
  };

  const handlePinClick = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (isPinned) {
      unpinFile(entry.path);
      return;
    }
    setPinning(true);
    await pinFile(entry.path);
    setPinning(false);
  };

  const icon = entry.type === 'dir' ? (expanded ? '📂' : '📁') : '📄';

  return (
    <div>
      <div
        onClick={handleClick}
        className="flex items-center gap-2 px-2 py-1 cursor-pointer hover:bg-white/5 transition-colors rounded"
      >
        <span className="text-sm">{icon}</span>
        <span className="text-xs font-mono" style={{ color: entry.type === 'dir' ? '#2BB6B3' : 'rgba(255,255,255,0.6)' }}>
          {entry.name}
        </span>
        {entry.type === 'file' && entry.size && (
          <span className="text-[9px] font-mono text-white/20 ml-auto">
            {entry.size > 1024 ? `${(entry.size / 1024).toFixed(1)}KB` : `${entry.size}B`}
          </span>
        )}
        {entry.type === 'file' && (
          <button
            onClick={handlePinClick}
            disabled={pinning || (!isPinned && (entry.size || 0) > 100000)}
            className="text-[8px] font-display font-bold px-1.5 py-0.5 border-2 border-[--color-ink] transition-all disabled:opacity-30 disabled:cursor-not-allowed"
            style={{
              backgroundColor: isPinned ? '#F9D616' : 'transparent',
              color: isPinned ? '#0a0a0a' : '#F9D616',
              marginLeft: entry.size ? 0 : 'auto',
            }}
            title={
              (entry.size || 0) > 100000
                ? 'Too large to pin (>100KB)'
                : isPinned ? 'Unpin from Hawk + Radar' : 'Pin for Hawk + Radar'
            }
          >
            {pinning ? '...' : isPinned ? 'UNPIN' : 'PIN'}
          </button>
        )}
        {loading && <span className="text-[9px] font-mono text-white/30 ml-auto">loading...</span>}
      </div>

      {/* Directory children */}
      {expanded && children.length > 0 && (
        <FileTreeView entries={children} depth={depth + 1} />
      )}

      {/* File content preview */}
      {fileContent !== null && (
        <div className="ml-6 mt-1 mb-2 p-2 border border-white/10 rounded max-h-48 overflow-y-auto" style={{ backgroundColor: '#0d1117' }}>
          <pre className="text-[10px] font-mono text-white/50 whitespace-pre-wrap">{fileContent}</pre>
        </div>
      )}
    </div>
  );
}

// ── P2.1 — Pinned files panel ───────────────────────────────────────────

function PinnedFilesPanel() {
  const session = useProjectSession();
  const stats = pinnedDispatchStats();
  const sizeLabel = stats.totalBytes > 1024 ? `${(stats.totalBytes / 1024).toFixed(1)}KB` : `${stats.totalBytes}B`;
  const activeBranch = session.activeBranch || session.repoInfo?.defaultBranch || '';
  const isPrivate = !!session.repoInfo?.isPrivate;

  return (
    <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
      <div className="px-4 py-2 border-b-2 border-[--color-ink] flex items-center justify-between" style={{ backgroundColor: '#0a0a0a' }}>
        <div>
          <span className="font-display text-sm" style={{ color: '#F9D616' }}>PINNED FOR HAWK + RADAR</span>
          {stats.total > 0 && (
            <span className="text-[9px] font-mono text-white/40 ml-2">
              sent {stats.sent} of {stats.total} this turn — {sizeLabel}
            </span>
          )}
        </div>
        {stats.total > 0 && (
          <button
            onClick={clearPinned}
            className="px-2 py-0.5 text-[9px] font-display uppercase border-2 border-[#E41937] hover:bg-[#E41937] hover:text-white transition-all"
            style={{ color: '#E41937' }}
          >
            CLEAR
          </button>
        )}
      </div>
      <div className="p-3 space-y-2">
        {/* P2.1 r1 MAJOR — pin-time warning: pinned bodies cross the backend +
            inference boundary. Emphasized for private repos. */}
        <div className="p-2 border-2 text-[10px] font-mono"
             style={{ borderColor: isPrivate ? '#E41937' : '#F9D616',
                      backgroundColor: isPrivate ? 'rgba(228,25,55,0.08)' : 'rgba(249,214,22,0.08)',
                      color: isPrivate ? '#E41937' : '#F9D616' }}>
          {isPrivate ? '⚠ PRIVATE REPO: ' : 'NOTE: '}
          pinned file bodies and the selected diff are sent to Hawk &amp; Radar's model
          context (0G inference) on every chat send.
          {isPrivate && ' Only pin files you are willing to share with the model.'}
        </div>

        {stats.sent < stats.total && (
          <p className="text-[10px] font-mono" style={{ color: '#E41937' }}>
            ⚠ Output cap reached — only the first {stats.sent} of {stats.total} pinned file(s) fit this turn.
            Later pins are omitted from Hawk &amp; Radar's context. Unpin some to make room.
          </p>
        )}

        {stats.staleCount > 0 && (
          <p className="text-[10px] font-mono" style={{ color: '#F9D616' }}>
            ⚠ {stats.staleCount} pin(s) are from a different branch than the active branch
            ({activeBranch}). Hawk &amp; Radar will see them tagged with the original branch.
          </p>
        )}

        {stats.total === 0 ? (
          <p className="text-[10px] font-mono text-white/30">
            No files pinned. Click <span className="px-1 py-0.5 border border-[#F9D616]" style={{ color: '#F9D616' }}>PIN</span> next to any file in the tree below.
          </p>
        ) : (
          <div className="space-y-1">
            {session.pinnedFiles.map((f: PinnedFile, idx: number) => {
              const dispatched = idx < stats.sent;
              const stale = !!f.branch && !!activeBranch && f.branch !== activeBranch;
              return (
                <div key={f.path}
                     className="flex items-center justify-between px-2 py-1 border transition-colors"
                     style={{
                       borderColor: !dispatched ? 'rgba(228,25,55,0.4)' : stale ? 'rgba(249,214,22,0.4)' : 'rgba(255,255,255,0.1)',
                       opacity: dispatched ? 1 : 0.55,
                     }}>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2">
                      <div className="text-[11px] font-mono text-white/80 truncate">{f.path}</div>
                      {!dispatched && (
                        <span className="text-[7px] font-display font-bold px-1 py-0.5 border" style={{ borderColor: '#E41937', color: '#E41937' }}>OMITTED</span>
                      )}
                      {stale && (
                        <span className="text-[7px] font-display font-bold px-1 py-0.5 border" style={{ borderColor: '#F9D616', color: '#F9D616' }}>STALE</span>
                      )}
                    </div>
                    <div className="text-[8px] font-mono text-white/30">
                      {f.size > 1024 ? `${(f.size / 1024).toFixed(1)}KB` : `${f.size}B`}
                      {f.truncated ? ' · truncated' : ''}
                      {' · branch: '}{f.branch || 'default'}
                    </div>
                  </div>
                  <button
                    onClick={() => unpinFile(f.path)}
                    className="ml-2 px-1.5 py-0.5 text-[9px] font-display font-bold border-2 border-[#E41937] hover:bg-[#E41937] hover:text-white transition-all"
                    style={{ color: '#E41937' }}
                  >
                    UNPIN
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

// ── P2.1 — Diff source picker (branch compare vs PR) ────────────────────

function DiffSourcePanel() {
  const session = useProjectSession();
  const defaultBranch = session.repoInfo?.defaultBranch || 'main';
  const activeBranch = session.activeBranch || defaultBranch;
  const isBranchMode = session.diffSource.type === 'branch';
  const isPrMode = session.diffSource.type === 'pr';
  const sameBranch = activeBranch === defaultBranch;

  const openPrs = session.pullRequests.filter((p) => p.state === 'open');

  const summary = session.diffSummary;
  const summaryLabel = summary
    ? `${summary.filesChanged} file(s), +${summary.additions} -${summary.deletions}`
    : isBranchMode && sameBranch
      ? `Same branch — pick a non-default branch above to see a diff`
      : session.diffLoading
        ? 'Loading...'
        : 'No diff loaded';

  return (
    <div className="border-2 border-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden" style={{ backgroundColor: '#1a1d27' }}>
      <div className="px-4 py-2 border-b-2 border-[--color-ink] flex items-center justify-between" style={{ backgroundColor: '#0a0a0a' }}>
        <div>
          <span className="font-display text-sm" style={{ color: '#a855f7' }}>ACTIVE DIFF</span>
          <span className="text-[9px] font-mono text-white/40 ml-2">{summaryLabel}</span>
        </div>
        <button
          onClick={() => refreshDiff()}
          disabled={session.diffLoading}
          className="px-2 py-0.5 text-[9px] font-display uppercase border-2 border-white/30 text-white/60 hover:text-white hover:border-white transition-all disabled:opacity-30"
        >
          {session.diffLoading ? '...' : 'REFRESH'}
        </button>
      </div>
      <div className="p-3 space-y-3">
        {/* Mode toggle */}
        <div className="flex gap-2">
          <button
            onClick={() => setDiffSource({ type: 'branch' })}
            className="flex-1 px-3 py-1.5 text-[10px] font-display uppercase border-2 border-[--color-ink] transition-all"
            style={{
              backgroundColor: isBranchMode ? '#a855f7' : 'transparent',
              color: isBranchMode ? '#0a0a0a' : '#a855f7',
              boxShadow: isBranchMode ? '2px 2px 0px #0a0a0a' : 'none',
            }}
          >
            BRANCH: {activeBranch} ← {defaultBranch}
          </button>
          <button
            onClick={() => {
              if (openPrs.length > 0) setDiffSource({ type: 'pr', prNumber: openPrs[0].number });
            }}
            disabled={openPrs.length === 0}
            className="flex-1 px-3 py-1.5 text-[10px] font-display uppercase border-2 border-[--color-ink] transition-all disabled:opacity-30 disabled:cursor-not-allowed"
            style={{
              backgroundColor: isPrMode ? '#a855f7' : 'transparent',
              color: isPrMode ? '#0a0a0a' : '#a855f7',
              boxShadow: isPrMode ? '2px 2px 0px #0a0a0a' : 'none',
            }}
          >
            PULL REQUEST {openPrs.length === 0 ? '(none open)' : ''}
          </button>
        </div>

        {/* PR picker — surfaces author + fork status so the user (and Hawk's
            prompt) doesn't treat an external PR as "my own working changes."
            Codex r1 MINOR. */}
        {isPrMode && openPrs.length > 0 && (
          <select
            value={session.diffSource.type === 'pr' ? session.diffSource.prNumber : ''}
            onChange={(e) => setDiffSource({ type: 'pr', prNumber: Number(e.target.value) })}
            className="w-full px-2 py-1.5 text-[11px] font-mono bg-black/40 text-white border-2 border-white/20 focus:border-[#a855f7] focus:outline-none"
          >
            {openPrs.map((pr) => (
              <option key={pr.number} value={pr.number}>
                #{pr.number} — {pr.title} {pr.draft ? '(draft)' : ''} — @{pr.author}{pr.isFork ? ' [FORK]' : ''}
              </option>
            ))}
          </select>
        )}

        {/* External-fork PR warning — high-signal because the diff content is
            attacker-controllable in a way a same-repo branch isn't. */}
        {isPrMode && session.diffPrMeta?.isFork && (
          <div className="p-2 border-2 text-[10px] font-mono"
               style={{ borderColor: '#E41937', backgroundColor: 'rgba(228,25,55,0.08)', color: '#E41937' }}>
            ⚠ EXTERNAL FORK PR from {session.diffPrMeta.headLabel} by @{session.diffPrMeta.author}.
            This is someone else's code, not your working changes. The fenced diff is
            already treated as untrusted DATA, but mentally weight the source accordingly.
          </div>
        )}

        {/* Partial-diff warning — GitHub /compare cap or paginator cap. */}
        {session.diffSummary?.partial && (
          <p className="text-[10px] font-mono" style={{ color: '#F9D616' }}>
            ⚠ Partial diff: {session.diffSummary.partialReason}
          </p>
        )}

        {/* File list (preview, no patch shown here) */}
        {session.diffFiles.length > 0 && (
          <div className="border border-white/10 max-h-40 overflow-y-auto">
            {session.diffFiles.map((f) => (
              <div key={f.filename} className="px-2 py-1 border-b border-white/5 last:border-b-0 flex items-center justify-between">
                <span className="text-[10px] font-mono text-white/70 truncate">{f.filename}</span>
                <span className="text-[9px] font-mono ml-2 whitespace-nowrap">
                  <span style={{ color: '#22c55e' }}>+{f.additions}</span>{' '}
                  <span style={{ color: '#E41937' }}>-{f.deletions}</span>{' '}
                  <span className="text-white/30">[{f.status}]</span>
                </span>
              </div>
            ))}
          </div>
        )}

        {session.diffError && (
          <p className="text-[10px] font-mono" style={{ color: '#E41937' }}>{session.diffError}</p>
        )}
        {!session.diffError && session.diffFiles.length === 0 && !session.diffLoading && (
          <p className="text-[10px] font-mono text-white/30">
            {isBranchMode && sameBranch
              ? `Pick a non-default branch in BRANCHES above to compare against ${defaultBranch}.`
              : isPrMode && openPrs.length === 0
                ? 'No open PRs in this repo.'
                : 'No diff to show. Try REFRESH.'}
          </p>
        )}
      </div>
    </div>
  );
}
