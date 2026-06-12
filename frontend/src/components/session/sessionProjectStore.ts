import { useSyncExternalStore } from 'react';

export interface RepoInfo {
  name: string;
  fullName: string;
  description: string;
  stars: number;
  language: string;
  lastPush: string;
  isPrivate: boolean;
  openIssuesCount: number;
  defaultBranch: string;
}

export interface GitHubIssue {
  number: number;
  title: string;
  state: string;
  labels: string[];
  createdAt: string;
  author: string;
}

export interface GitHubPR {
  number: number;
  title: string;
  state: string;
  author: string;
  createdAt: string;
  draft: boolean;
  // P2.1 r1 MINOR — surface fork status + head label so the user (and the
  // injected diff preamble) reflects that an external-fork PR is not "the
  // user's working changes."
  isFork: boolean;
  headLabel: string;  // e.g. "outsider:fix-thing" — owner:branch from GitHub
}

export interface FileEntry {
  name: string;
  path: string;
  type: 'file' | 'dir';
  size?: number;
}

export interface Branch {
  name: string;
  isDefault: boolean;
  isProtected: boolean;
}

// P2.1 — pinned file bodies + active diff (branch-or-PR) for Hawk + Radar
// review use cases. The PAT stays browser-side; the backend only receives
// pre-fetched, fence-guarded payloads (api.py REPO_ACCESS_AGENTS gate +
// neutralize_fence_markers).

export interface PinnedFile {
  path: string;
  content: string;
  size: number;        // bytes of fetched content (after any cap)
  branch: string;      // branch the file was pinned from
  addedAt: number;     // ms epoch
  truncated: boolean;  // true if we capped the body below the source size
}

/** Single-file diff record. status mirrors GitHub: added / modified / removed /
 *  renamed. patch is the unified-diff text (may be omitted by GitHub for very
 *  large files — handle as empty). */
export interface DiffFile {
  filename: string;
  previousFilename?: string;
  status: 'added' | 'modified' | 'removed' | 'renamed' | 'copied' | 'changed' | 'unchanged';
  additions: number;
  deletions: number;
  changes: number;
  patch: string;
}

/** Where the diff is sourced from. branch = activeBranch vs defaultBranch
 *  compare. pr = the explicit pull request files endpoint. */
export type DiffSource =
  | { type: 'branch' }
  | { type: 'pr'; prNumber: number };

export interface ProjectSessionState {
  githubToken: string;
  repoUrl: string;
  repoConnected: boolean;
  repoInfo: RepoInfo | null;
  readme: string;
  issues: GitHubIssue[];
  pullRequests: GitHubPR[];
  fileTree: FileEntry[];
  branches: Branch[];
  activeBranch: string;
  loading: boolean;
  error: string;
  // P2.1 additions ──────────────────────────────────────────────────────
  pinnedFiles: PinnedFile[];
  diffSource: DiffSource;
  diffFiles: DiffFile[];
  diffSummary: {
    filesChanged: number;
    additions: number;
    deletions: number;
    partial: boolean;        // P2.1 r1 MAJOR — true when GitHub truncated or paginator stopped
    partialReason: string;   // human-readable: "GitHub 300-file cap" / "fetcher cap" / ''
  } | null;
  diffLoading: boolean;
  diffError: string;
  // The PR currently shown in the diff (cached so DiffSourcePanel can render
  // author + fork status without re-querying pullRequests).
  diffPrMeta: { number: number; author: string; isFork: boolean; headLabel: string; title: string } | null;
}

const STORAGE_KEY = 'buddies-project-session';
import { CONFIG_SERVER } from '../../api/config';
import { apiFetch } from '../../api/apiFetch';
import { detectStack } from './stackDetect';
import { getUserEntityId } from '../../types';

function defaultState(): ProjectSessionState {
  return {
    githubToken: '',
    repoUrl: '',
    repoConnected: false,
    repoInfo: null,
    readme: '',
    issues: [],
    pullRequests: [],
    fileTree: [],
    branches: [],
    activeBranch: '',
    loading: false,
    error: '',
    pinnedFiles: [],
    diffSource: { type: 'branch' },
    diffFiles: [],
    diffSummary: null,
    diffLoading: false,
    diffError: '',
    diffPrMeta: null,
  };
}

