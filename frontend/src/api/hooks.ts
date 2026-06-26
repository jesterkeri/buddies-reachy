/**
 * Buddies React Hooks — Clean implementation.
 *
 * Each agent gets its own session. When you @mention an agent,
 * the message goes to that agent's session and the response comes back inline.
 */

import { useState, useEffect } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { pushEvent } from '../components/activity/activityStore';
import {
  listAgents,
  createAgentSession,
  sendMessage,
  getAutonomousMessages,
  getAgentStates,
  getReceipts,
} from './client';
import { getUserEntityId, getAgentColor, type AgentInfo, type ChatMessage, type AgentState, type SecurityAlert } from '../types';
import { buildRepoContext, buildPinnedFiles, buildDiff } from '../components/session/sessionProjectStore';
import { registerSessionLifecycle, getFilterStart } from '../components/session/sessionStore';
import { apiFetch } from './apiFetch';

/** Shared query key for autonomous messages — one polling owner, multiple readers. */
export const AUTONOMOUS_MESSAGES_KEY = ['autonomous-messages'];

export interface ReachyHealth {
  ok: boolean;
  mode: 'sim' | 'hardware';
  sdk_installed: boolean;
  daemon_cli: string;
  daemon_cli_found: boolean;
  adapter_loaded: boolean;
  connected: boolean;
  motion_tested: boolean;
  error: string;
}

export async function getReachyHealth(mode: 'sim' | 'hardware', move = false): Promise<ReachyHealth> {
  const qs = new URLSearchParams({ mode });
  if (move) qs.set('move', '1');
  const res = await apiFetch(`/api/reachy/health?${qs.toString()}`);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Reachy health failed (${res.status})`);
  return body as ReachyHealth;
}

/** Drive the robot to an agent's signature pose (or 'neutral'); it holds the pose. */
export async function reachyPose(agent: string): Promise<{ ok: boolean; agent?: string; error?: string }> {
  const res = await apiFetch('/api/reachy/pose', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agent }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Pose failed (${res.status})`);
  return body;
}

/** Make Buddy speak the given text aloud through the local machine's speakers. */
export async function reachySay(text: string): Promise<{ ok: boolean; error?: string }> {
  const res = await apiFetch('/api/reachy/say', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Voice failed (${res.status})`);
  return body;
}

/** Play a multi-step animation (dance/nod/shake/wiggle/look_around/celebrate). */
export async function reachyAnimate(name: string): Promise<{ ok: boolean; animation?: string; error?: string }> {
  const res = await apiFetch('/api/reachy/animate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Animation failed (${res.status})`);
  return body;
}

/** Toggle the background idle animation (subtle moves so the robot reads as alive). */
export async function reachyIdle(enabled: boolean): Promise<{ ok: boolean; idle?: boolean }> {
  const res = await apiFetch('/api/reachy/idle', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Idle toggle failed (${res.status})`);
  return body;
}

export type ReachyBodyAction = 'start-sim' | 'start-hardware' | 'stop';

export interface ReachyBodyStatus {
  ok: boolean;
  running: boolean;
  mode: '' | 'sim' | 'hardware';
  enabled?: boolean;
  children?: { daemon?: { running: boolean }; bridge?: { running: boolean } };
  bridge_url?: string;
  error?: string;
}

/** Read whether a locally-spawned daemon/sim bridge is running (owner-only). */
export async function getReachyBodyStatus(): Promise<ReachyBodyStatus> {
  const res = await apiFetch('/api/reachy/body');
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Body status failed (${res.status})`);
  return body as ReachyBodyStatus;
}

/**
 * Spawn/stop the local Reachy daemon (and, for the sim, the sim-view bridge) on
 * the machine the backend runs on. This is the button-driven twin of the
 * "start the sim from comms" chat path. Owner-only; never works on the hosted
 * demo (the backend there can't reach your hardware or render your sim).
 */
export async function reachyBody(action: ReachyBodyAction): Promise<ReachyBodyStatus> {
  const res = await apiFetch('/api/reachy/body', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Body control failed (${res.status})`);
  return body as ReachyBodyStatus;
}

export interface OutgoingMessagePayload {
  displayContent: string;
  agentContent?: string;
}

// ── Agents ──

export function useAgents() {
  return useQuery<AgentInfo[]>({
    queryKey: ['agents'],
    queryFn: async () => {
      const agents = await listAgents();
      return agents.map((a: any) => ({
        id: a.id || a.agentId,
        name: a.name || a.character?.name || 'Unknown',
        color: getAgentColor(a.name || a.character?.name || ''),
      }));
    },
    staleTime: 10_000,
    refetchInterval: 10_000, // Live roster updates for HQ + Sidebar
  });
}

// ── Per-agent sessions ──

// Cache: agentId → sessionId
const sessionCache = new Map<string, string>();

export function resetIdentityChatState(): void {
  sessionCache.clear();
  for (let i = localStorage.length - 1; i >= 0; i -= 1) {
    const key = localStorage.key(i);
    if (key?.startsWith('buddies-chat-')) localStorage.removeItem(key);
  }
  allMessages = [];
  seenMessageIds.clear();
  activeSessionId = generateSessionId();
  saveSessionsIndex([{
    id: activeSessionId,
    startedAt: Date.now(),
    messageCount: 0,
    label: formatSessionLabel(1, Date.now()),
  }]);
  localStorage.setItem(ACTIVE_SESSION_KEY, activeSessionId);
}

async function getOrCreateSession(agentId: string, forceNew = false): Promise<string> {
  if (!forceNew) {
    const cached = sessionCache.get(agentId);
    if (cached) return cached;
  } else {
    sessionCache.delete(agentId);
  }

  const userId = getUserEntityId();
  const res = await createAgentSession(agentId, userId);
  const sessionId = res?.sessionId || res?.data?.sessionId;
  if (sessionId) sessionCache.set(agentId, sessionId);
  return sessionId;
}

// Detect server-side "session not found" errors so we can recover
function isStaleSessionError(err: any): boolean {
  const msg = (err?.serverError || err?.message || '').toLowerCase();
  return msg.includes('session') && (msg.includes('not found') || msg.includes('expired') || msg.includes('invalid'));
}

// ── Team session (for initial load / default agent) ──

export function useTeamSession() {
  const { data: agents } = useAgents();

  return useQuery<{ sessionId: string; channelId: string } | null>({
    queryKey: ['teamSession', agents?.length],
    queryFn: async () => {
      if (!agents || agents.length === 0) return null;
      // Create session with Chief (team lead) as default
      const chief = agents.find((a) => a.name === 'Chief') || agents[0];
      const sessionId = await getOrCreateSession(chief.id);
      return sessionId ? { sessionId, channelId: sessionId } : null;
    },
    enabled: !!agents && agents.length > 0,
    staleTime: 300_000,
    retry: 3,
  });
}

// ── Session-based chat history ──

const SESSIONS_INDEX_KEY = 'buddies-sessions';
const ACTIVE_SESSION_KEY = 'buddies-active-session';

export interface ChatSession {
  id: string;
  startedAt: number;
  endedAt?: number;
  messageCount: number;
  label: string; // e.g. "Session 1 — Apr 7, 09:30"
}

function generateSessionId(): string {
  return `session-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
}

function formatSessionLabel(index: number, timestamp: number): string {
  const d = new Date(timestamp);
  const month = d.toLocaleString('en', { month: 'short' });
  const day = d.getDate();
  const time = d.toLocaleTimeString('en', { hour: '2-digit', minute: '2-digit', hour12: false });
  return `Session ${index} — ${month} ${day}, ${time}`;
}

function loadSessionsIndex(): ChatSession[] {
  try {
    const raw = localStorage.getItem(SESSIONS_INDEX_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch {
    return [];
  }
}

function saveSessionsIndex(sessions: ChatSession[]): void {
  localStorage.setItem(SESSIONS_INDEX_KEY, JSON.stringify(sessions));
}

function messagesKeyFor(sessionId: string): string {
  return `buddies-chat-${sessionId}`;
}

function loadMessagesFor(sessionId: string): ChatMessage[] {
  try {
    const raw = localStorage.getItem(messagesKeyFor(sessionId));
    return raw ? JSON.parse(raw) : [];
  } catch {
    return [];
  }
}

function saveMessagesFor(sessionId: string, msgs: ChatMessage[]): void {
  const trimmed = msgs.slice(-200);
  localStorage.setItem(messagesKeyFor(sessionId), JSON.stringify(trimmed));
}

// Migrate old flat messages to a session if needed
function migrateOldMessages(): void {
  const oldKey = 'buddies-chat-messages';
  const old = localStorage.getItem(oldKey);
  if (!old) return;
  try {
    const msgs: ChatMessage[] = JSON.parse(old);
    if (msgs.length > 0) {
      const ts = msgs[0]?.timestamp || Date.now();
      const sessions = loadSessionsIndex();
      const id = generateSessionId();
      sessions.push({ id, startedAt: ts, messageCount: msgs.length, label: formatSessionLabel(sessions.length + 1, ts) });
      saveSessionsIndex(sessions);
      saveMessagesFor(id, msgs);
    }
    localStorage.removeItem(oldKey);
  } catch {
    localStorage.removeItem(oldKey);
  }
}

// Initialize: migrate old data, ensure active session exists
migrateOldMessages();

let activeSessionId: string = localStorage.getItem(ACTIVE_SESSION_KEY) || '';

// If no active session or it's stale, create a new one
const existingSessions = loadSessionsIndex();
if (!activeSessionId || !existingSessions.find((s) => s.id === activeSessionId)) {
  activeSessionId = generateSessionId();
  const newSession: ChatSession = {
    id: activeSessionId,
    startedAt: Date.now(),
    messageCount: 0,
    label: formatSessionLabel(existingSessions.length + 1, Date.now()),
  };
  existingSessions.push(newSession);
  saveSessionsIndex(existingSessions);
  localStorage.setItem(ACTIVE_SESSION_KEY, activeSessionId);
}

let allMessages: ChatMessage[] = loadMessagesFor(activeSessionId);
const seenMessageIds = new Set<string>(allMessages.map((m) => m.id));

// ── Wire to sessionStore lifecycle (TopNav START/END buttons) ──
registerSessionLifecycle((event) => {
  if (event === 'start') {
    startNewSession();
  } else if (event === 'end') {
    endCurrentSession();
  }
});

export function startNewSession(): void {
  // Save current session's message count
  const sessions = loadSessionsIndex();
  const current = sessions.find((s) => s.id === activeSessionId);
  if (current) current.messageCount = allMessages.length;
  saveSessionsIndex(sessions);

  // Create new session
  activeSessionId = generateSessionId();
  const newSession: ChatSession = {
    id: activeSessionId,
    startedAt: Date.now(),
    messageCount: 0,
    label: formatSessionLabel(sessions.length + 1, Date.now()),
  };
  sessions.push(newSession);
  saveSessionsIndex(sessions);
  localStorage.setItem(ACTIVE_SESSION_KEY, activeSessionId);

  // Reset in-memory state
  allMessages = [];
  seenMessageIds.clear();
}

export function getSessions(): ChatSession[] {
  return loadSessionsIndex();
}

export function getActiveSessionId(): string {
  return activeSessionId;
}

export function endCurrentSession(): void {
  const sessions = loadSessionsIndex();
  const current = sessions.find((s) => s.id === activeSessionId);
  if (current) {
    current.endedAt = Date.now();
    current.messageCount = allMessages.length;
    saveSessionsIndex(sessions);
  }
}

export function deleteSession(sessionId: string): void {
  if (sessionId === activeSessionId) return; // can't delete active
  // Local-first: wipe browser-side artifacts immediately so the UI updates.
  localStorage.removeItem(messagesKeyFor(sessionId));
  const sessions = loadSessionsIndex().filter((s) => s.id !== sessionId);
  saveSessionsIndex(sessions);

  // P1.8: tell the backend to enqueue the remote/true-forget. Fire-and-forget
  // by design — the backend's pending_tombstones queue + boot/timer drainer is
  // the durability layer (plan v4 §10). 404 from backend means there was no
  // memory artifact (e.g. session ended before P1.6 ever ran); harmless.
  const user_id = getUserEntityId();
  const qs = new URLSearchParams({ user_id }).toString();
  apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}?${qs}`, {
    method: 'DELETE',
  }).catch(() => {});
}

// ── 0G memory (Settings > 0G MEMORY panel) ──────────────────────────────

export interface StoredSession {
  session_id: string;
  started_at: number;
  ended_at: number;
  date: string;
  agents: string[];
  topics: string[];
  brief: string;
}

/** List the user's stored sessions in the 7-day recall window. */
export async function getStoredSessions(): Promise<{ sessions: StoredSession[]; decrypt_failed: string[] }> {
  const qs = new URLSearchParams({ user_id: getUserEntityId() }).toString();
  const res = await apiFetch(`/api/memory/sessions?${qs}`);
  if (!res.ok) return { sessions: [], decrypt_failed: [] };
  return res.json();
}

/** 0G RECALL — backend reads the window and posts Chief's recap to the channel
 *  (visible in chat + war-room). Returns the recap text + sessions. */
export async function recallMemory(): Promise<{ recalled: number; text: string; sessions: StoredSession[] }> {
  const qs = new URLSearchParams({ user_id: getUserEntityId() }).toString();
  const res = await apiFetch(`/api/memory/recall?${qs}`, { method: 'POST' });
  if (!res.ok) return { recalled: 0, text: '', sessions: [] };
  return res.json();
}

/** Forget a single stored session (true-forget; reuses the P1.8 DELETE path). */
export async function forgetStoredSession(sessionId: string): Promise<void> {
  const qs = new URLSearchParams({ user_id: getUserEntityId() }).toString();
  await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}?${qs}`, { method: 'DELETE' }).catch(() => {});
}

// ── P2.4 / P2.2 — tech profile + dev news (Dev Info tab) ──────────────

export interface TechProfileDepRow {
  key: string;
  ecosystem: string;
  name: string;
  versions: string[];
  repo_count: number;
  last_seen: number;
  affinity: number;
  repos: string[];
}

export interface TechProfileServiceRow {
  name: string;
  detected_via: string[];
  evidence: 'config' | 'dep';
  repo_count: number;
  last_seen: number;
  affinity: number;
  repos: string[];
}

export interface TechProfileLanguageRow {
  name: string;
  repo_count: number;
  last_seen: number;
  affinity: number;
}

export interface TechProfileSummary {
  deps: TechProfileDepRow[];
  services: TechProfileServiceRow[];
  languages: TechProfileLanguageRow[];
  repos_seen: number;
  deps_total?: number;
  services_total?: number;
  languages_total?: number;
}

/** GET /api/tech-profile?user_id=... — ranked summary for the Dev Info tab.
 *  Codex r1 MAJOR — throws on network / HTTP failure so the UI can render
 *  "couldn't reach backend" instead of falsely claiming "nothing observed". */
export async function getTechProfileSummary(): Promise<TechProfileSummary> {
  const qs = new URLSearchParams({ user_id: getUserEntityId() }).toString();
  const res = await apiFetch(`/api/tech-profile?${qs}`);
  if (!res.ok) throw new Error(`tech-profile fetch failed: HTTP ${res.status}`);
  const body = await res.json();
  return body.summary || body;
}

export interface DevNewsItem {
  title: string;
  url: string;
  source: 'hn' | 'github';
  posted_at: number;
  score: number;
  profile_matches: string[];
  points?: number;
  comments?: number;
  stars?: number;
  language?: string;
  query_term?: string;
}

export interface DevNewsPayload {
  items: DevNewsItem[];
  terms_used: Array<{ term: string; weight: number; kind?: 'service' | 'dep' | 'language' }>;
  suppressed_term_count?: number;  // Codex r1 CRITICAL — UI disclosure
  fetched_at: number;
  cache_age_seconds: number;
  source_errors: string[];
  deadline_hit?: boolean;
}

/** PreviewStale is thrown when /dev-news returns 409 (profile changed
 *  between preview and fetch). Caller must re-run /preview and show the
 *  new disclosure before retrying. */
export class PreviewStaleError extends Error {
  constructor() { super('preview stale; please re-confirm the new outbound terms'); }
}

/** GET /api/dev-news?user_id=...&preview_token=...&refresh=1 — ranked news,
 *  cached server-side for 15 min. Requires a `preview_token` from
 *  getDevNewsPreview() so the transmitted terms are bound to disclosure
 *  (Codex r3 MAJOR). On 409, throws PreviewStaleError. */
export async function getDevNews(opts: { previewToken: string; refresh?: boolean }): Promise<DevNewsPayload> {
  const params: Record<string, string> = {
    user_id: getUserEntityId(),
    preview_token: opts.previewToken,
  };
  if (opts.refresh) params.refresh = '1';
  const qs = new URLSearchParams(params).toString();
  const res = await apiFetch(`/api/dev-news?${qs}`);
  if (res.status === 409) throw new PreviewStaleError();
  if (!res.ok) throw new Error(`dev-news fetch failed: HTTP ${res.status}`);
  return res.json();
}

export interface DevNewsPreview {
  terms_used: Array<{ term: string; weight: number; kind?: 'service' | 'dep' | 'language' }>;
  suppressed_term_count: number;
  profile_present: boolean;
  preview_token: string;
  expires_in_seconds: number;
}

/** GET /api/dev-news/preview — returns the terms that WOULD be transmitted
 *  if the user clicked Fetch News, WITHOUT contacting HN/GitHub. Returns
 *  a preview_token that the subsequent /dev-news call MUST present so the
 *  server can prove transmission matched disclosure (Codex r3 MAJOR). */
export async function getDevNewsPreview(): Promise<DevNewsPreview> {
  const qs = new URLSearchParams({ user_id: getUserEntityId() }).toString();
  const res = await apiFetch(`/api/dev-news/preview?${qs}`);
  if (!res.ok) throw new Error(`dev-news preview failed: HTTP ${res.status}`);
  return res.json();
}

export interface AlertPreviewQuery {
  ecosystem: string;
  name: string;
  version: string;
  identity: string;
  repo_full_names: string[];
  likely_private: boolean;
}

export interface AlertPreview {
  queries: AlertPreviewQuery[];
  preview_token: string;
  identity_fingerprint: string;
  expires_in_seconds: number;
  opted_in: boolean;
  consented_private_deps: string[];
}

export interface AlertScanStatus {
  scan_id: string;
  status: string;
  summary?: Record<string, unknown>;
  error?: string;
}

const alertUserQs = () => new URLSearchParams({ user_id: getUserEntityId() }).toString();

async function alertJson(res: Response) {
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || `alerts request failed: HTTP ${res.status}`);
  return body;
}