// P2.1 caps — generous enough for real review use, tight enough that a single
// turn never blows the model context. Backend api.py caps each payload at
// 24_000 chars server-side; these are the client-side budgets before joining.
const MAX_PINNED_FILES = 10;
const PER_FILE_CONTENT_CAP = 16_000;     // chars; ~3000 LOC of typical code
const PINNED_OUTPUT_CAP = 22_000;        // chars; total buildPinnedFiles output
const PER_DIFF_PATCH_CAP = 6_000;        // chars; per-file patch text
const DIFF_OUTPUT_CAP = 22_000;          // chars; total buildDiff output
// P2.1 r1 MAJOR — GitHub's /compare endpoint caps the `files` array at 300
// with no `truncated` flag; we detect via length heuristic. PR files paginator
// stops at MAX_PR_FILE_PAGES so even a 1000-file PR stays bounded.
const GITHUB_COMPARE_FILE_CAP = 300;
const PR_FILES_PER_PAGE = 100;
const MAX_PR_FILE_PAGES = 3;             // 300 files max — matches compare cap

// #110 — the PAT is stored SEPARATELY in sessionStorage (cleared when the
// tab closes), never in localStorage. localStorage persists across restarts
// forever and is the first place extensions/XSS/malware look; a GitHub
// token doesn't belong there in plaintext. Cost: after closing the tab the
// user re-enters the token — the no-token restore path below already
// handles that honestly (repoConnected=false until they do).
const TOKEN_KEY = `${STORAGE_KEY}:pat`;

function loadState(): ProjectSessionState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const base = raw ? { ...defaultState(), ...JSON.parse(raw) } : defaultState();
    // Token only ever comes from sessionStorage; a githubToken left in old
    // localStorage data (pre-#110) is ignored here and scrubbed by the
    // migration save below.
    let token = '';
    try { token = sessionStorage.getItem(TOKEN_KEY) || ''; } catch {}
    return { ...base, githubToken: token };
  } catch {
    return defaultState();
  }
}