export async function getAlertPreview(): Promise<AlertPreview> {
  return alertJson(await apiFetch(`/api/alerts/preview?${alertUserQs()}`));
}

export async function setAlertConsent(opts: {
  optedIn: boolean;
  previewToken?: string;
  privateDeps?: string[];
}) {
  return alertJson(await apiFetch('/api/alerts/consent', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      user_id: getUserEntityId(),
      opted_in: opts.optedIn,
      preview_token: opts.previewToken,
      consented_private_deps: opts.privateDeps || [],
    }),
  }));
}

export async function startAlertScan(previewToken: string): Promise<{ scan_id: string }> {
  return alertJson(await apiFetch('/api/alerts/scan', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: getUserEntityId(), preview_token: previewToken }),
  }));
}

export async function startRegistryScan(): Promise<{ scan_id: string }> {
  return alertJson(await apiFetch('/api/alerts/scan/registry', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: getUserEntityId() }),
  }));
}

export async function startKevScan(): Promise<{ scan_id: string }> {
  return alertJson(await apiFetch('/api/alerts/scan/kev', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: getUserEntityId() }),
  }));
}

export async function getAlertScanStatus(scanId: string): Promise<AlertScanStatus> {
  return alertJson(await apiFetch(`/api/alerts/scan/${encodeURIComponent(scanId)}`));
}

export async function getAlerts(filter: 'active' | 'history' | 'all' = 'active'):
Promise<{ alerts: SecurityAlert[]; incomplete_capacity_dropped_recent: number; storage_error?: string; scan?: AlertScanStatus }> {
  const qs = new URLSearchParams({ user_id: getUserEntityId(), filter }).toString();
  return alertJson(await apiFetch(`/api/alerts?${qs}`));
}

export async function acknowledgeAlert(alertId: string) {
  return alertJson(await apiFetch(`/api/alerts/${encodeURIComponent(alertId)}/ack?${alertUserQs()}`, {
    method: 'POST',
  }));
}

export async function dismissAlert(alertId: string) {
  return alertJson(await apiFetch(`/api/alerts/${encodeURIComponent(alertId)}?${alertUserQs()}`, {
    method: 'DELETE',
  }));
}

export async function getAlertSources(): Promise<{ sources: Record<string, {
  available: boolean; last_attempt: number; last_success?: number; last_error?: string;
}> }> {
  return alertJson(await apiFetch('/api/alerts/sources'));
}

export function useMessages(viewingSessionId?: string) {
  const isViewingPast = viewingSessionId && viewingSessionId !== activeSessionId;
  const queryClient = useQueryClient();

  return useQuery<ChatMessage[]>({
    queryKey: ['allMessages', viewingSessionId || activeSessionId],
    queryFn: async () => {
      // If viewing a past session, return its messages (read-only, no polling)
      if (isViewingPast) {
        return loadMessagesFor(viewingSessionId);
      }

      // Poll autonomous messages from backend — show both agent-to-user AND agent-to-agent messages
      // Agent-to-agent messages (standups, coordination) are the core demo moment
      // Filter by session start time so old messages don't bleed into new sessions
      try {
        // Read from shared cache (owned by useAutonomousPoller in Dashboard)
        const autoMsgs: any[] = queryClient.getQueryData(AUTONOMOUS_MESSAGES_KEY) || [];
        // [buddies-reachy] Use the SAME session-start reference the war-room and
        // poller use, via getFilterStart() — the SERVER-clock anchor when the
        // START response has landed, else the browser clock. Comparing the
        // backend-stamped msg.timestamp against the browser clock dropped the
        // standup on hosted deploys (clock skew); the server anchor fixes it.
        const sessionStart = getFilterStart();

        for (const msg of autoMsgs) {
          const id = msg.id;
          if (!id || seenMessageIds.has(id)) continue;
          // Skip messages from before this session started. Do NOT mark them
          // seen: in the ~300ms before the server anchor lands we filter against
          // the (skewed) browser clock, which can transiently clip the standup;
          // leaving them unseen lets the next poll re-include them once
          // getFilterStart() corrects to the server clock.
          if (msg.timestamp < sessionStart) { continue; }

          // [buddies-reachy] to="Team" = war-room-only (specialist raw answers,
          // ambient agent activity). The WarRoomTimeline renders these from the
          // same feed; the main chat must NOT, or the specialist's raw answer
          // duplicates Buddy's relay. Main chat shows only user<->Buddy(+agent->User).
          if (msg.to === 'Team') { seenMessageIds.add(id); continue; }

          // Show agent-to-user messages (postToUser)
          if (msg.to === 'User') {
            const sendId = `${id}-send`;
            if (!seenMessageIds.has(sendId)) {
              seenMessageIds.add(sendId);
              allMessages.push({
                id: sendId,
                authorId: msg.from,
                authorName: msg.from,
                isAgent: true,
                content: msg.content,
                timestamp: msg.timestamp,
                agentColor: getAgentColor(msg.from),
              });
            }
          } else {
            // Agent-to-agent message — show the exchange in chat
            // Format: "From → To: message" with the response below
            const a2aId = `${id}-a2a`;
            if (!seenMessageIds.has(a2aId)) {
              seenMessageIds.add(a2aId);
              allMessages.push({
                id: a2aId,
                authorId: msg.from,
                authorName: msg.from,
                isAgent: true,
                content: `*(to ${msg.to})* ${msg.content}`,
                timestamp: msg.timestamp,
                agentColor: getAgentColor(msg.from),
              });
              // Show the target agent's response if available
              if (msg.response) {
                const respId = `${id}-a2a-resp`;
                seenMessageIds.add(respId);
                allMessages.push({
                  id: respId,
                  authorId: msg.to,
                  authorName: msg.to,
                  isAgent: true,
                  content: msg.response,
                  timestamp: msg.timestamp + 1, // +1ms to sort after the prompt
                  agentColor: getAgentColor(msg.to),
                });
              }
            }
          }

          seenMessageIds.add(id);
        }
      } catch {}

      allMessages.sort((a, b) => a.timestamp - b.timestamp);
      saveMessagesFor(activeSessionId, allMessages);

      // Update message count in index (only when changed)
      const sessions = loadSessionsIndex();
      const current = sessions.find((s) => s.id === activeSessionId);
      if (current && current.messageCount !== allMessages.length) {
        current.messageCount = allMessages.length;
        saveSessionsIndex(sessions);
      }

      // Return a NEW reference each tick so React Query's structural sharing
      // sees a change. Returning the mutated module-level `allMessages` array
      // (same reference) caused autonomous Buddy->User messages — like the
      // session-start standup — to appear in the war-room (separate query)
      // but stay blank in chat until the user sent their first message.
      return [...allMessages];
    },
    staleTime: 1_000,
    refetchInterval: isViewingPast ? false : 1_500, // Don't poll when viewing history
  });
}