function saveState(s: ProjectSessionState): void {
  const { githubToken, ...rest } = s;
  localStorage.setItem(STORAGE_KEY, JSON.stringify(rest));
  try {
    if (githubToken) sessionStorage.setItem(TOKEN_KEY, githubToken);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {}
}

type Listener = () => void;
const listeners = new Set<Listener>();
let state = loadState();
// #110 migration scrub — immediately rewrite localStorage WITHOUT the token
// field, so a plaintext PAT persisted by pre-#110 builds is removed on the
// first load of this version.
saveState(state);

// Boot-time hydration from backend (backend is canonical for session config)
// If backend says connected but localStorage is missing repo data, re-fetch from GitHub.
(async () => {
  try {
    const res = await apiFetch(`${CONFIG_SERVER}/session`);
    if (res.ok) {
      const json = await res.json();
      const backend = json?.data;
      if (backend && backend.repoUrl) {
        // Always restore the repo URL
        state = { ...state, repoUrl: backend.repoUrl || state.repoUrl };

        if (backend.repoConnected && state.githubToken && !state.repoInfo) {
          // Backend says connected, we have a token, but missing repo data — re-fetch
          saveState(state);
          listeners.forEach((l) => l());
          try {
            await connectRepo();
          } catch {}
        } else if (backend.repoConnected && !state.githubToken) {
          // Backend says connected but no local token — can't restore.
          // Don't show "CONNECTED" badge if we can't actually fetch repo data.
          // User needs to re-enter their token.
          state = { ...state, repoConnected: false };
          saveState(state);
          listeners.forEach((l) => l());
        } else {
          // Token + data already in localStorage — just sync the URL
          state = { ...state, repoConnected: backend.repoConnected ?? state.repoConnected };
          saveState(state);
          listeners.forEach((l) => l());
        }
      }
    }
  } catch {}
})();

function notify(): void {
  saveState(state);
  listeners.forEach((l) => l());
}

export function getProjectState(): ProjectSessionState {
  return state;
}

/** Compact, PAT-free snapshot of the connected repo for injection into Radar/
 *  Hawk chat prompts (backend gates which agents actually receive it). Built
 *  from already-fetched data — the token never leaves the browser. '' if no
 *  repo is connected. */
export function buildRepoContext(): string {
  const s = state;
  if (!s.repoConnected || !s.repoInfo) return '';
  const branch = s.activeBranch || s.repoInfo.defaultBranch;
  const files = s.fileTree.slice(0, 40).map((f) => (f.type === 'dir' ? `${f.name}/` : f.name)).join(', ');
  const issues = s.issues.slice(0, 8).map((i) => `#${i.number} ${i.title}`).join('; ');
  const prs = s.pullRequests.slice(0, 8).map((p) => `#${p.number} ${p.title} [${p.draft ? 'draft' : p.state}]`).join('; ');
  const branches = s.branches.slice(0, 12).map((b) => b.name).join(', ');
  const readme = (s.readme || '').slice(0, 1500);
  return [
    `Repo: ${s.repoInfo.fullName}${s.repoInfo.isPrivate ? ' (private)' : ''}`,
    s.repoInfo.description ? `Description: ${s.repoInfo.description}` : '',
    `Language: ${s.repoInfo.language} | Stars: ${s.repoInfo.stars} | Active branch: ${branch}`,
    branches ? `Branches: ${branches}` : '',
    `Top-level files: ${files || '(none listed)'}`,
    `Open issues: ${issues || 'none'}`,
    `Pull requests: ${prs || 'none'}`,
    readme ? `README (excerpt):\n${readme}` : '',
  ].filter(Boolean).join('\n');
}

// ── P2.1 — pinned files (Hawk + Radar review surface) ────────────────────

/** Pin a file from the connected repo. Fetches body via PAT (browser-only),
 *  caps content at PER_FILE_CONTENT_CAP, and stores branch + truncation info.
 *  No-ops if path is already pinned (refresh = unpin + pin). */
export async function pinFile(path: string): Promise<void> {
  if (!state.repoConnected || !state.githubToken) return;
  if (state.pinnedFiles.find((f) => f.path === path)) return; // already pinned
  if (state.pinnedFiles.length >= MAX_PINNED_FILES) {
    state = { ...state, error: `Pin limit (${MAX_PINNED_FILES}) reached. Unpin one first.` };
    notify();
    return;
  }
  const branch = state.activeBranch || state.repoInfo?.defaultBranch || '';
  const raw = await fetchFileContent(path);
  if (!raw) {
    state = { ...state, error: `Could not fetch ${path}.` };
    notify();
    return;
  }
  const truncated = raw.length > PER_FILE_CONTENT_CAP;
  const content = truncated ? raw.slice(0, PER_FILE_CONTENT_CAP) : raw;
  const entry: PinnedFile = {
    path,
    content,
    size: content.length,
    branch,
    addedAt: Date.now(),
    truncated,
  };
  state = { ...state, pinnedFiles: [...state.pinnedFiles, entry], error: '' };
  notify();
}

export function unpinFile(path: string): void {
  state = { ...state, pinnedFiles: state.pinnedFiles.filter((f) => f.path !== path) };
  notify();
}

export function clearPinned(): void {
  state = { ...state, pinnedFiles: [] };
  notify();
}

/** Total bytes across all pinned files (for the UI badge). */
export function pinnedTotalSize(): number {
  return state.pinnedFiles.reduce((n, f) => n + f.size, 0);
}

/** Per-file separator used by both buildPinnedFiles and pinnedDispatchedCount.
 *  Shared so the accounting can't drift when one side picks up a longer tag
 *  (r2 MINOR — dispatched count was undercounting separator length when the
 *  active branch differed from a pin's branch, leading to a "sent" badge that
 *  overstated reality by one). */
function _pinSeparator(f: PinnedFile, activeBranch: string): string {
  const stale = f.branch && f.branch !== activeBranch
    ? `, BRANCH-MISMATCH (pinned from ${f.branch}, active is ${activeBranch})`
    : '';
  return `\n\n--- ${f.path} (${f.size} bytes${f.truncated ? ', truncated' : ''}, branch: ${f.branch}${stale}) ---\n`;
}

/** Count how many pinned files actually survive the PINNED_OUTPUT_CAP budget.
 *  UI uses this to show "sent N of M" — Codex r1 MINOR ("badge implies all
 *  pinned files are in play" when in reality the tail may be dropped). */
function pinnedDispatchedCount(): number {
  const s = state;
  if (!s.repoConnected || s.pinnedFiles.length === 0) return 0;
  const branch = s.activeBranch || s.repoInfo?.defaultBranch || '';
  const header = `${s.pinnedFiles.length} file(s) pinned (active branch: ${branch})`;
  let usedChars = header.length;
  let sent = 0;
  for (const f of s.pinnedFiles) {
    const sep = _pinSeparator(f, branch);
    const remaining = PINNED_OUTPUT_CAP - usedChars - sep.length;
    if (remaining <= 200) break;
    const bodyLen = Math.min(f.content.length, remaining);
    usedChars += sep.length + bodyLen;
    sent += 1;
  }
  return sent;
}

/** Stats for the UI badge: how many pinned files exist, how many actually fit
 *  this turn, total bytes, and any branch-mismatch count. */
export function pinnedDispatchStats(): {
  total: number;
  sent: number;
  totalBytes: number;
  staleCount: number;
} {
  const s = state;
  const total = s.pinnedFiles.length;
  const totalBytes = s.pinnedFiles.reduce((n, f) => n + f.size, 0);
  const sent = pinnedDispatchedCount();
  const activeBranch = s.activeBranch || s.repoInfo?.defaultBranch || '';
  const staleCount = s.pinnedFiles.filter((f) => f.branch && activeBranch && f.branch !== activeBranch).length;
  return { total, sent, totalBytes, staleCount };
}

/** Compact serialization of pinned files for backend injection. PAT-free.
 *  Hard-capped at PINNED_OUTPUT_CAP (final slice enforces the ceiling even if
 *  separators+markers push the joined string over). Backend also caps at 24K
 *  so a drift in cap values can never overflow the wire format. '' if nothing
 *  pinned. */
export function buildPinnedFiles(): string {
  const s = state;
  if (!s.repoConnected || s.pinnedFiles.length === 0) return '';
  const branch = s.activeBranch || s.repoInfo?.defaultBranch || '';
  const header = `${s.pinnedFiles.length} file(s) pinned (active branch: ${branch})`;
  const blocks: string[] = [header];
  let usedChars = header.length;
  for (const f of s.pinnedFiles) {
    const sep = _pinSeparator(f, branch);
    const remaining = PINNED_OUTPUT_CAP - usedChars - sep.length;
    if (remaining <= 200) {
      blocks.push(`\n\n[...output cap reached; ${s.pinnedFiles.length - blocks.length + 1} pinned file(s) omitted from this turn]`);
      break;
    }
    const body = f.content.length > remaining
      ? f.content.slice(0, remaining) + '\n[...truncated to fit output cap]'
      : f.content;
    blocks.push(sep + body);
    usedChars += sep.length + body.length;
  }
  // Final hard slice — the running accounting tracks pre-marker length, so
  // appended truncation markers can push the joined string slightly past the
  // budget. Snap to the true cap (Codex r1 MINOR — caps weren't actually hard).
  return blocks.join('').slice(0, PINNED_OUTPUT_CAP);
}

// ── P2.1 — active diff (branch compare or PR files) ──────────────────────

export function setDiffSource(source: DiffSource): void {
  state = { ...state, diffSource: source, diffFiles: [], diffSummary: null, diffError: '' };
  notify();
  // Refresh in the background. Callers don't need to await.
  void refreshDiff();
}

/** Fetch the active diff from GitHub. branch source compares activeBranch vs
 *  defaultBranch via /compare; pr source paginates /pulls/<n>/files up to
 *  MAX_PR_FILE_PAGES. Detects truncation in both modes (Codex r1 MAJOR) and
 *  marks the summary partial so the UI can label the diff honestly. */
export async function refreshDiff(): Promise<void> {
  const parsed = parseRepo(state.repoUrl);
  if (!parsed || !state.githubToken || !state.repoInfo) return;

  // Capture before the in-flight state mutation un-narrows `state.repoInfo`.
  const { owner, repo } = parsed;
  const src = state.diffSource;
  const defaultBranch = state.repoInfo.defaultBranch;
  const activeBranch = state.activeBranch || defaultBranch;

  state = { ...state, diffLoading: true, diffError: '' };
  notify();

  try {
    let raw: any[] = [];
    let partial = false;
    let partialReason = '';
    let prMeta: ProjectSessionState['diffPrMeta'] = null;

    if (src.type === 'branch') {
      if (activeBranch === defaultBranch) {
        state = {
          ...state,
          diffFiles: [], diffSummary: null, diffLoading: false, diffPrMeta: null,
        };
        notify();
        return;
      }
      const data = await ghFetch(
        `/repos/${owner}/${repo}/compare/${encodeURIComponent(defaultBranch)}...${encodeURIComponent(activeBranch)}`,
        state.githubToken,
      );
      raw = data?.files || [];
      if (raw.length >= GITHUB_COMPARE_FILE_CAP) {
        partial = true;
        partialReason = `GitHub /compare returns at most ${GITHUB_COMPARE_FILE_CAP} files — additional changed files exist beyond what's shown here.`;
      }
    } else {
      // Paginate PR files. GitHub returns up to PR_FILES_PER_PAGE per page; we
      // stop at MAX_PR_FILE_PAGES even if more remain so a 10k-file PR can't
      // brick the UI. The dropped pages get flagged as partial.
      const pulled: any[] = [];
      let page = 1;
      let hitCap = false;
      while (page <= MAX_PR_FILE_PAGES) {
        const pageData = await ghFetch(
          `/repos/${owner}/${repo}/pulls/${src.prNumber}/files?per_page=${PR_FILES_PER_PAGE}&page=${page}`,
          state.githubToken,
        );
        const arr = Array.isArray(pageData) ? pageData : [];
        pulled.push(...arr);
        if (arr.length < PR_FILES_PER_PAGE) break;       // last page
        if (page === MAX_PR_FILE_PAGES) hitCap = true;    // we may be cutting off
        page++;
      }
      raw = pulled;
      if (hitCap) {
        partial = true;
        partialReason = `Stopped at ${pulled.length} files (paginator cap = ${MAX_PR_FILE_PAGES * PR_FILES_PER_PAGE}). Additional files in this PR aren't loaded.`;
      }

      // Snapshot the PR's author + fork status (used by DiffSourcePanel and
      // the injected diff preamble to flag external-fork PRs honestly).
      const matchedPr = state.pullRequests.find((p) => p.number === src.prNumber);
      if (matchedPr) {
        prMeta = {
          number: matchedPr.number,
          author: matchedPr.author,
          isFork: matchedPr.isFork,
          headLabel: matchedPr.headLabel,
          title: matchedPr.title,
        };
      }
    }

    const diffFiles: DiffFile[] = raw.map((f: any) => ({
      filename: f.filename,
      previousFilename: f.previous_filename,
      status: (f.status as DiffFile['status']) || 'modified',
      additions: f.additions || 0,
      deletions: f.deletions || 0,
      changes: f.changes || 0,
      patch: typeof f.patch === 'string' ? f.patch : '',
    }));

    const summary = {
      filesChanged: diffFiles.length,
      additions: diffFiles.reduce((n, f) => n + f.additions, 0),
      deletions: diffFiles.reduce((n, f) => n + f.deletions, 0),
      partial,
      partialReason,
    };

    state = {
      ...state,
      diffFiles, diffSummary: summary, diffLoading: false, diffPrMeta: prMeta,
    };
    notify();
  } catch (err: any) {
    state = {
      ...state,
      diffLoading: false,
      diffFiles: [],
      diffSummary: null,
      diffPrMeta: null,
      diffError: err?.message || 'Failed to fetch diff',
    };
    notify();
  }
}

/** Compact serialization of the active diff for backend injection. PAT-free.
 *  Hard-capped at DIFF_OUTPUT_CAP (final slice enforces). The header carries
 *  partial-truncation info (GitHub /compare cap, paginator cap, fork status)
 *  so the agent can honestly caveat "I'm seeing the first N files." '' when
 *  there's no diff to show. */
export function buildDiff(): string {
  const s = state;
  if (!s.repoConnected || s.diffFiles.length === 0 || !s.diffSummary) return '';
  const src = s.diffSource;
  const defaultBranch = s.repoInfo?.defaultBranch || '';
  const activeBranch = s.activeBranch || defaultBranch;
  let head: string;
  if (src.type === 'pr') {
    const meta = s.diffPrMeta;
    const forkTag = meta?.isFork ? ` [EXTERNAL FORK PR from ${meta.headLabel}]` : '';
    const authorTag = meta?.author ? `, by @${meta.author}` : '';
    head = `Pull request #${src.prNumber}: ${meta?.title || ''}${authorTag}${forkTag}`;
  } else {
    head = `Branch compare: ${activeBranch} <- ${defaultBranch} (the user's local working branch vs the repo's default)`;
  }
  const partialTag = s.diffSummary.partial
    ? ` — PARTIAL: ${s.diffSummary.partialReason}`
    : '';
  const subhead = `${s.diffSummary.filesChanged} file(s), +${s.diffSummary.additions} -${s.diffSummary.deletions}${partialTag}`;
  const blocks: string[] = [`${head} (${subhead})`];
  let usedChars = blocks[0].length;
  for (const f of s.diffFiles) {
    const rename = f.previousFilename && f.previousFilename !== f.filename
      ? ` (was ${f.previousFilename})`
      : '';
    const sep = `\n\n--- ${f.filename}${rename} [${f.status}, +${f.additions} -${f.deletions}] ---\n`;
    const remaining = DIFF_OUTPUT_CAP - usedChars - sep.length;
    if (remaining <= 200) {
      blocks.push(`\n\n[...output cap reached; ${s.diffFiles.length - blocks.length + 1} file(s) omitted from this turn]`);
      break;
    }
    let patch = f.patch || '(no patch available — file binary, renamed-only, or too large for the GitHub API to inline)';
    if (patch.length > PER_DIFF_PATCH_CAP) patch = patch.slice(0, PER_DIFF_PATCH_CAP) + '\n[...patch truncated]';
    if (patch.length > remaining) patch = patch.slice(0, remaining) + '\n[...truncated to fit output cap]';
    blocks.push(sep + patch);
    usedChars += sep.length + patch.length;
  }
  // Final hard slice — see buildPinnedFiles().
  return blocks.join('').slice(0, DIFF_OUTPUT_CAP);
}

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useProjectSession(): ProjectSessionState {
  return useSyncExternalStore(subscribe, getProjectState);
}

// ── GitHub API helpers ──

function parseRepo(url: string): { owner: string; repo: string } | null {
  const match = url.match(/github\.com\/([^/]+)\/([^/\s#?]+)/);
  if (!match) return null;
  return { owner: match[1], repo: match[2].replace(/\.git$/, '') };
}

async function ghFetch(path: string, token: string): Promise<any> {
  const res = await fetch(`https://api.github.com${path}`, {
    headers: {
      Authorization: `token ${token}`,
      Accept: 'application/vnd.github.v3+json',
    },
  });
  if (!res.ok) throw new Error(`GitHub API ${res.status}: ${res.statusText}`);
  return res.json();
}

async function ghFetchRaw(path: string, token: string): Promise<string> {
  const res = await fetch(`https://api.github.com${path}`, {
    headers: {
      Authorization: `token ${token}`,
      Accept: 'application/vnd.github.v3.raw',
    },
  });
  if (!res.ok) return '';
  return res.text();
}

// ── Actions ──

export function setGithubToken(token: string): void {
  state = { ...state, githubToken: token };
  notify();
}

export function setRepoUrl(url: string): void {
  state = { ...state, repoUrl: url };
  notify();
}

export async function connectRepo(): Promise<void> {
  const parsed = parseRepo(state.repoUrl);
  if (!parsed) {
    state = { ...state, error: 'Invalid GitHub URL. Use format: https://github.com/owner/repo' };
    notify();
    return;
  }

  if (!state.githubToken) {
    state = { ...state, error: 'Enter a GitHub Personal Access Token first.' };
    notify();
    return;
  }

  state = { ...state, loading: true, error: '' };
  notify();

  try {
    const { owner, repo } = parsed;

    // Fetch repo info
    const info = await ghFetch(`/repos/${owner}/${repo}`, state.githubToken);
    const repoInfo: RepoInfo = {
      name: info.name,
      fullName: info.full_name,
      description: info.description || '',
      stars: info.stargazers_count,
      language: info.language || 'Unknown',
      lastPush: info.pushed_at,
      isPrivate: info.private,
      openIssuesCount: info.open_issues_count,
      defaultBranch: info.default_branch,
    };

    // Fetch README
    const readme = await ghFetchRaw(`/repos/${owner}/${repo}/readme`, state.githubToken);

    // Fetch open issues (first 10)
    const issuesData = await ghFetch(`/repos/${owner}/${repo}/issues?state=open&per_page=10&sort=updated`, state.githubToken);
    const issues: GitHubIssue[] = issuesData
      .filter((i: any) => !i.pull_request) // exclude PRs from issues endpoint
      .map((i: any) => ({
        number: i.number,
        title: i.title,
        state: i.state,
        labels: i.labels.map((l: any) => l.name),
        createdAt: i.created_at,
        author: i.user?.login || '',
      }));

    // Fetch recent PRs (first 10)
    const prsData = await ghFetch(`/repos/${owner}/${repo}/pulls?state=all&per_page=10&sort=updated`, state.githubToken);
    const pullRequests: GitHubPR[] = prsData.map((p: any) => ({
      number: p.number,
      title: p.title,
      state: p.state,
      author: p.user?.login || '',
      createdAt: p.created_at,
      draft: p.draft,
      // r2 MINOR — conservative default: when head.repo is missing (deleted
      // fork, archived, etc.) we CAN'T prove it's same-repo, so treat it as
      // a fork. Only collapse to `false` when both head + base full_names are
      // present AND identical.
      isFork: (() => {
        const head = p.head?.repo?.full_name;
        const base = p.base?.repo?.full_name;
        if (!base) return false;          // can't compare against anything
        if (!head) return true;           // unknown head → assume external
        return head !== base;
      })(),
      headLabel: p.head?.label || '',
    }));

    // Fetch file tree (root level)
    let fileTree: FileEntry[] = [];
    try {
      const treeData = await ghFetch(`/repos/${owner}/${repo}/contents`, state.githubToken);
      fileTree = treeData.map((f: any) => ({
        name: f.name,
        path: f.path,
        type: f.type === 'dir' ? 'dir' as const : 'file' as const,
        size: f.size,
      }));
      // Sort: dirs first, then files
      fileTree.sort((a, b) => {
        if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
        return a.name.localeCompare(b.name);
      });
    } catch {}

    // Fetch branches
    let branches: Branch[] = [];
    try {
      const branchData = await ghFetch(`/repos/${owner}/${repo}/branches?per_page=20`, state.githubToken);
      branches = branchData.map((b: any) => ({
        name: b.name,
        isDefault: b.name === repoInfo.defaultBranch,
        isProtected: b.protected,
      }));
    } catch {}

    state = {
      ...state,
      repoConnected: true,
      repoInfo,
      readme: readme.slice(0, 3000),
      issues,
      pullRequests,
      fileTree,
      branches,
      loading: false,
      error: '',
    };
    notify();

    // Sync to backend config server
    syncToBackend();

    // P2.1: warm the active diff so Hawk/Radar see it on the first chat send
    // after connect. No-ops when activeBranch == defaultBranch.
    void refreshDiff();

    // P2.4: scan the repo's manifests + service configs browser-side (PAT
    // stays in the browser per the P2.1 pattern), then POST the normalized
    // snapshot to /api/tech-profile/update. Backend merges it into the
    // user's persistent profile + refreshes the Hawk/Radar tech_profile
    // cache for any active session. Fire-and-forget; agents work fine
    // without the profile, this just makes their advice more relevant.
    void updateTechProfile(repoInfo.fullName, repoInfo.language || '');
  } catch (err: any) {
    state = {
      ...state,
      loading: false,
      error: err.message || 'Failed to connect to repository',
      repoConnected: false,
    };
    notify();
  }
}

export async function switchBranch(branchName: string): Promise<void> {
  const parsed = parseRepo(state.repoUrl);
  if (!parsed || !state.githubToken) return;

  state = { ...state, loading: true, activeBranch: branchName };
  notify();

  const { owner, repo } = parsed;

  try {
    // Refetch file tree for this branch
    const treeData = await ghFetch(`/repos/${owner}/${repo}/contents?ref=${branchName}`, state.githubToken);
    const fileTree: FileEntry[] = treeData.map((f: any) => ({
      name: f.name,
      path: f.path,
      type: f.type === 'dir' ? 'dir' as const : 'file' as const,
      size: f.size,
    }));
    fileTree.sort((a, b) => {
      if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
      return a.name.localeCompare(b.name);
    });

    // Refetch README for this branch
    let readme = '';
    try {
      readme = await ghFetchRaw(`/repos/${owner}/${repo}/readme?ref=${branchName}`, state.githubToken);
    } catch {}

    state = { ...state, fileTree, readme: readme.slice(0, 3000), loading: false };
    notify();

    // P2.1: branch change invalidates the previous compare; refresh against
    // the new active branch. PR-mode diff stays put (PRs aren't branch-bound
    // from the user's perspective once they've selected one).
    if (state.diffSource.type === 'branch') void refreshDiff();
  } catch {
    state = { ...state, loading: false, error: `Failed to load branch: ${branchName}` };
    notify();
  }
}

export async function fetchDirectory(dirPath: string): Promise<FileEntry[]> {
  const parsed = parseRepo(state.repoUrl);
  if (!parsed || !state.githubToken) return [];

  const ref = state.activeBranch ? `?ref=${state.activeBranch}` : '';
  try {
    const data = await ghFetch(`/repos/${parsed.owner}/${parsed.repo}/contents/${dirPath}${ref}`, state.githubToken);
    const entries: FileEntry[] = data.map((f: any) => ({
      name: f.name,
      path: f.path,
      type: f.type === 'dir' ? 'dir' as const : 'file' as const,
      size: f.size,
    }));
    entries.sort((a, b) => {
      if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
    return entries;
  } catch {
    return [];
  }
}

export async function fetchFileContent(filePath: string): Promise<string> {
  const parsed = parseRepo(state.repoUrl);
  if (!parsed || !state.githubToken) return '';

  const ref = state.activeBranch ? `?ref=${state.activeBranch}` : '';
  try {
    return await ghFetchRaw(`/repos/${parsed.owner}/${parsed.repo}/contents/${filePath}${ref}`, state.githubToken);
  } catch {
    return '';
  }
}

export function disconnectRepo(): void {
  state = {
    ...defaultState(),
    githubToken: state.githubToken, // Keep token for reconnecting
  };
  notify();
  syncToBackend();
}

// ── P2.4 v2 — push detected stack snapshot to backend (PAT stays browser-side) ──
//
// The clear_epoch contract: the server is the authority. Before pushing a
// snapshot, the browser MUST fetch the current epoch so the server can detect
// "snapshot built before a clear we know about" and reject it with 409
// snapshot_pre_clear. Cached snapshots are NOT reused across epoch fetches —
// detectStack is always re-run AFTER the epoch fetch so the observation
// belongs to the post-fetch epoch window.

let techProfileClearEpoch = 0;

async function fetchTechProfileEpoch(): Promise<number> {
  try {
    const uid = encodeURIComponent(getUserEntityId());
    const r = await apiFetch(`/api/tech-profile?user_id=${uid}`);
    if (r.ok) {
      const body = await r.json();
      if (typeof body.clear_epoch === 'number') {
        techProfileClearEpoch = Math.max(techProfileClearEpoch, body.clear_epoch);
      }
    }
  } catch {
    // Fall through to the cached value; server is the authority on retry.
  }
  return techProfileClearEpoch;
}

function persistTechProfileEpoch(epoch: number): void {
  if (typeof epoch === 'number' && epoch >= techProfileClearEpoch) {
    techProfileClearEpoch = epoch;
  }
}

async function updateTechProfile(repoFullName: string, primaryLanguage: string): Promise<void> {
  try {
    const epoch = await fetchTechProfileEpoch();
    const snapshot = await detectStack(repoFullName, primaryLanguage);
    const r = await apiFetch('/api/tech-profile/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        user_id: getUserEntityId(),
        snapshot,
        observed_clear_epoch: epoch,
      }),
    });
    if (r.ok) {
      const body = await r.json();
      if (typeof body.clear_epoch === 'number') {
        persistTechProfileEpoch(body.clear_epoch);
      }
      return;
    }
    if (r.status === 409) {
      const body = await r.json().catch(() => ({} as any));
      if (body.code === 'snapshot_pre_clear') {
        // Server cleared between our epoch fetch and POST. Refetch the
        // epoch + re-run detectStack (NOT a stale retry) so the new
        // snapshot is genuinely post-clear.
        persistTechProfileEpoch(body.current_clear_epoch);
        const freshSnapshot = await detectStack(repoFullName, primaryLanguage);
        const r2 = await apiFetch('/api/tech-profile/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            user_id: getUserEntityId(),
            snapshot: freshSnapshot,
            observed_clear_epoch: body.current_clear_epoch,
          }),
        });
        if (r2.ok) {
          const body2 = await r2.json().catch(() => ({} as any));
          if (typeof body2.clear_epoch === 'number') {
            persistTechProfileEpoch(body2.clear_epoch);
          }
        }
      }
      // 'concurrent_writers' or unknown 409: best-effort drop. The next
      // connect / manual refresh retries.
    }
  } catch {
    // Best-effort: a failed scan or POST never blocks the connect flow.
  }
}

/** Re-run the stack detection on the currently connected repo and POST it.
 *  Exposed so the GitHub tab can offer a manual REFRESH PROFILE button
 *  (future P2.2 polish) without needing to disconnect/reconnect. */
export async function refreshTechProfile(): Promise<void> {
  if (!state.repoConnected || !state.repoInfo) return;
  await updateTechProfile(state.repoInfo.fullName, state.repoInfo.language || '');
}

function syncToBackend(): void {
  // The PAT stays in the browser — all GitHub calls are client-side, so the
  // backend never needs it (Codex MAJOR: don't POST credentials that the server
  // only ignores). Sync just the non-secret connection metadata.
  apiFetch(`${CONFIG_SERVER}/session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      repoUrl: state.repoUrl,
      repoConnected: state.repoConnected,
      repoFullName: state.repoInfo?.fullName || '',
    }),
  }).catch(() => {
    // Config server might not be running
  });
}