// ── Send message ──

// Typing state — shared so ChatRoom can read it
let typingAgent: string | null = null;
const typingListeners = new Set<() => void>();
function setTypingAgent(name: string | null) {
  typingAgent = name;
  typingListeners.forEach((l) => l());
}
export function useTypingAgent(): string | null {
  const [, rerender] = useState(0);
  useEffect(() => {
    const listener = () => rerender((n) => n + 1);
    typingListeners.add(listener);
    return () => { typingListeners.delete(listener); };
  }, []);
  return typingAgent;
}

export function useSendMessage() {
  const queryClient = useQueryClient();
  const { data: agents } = useAgents();
  const entityId = getUserEntityId();

  return useMutation({
    mutationFn: async (payload: string | OutgoingMessagePayload) => {
      if (!agents || agents.length === 0) throw new Error('No agents');

      const displayContent = typeof payload === 'string' ? payload : payload.displayContent;

      // Add user message immediately
      const userMsg: ChatMessage = {
        id: `user-${Date.now()}`,
        authorId: entityId,
        authorName: 'You',
        isAgent: false,
        content: displayContent,
        timestamp: Date.now(),
      };
      seenMessageIds.add(userMsg.id);
      allMessages = [...allMessages, userMsg];
      saveMessagesFor(activeSessionId, allMessages);
      queryClient.setQueryData<ChatMessage[]>(['allMessages', activeSessionId], allMessages);

      // Find which agent to talk to
      const targetAgent = findTargetAgent(displayContent, agents);
      const content = typeof payload === 'string'
        ? enrichAgentMessage(displayContent, targetAgent.name)
        : (payload.agentContent || payload.displayContent);

      // Show typing indicator
      setTypingAgent(targetAgent.name);

      // Connected-repo context (PAT-free). Always forwarded; the backend injects
      // it only for the code-facing agents (Radar/Hawk).
      const repoContext = buildRepoContext();
      // P2.1: pinned file bodies + active diff (branch compare or selected PR).
      // Same Hawk/Radar gate, same UNTRUSTED fence treatment server-side. '' if
      // nothing pinned / no diff available.
      const repoFiles = buildPinnedFiles();
      const repoDiff = buildDiff();

      try {
        // Get or create session for this agent
        let sessionId = await getOrCreateSession(targetAgent.id);
        if (!sessionId) throw new Error('Failed to create session');

        // Send and get response (HTTP transport — synchronous).
        // If the cached session is stale (server restarted), retry once
        // with a fresh session.
        let data;
        try {
          data = await sendMessage(sessionId, content, repoContext, repoFiles, repoDiff);
        } catch (sendErr: any) {
          if (isStaleSessionError(sendErr)) {
            sessionId = await getOrCreateSession(targetAgent.id, true);
            if (!sessionId) throw sendErr;
            data = await sendMessage(sessionId, content, repoContext, repoFiles, repoDiff);
          } else {
            throw sendErr;
          }
        }

        // Extract agent response
        const agentResponse = data?.agentResponse;
        if (agentResponse && agentResponse.text) {
          // The backend tells us which agent actually voiced the reply via
          // `actualAgent`. For the explicit @mention case this matches
          // `targetAgent` already; for the inferred-routing same-model
          // passthrough (#97), the specialist's content gets attributed to
          // the specialist instead of pretending Buddy "voiced" it. Find the
          // matching agent record so the color + id render correctly; fall
          // back to targetAgent if the backend didn't send the field (older
          // backend or unrecognized name).
          const actualName: string =
            (typeof agentResponse.actualAgent === 'string' && agentResponse.actualAgent) ||
            targetAgent.name;
          const actualAgent =
            agents.find((a) => a.name === actualName) || targetAgent;
          const responseMsg: ChatMessage = {
            id: agentResponse.responseId || `agent-${Date.now()}`,
            authorId: actualAgent.id,
            authorName: actualAgent.name,
            isAgent: true,
            content: agentResponse.text,
            timestamp: Date.now(),
            agentColor: actualAgent.color,
          };
          // Codex #98 r2 MINOR — the poller may have WON the race: it polls
          // at 1s, and the backend now publishes the to="User" channel copy
          // (id=rid) during the request, before this handler runs. If the
          // poller already rendered `${rid}-send`, skip our push — its copy
          // is the same suffixed text with the same author. (The reverse
          // order is already safe: the poller skips on the bare id we
          // register below.)
          const pollerWon = seenMessageIds.has(`${responseMsg.id}-send`);
          seenMessageIds.add(responseMsg.id);
          // The poller (above, ~line 580) generates `${id}-send` for any
          // msg.to === 'User'. The backend now reuses the same `resp-<uuid>`
          // id on both `channel.publish` and the `agentResponse.responseId`
          // return path, so the poller's `${id}-send` variant is also
          // pre-registered here to keep dedup honest across the two sources.
          seenMessageIds.add(`${responseMsg.id}-send`);
          if (!pollerWon) {
            allMessages = [...allMessages, responseMsg];
            saveMessagesFor(activeSessionId, allMessages);
            queryClient.setQueryData<ChatMessage[]>(['allMessages', activeSessionId], allMessages);
          }

          // Log to Intel feed (unconditional — the poller path never logs
          // Intel events, so this is the only record of the reply either way)
          pushEvent('message', actualAgent.name, agentResponse.text.slice(0, 100));
        } else {
          // Agent didn't respond — add error message
          const errMsg: ChatMessage = {
            id: `err-${Date.now()}`,
            authorId: targetAgent.id,
            authorName: targetAgent.name,
            isAgent: true,
            content: `${targetAgent.name} did not respond. The agent may be busy or temporarily unavailable.`,
            timestamp: Date.now(),
            agentColor: targetAgent.color,
          };
          seenMessageIds.add(errMsg.id);
          allMessages = [...allMessages, errMsg];
          saveMessagesFor(activeSessionId, allMessages);
          queryClient.setQueryData<ChatMessage[]>(['allMessages', activeSessionId], allMessages);
        }

        return data;
      } catch (err: any) {
        // Show the real error message from the server
        const serverMsg = err?.serverError || err?.message || '';
        let displayMsg: string;
        if (serverMsg.includes('rate') || serverMsg.includes('Limit') || serverMsg.includes('TPM') || serverMsg.includes('too large')) {
          displayMsg = `${targetAgent.name} hit a rate limit. Try again in a moment or use a shorter message.`;
        } else if (serverMsg.includes('Unauthorized') || serverMsg.includes('API key')) {
          // CONNECT tab is hidden for the demo — point at the backend .env path.
          displayMsg = `${targetAgent.name} has an invalid 0G credential. Check backend/.env (OG_KEY / OG_BASE_URL / OG_MODEL).`;
        } else if (serverMsg.includes('Not Found') || serverMsg.includes('404')) {
          displayMsg = `${targetAgent.name} could not reach the 0G provider. Check OG_BASE_URL and OG_MODEL in backend/.env.`;
        } else {
          displayMsg = `Cannot reach ${targetAgent.name}. ${serverMsg || 'The agent may be offline or misconfigured.'}`;
        }
        const errMsg: ChatMessage = {
          id: `err-${Date.now()}`,
          authorId: targetAgent.id,
          authorName: targetAgent.name,
          isAgent: true,
          content: displayMsg,
          timestamp: Date.now(),
          agentColor: targetAgent.color,
        };
        seenMessageIds.add(errMsg.id);
        allMessages = [...allMessages, errMsg];
        saveMessagesFor(activeSessionId, allMessages);
        queryClient.setQueryData<ChatMessage[]>(['allMessages', activeSessionId], allMessages);
        throw err;
      } finally {
        setTypingAgent(null);
      }
    },
  });
}

const REFERENTIAL_FOLLOWUP_RE = /\b(this|that|these|those|it|them|links?|above|earlier|previous|same|break down|for these)\b/i;

function stripMentions(content: string): string {
  return content.replace(/@([\w][\w\s]*[\w])(?=\s|$|[.,!?])/g, '').trim();
}

function truncateContext(content: string, maxLength = 900): string {
  const normalized = content.replace(/\s+/g, ' ').trim();
  if (normalized.length <= maxLength) return normalized;
  return `${normalized.slice(0, maxLength - 3)}...`;
}

function shouldAttachRecentContext(content: string, targetAgentName: string): boolean {
  const lower = content.toLowerCase();
  const hasExplicitMention = lower.includes(`@${targetAgentName.toLowerCase()}`);
  const stripped = stripMentions(content);
  const wordCount = stripped ? stripped.split(/\s+/).length : 0;
  return hasExplicitMention && (REFERENTIAL_FOLLOWUP_RE.test(stripped) || wordCount <= 8);
}

function enrichAgentMessage(content: string, targetAgentName: string): string {
  if (!shouldAttachRecentContext(content, targetAgentName)) return content;

  const recentContext = [...allMessages]
    .reverse()
    .find((msg) => msg.isAgent && msg.authorName === targetAgentName);

  if (!recentContext) return content;

  return `${content}

[Recent context from ${targetAgentName}'s previous message]
${truncateContext(recentContext.content)}

Use that context to resolve references like "these", "those", "the links", or "the list above".`;
}

// ── Find target agent from @mention or content domain ──

const AGENT_DOMAINS: Record<string, string[]> = {
  Chief: ['task', 'priority', 'standup', 'meeting', 'schedule', 'deadline', 'plan', 'coordinate', 'delegate', 'assign'],
  Hawk: ['code', 'review', 'security', 'bug', 'vulnerability', 'test', 'audit', 'PR', 'commit', 'smart contract', 'solidity'],
  Radar: ['research', 'documentation', 'dependency', 'CVE', 'breaking change', 'migration', 'tutorial', 'github'],
  'Bounty Hunter': ['hackathon', 'bounty', 'grant', 'opportunity', 'job', 'freelance', 'competition', 'prize'],
  Buddy: ['food', 'lunch', 'dinner', 'restaurant', 'hotel', 'break', 'rest', 'wellness', 'coffee', 'snack', 'exercise', 'stretch', 'morale', 'celebrate', 'location', 'cafe', 'pizza', 'recommend'],
};

function findTargetAgent(content: string, agents: AgentInfo[]): AgentInfo {
  // [buddies-reachy demo patch 3] Explicit @mention or agent-name -> that agent
  // answers AS itself (the bubble shows that agent). Anything untagged -> Buddy,
  // the receptionist, who relays the specialist's answer. This mirrors the
  // backend triage so the displayed author matches who actually answers.
  const mention = content.match(/@([\w][\w\s]*[\w])(?=\s|$|[.,!?])/);
  if (mention) {
    const name = mention[1].trim().toLowerCase();
    const found = agents.find((a) => a.name.toLowerCase() === name);
    if (found) return found;
  }

  // Bare agent name in text counts as explicit too.
  const lower = content.toLowerCase();
  for (const agent of agents) {
    if (lower.includes(agent.name.toLowerCase())) return agent;
  }

  // Untagged: Buddy is the receptionist for everything else.
  return agents.find((a) => a.name === 'Buddy') || agents[0];
}

// ── Autonomous Messages Poller (Dashboard-level, single owner) ──

const seenActivityIds = new Set<string>();

/**
 * Single polling owner for autonomous messages. Call this in Dashboard.tsx
 * (always mounted). WarRoomTimeline and useMessages read from the shared cache.
 * Pushes new messages to the INTEL activity feed.
 */
export function useAutonomousPoller() {
  const { data } = useQuery({
    queryKey: AUTONOMOUS_MESSAGES_KEY,
    queryFn: getAutonomousMessages,
    refetchInterval: 1_000,
    staleTime: 500,
  });

  // Push new messages to INTEL activity feed (runs only when data reference changes)
  useEffect(() => {
    if (!data) return;
    const sessionStart = getFilterStart();
    for (const msg of data) {
      if (!msg.id || seenActivityIds.has(msg.id)) continue;
      // Age check BEFORE marking seen, and skip without trapping: the server
      // anchor (getFilterStart) may still be the browser-clock fallback for the
      // first ~300ms, which can transiently clip the standup. Marking seen here
      // would lose it permanently; leaving it unseen lets a later tick re-push.
      if (msg.timestamp && msg.timestamp < sessionStart) continue;
      seenActivityIds.add(msg.id);

      // Push initiating message
      const eventType = msg.to === 'User' ? 'message' as const : 'system' as const;
      pushEvent(eventType, msg.from, msg.content?.slice(0, 120) || 'Agent activity');

      // Push response side (agent-to-agent exchanges show both sides)
      if (msg.response && msg.to && msg.to !== 'User') {
        pushEvent('system', msg.to, msg.response.slice(0, 120));
      }
    }
  }, [data]);
}

// ── Agent States ──

export function useAgentStates() {
  return useQuery<AgentState[]>({
    queryKey: ['agentStates'],
    queryFn: getAgentStates,
    refetchInterval: 3_000,
  });
}

// ── 0G Receipt Trail ──

export interface Receipt {
  agent: string;
  provider: string;
  model: string;
  status: string;
  latencyMs: number;
  kind: string;
  timestamp: number;
}

export function useReceipts() {
  return useQuery<Receipt[]>({
    queryKey: ['receipts'],
    queryFn: getReceipts as () => Promise<Receipt[]>,
    refetchInterval: 3_000,
  });
}
