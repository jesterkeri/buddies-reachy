import { useSyncExternalStore } from 'react';
import { CONFIG_SERVER } from '../../api/config';
import { apiFetch } from '../../api/apiFetch';

export interface SessionState {
  active: boolean;
  startTime: number | null;
  // SERVER-clock session start (epoch ms), returned by /session-event START.
  // The war-room/chat feed filters `msg.timestamp >= start`, but msg.timestamp
  // is stamped by the BACKEND while startTime is the browser's local clock. On a
  // hosted deploy the two differ by ~1s, so the standup (stamped just-before the
  // browser start) gets filtered out — the bug where the standup shows on
  // localhost but never on the live URL. Filter against THIS instead, so it's
  // server-clock vs server-clock. null until the START response lands (the
  // browser clock is the fallback in that ~300ms gap). NOT used for timers —
  // getElapsedSeconds/getNextBreakIn keep using startTime (browser-local is
  // correct for a countdown the user sees).
  serverStartTime: number | null;
  endedAt: number | null;
  breakStyle: string;
  totalBreaksTaken: number;
  lastBreakAt: number | null;
  // User-configurable values for the "custom" break style
  customWorkMin: number;
  customRestMin: number;
}

const STORAGE_KEY = 'buddies-session';

// Default break intervals in minutes
const BREAK_INTERVALS: Record<string, { work: number; rest: number }> = {
  'pomodoro': { work: 25, rest: 5 },
  'deep-work': { work: 90, rest: 15 },
  '52-17': { work: 52, rest: 17 },
  'ultradian': { work: 120, rest: 20 },
  'flowtime': { work: 45, rest: 10 },
  'custom': { work: 30, rest: 5 }, // overridden by state.customWorkMin / customRestMin
};

function loadState(): SessionState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      return { ...defaultState(), ...parsed };
    }
    return defaultState();
  } catch {
    return defaultState();
  }
}

function defaultState(): SessionState {
  return {
    // [buddies-reachy demo patch 4 — reverted] Session starts INACTIVE so the
    // user clicks START, which fires the session-start standup (Buddy greets with
    // the roster). Auto-active suppressed that. canSend becomes true after START.
    active: false,
    startTime: null,
    serverStartTime: null,
    endedAt: null,
    breakStyle: 'pomodoro',
    totalBreaksTaken: 0,
    lastBreakAt: null,
    customWorkMin: 30,
    customRestMin: 5,
  };
}

function saveState(s: SessionState): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(s));
}

// ── Listeners (for useSyncExternalStore) ──
type Listener = () => void;
const listeners = new Set<Listener>();
let state = loadState();

// Monotonic session generation, bumped on every startSession(). The async
// /session-event START response carries the server clock back; we only apply it
// to serverStartTime if THIS is still the generation that issued the request.
// Without it a stale late response from session A (started, ended, then a new
// session B started before A's response landed) would overwrite B's anchor with
// A's earlier clock — state.active alone can't tell A from B. Transient (not in
// SessionState): a page reload has no in-flight request, so resetting to 0 is safe.
let startGeneration = 0;

function notify(): void {
  saveState(state);
  listeners.forEach((l) => l());
}

// ── Lifecycle callbacks (for hooks.ts to register without circular imports) ──
type LifecycleCallback = (event: 'start' | 'end') => void;
const lifecycleCallbacks = new Set<LifecycleCallback>();

export function registerSessionLifecycle(cb: LifecycleCallback): () => void {
  lifecycleCallbacks.add(cb);
  return () => lifecycleCallbacks.delete(cb);
}

function fireLifecycle(event: 'start' | 'end'): void {
  lifecycleCallbacks.forEach((cb) => {
    try { cb(event); } catch {}
  });
}

// Lifecycle contract (persistence Phase 1 §2): include session_id + user_id +
// timing so the backend can key the memory write/read against the right session.
// session_id is the activeSessionId managed by hooks.ts (localStorage
// 'buddies-active-session'); user_id is the entity id from
// types/index.ts:getUserEntityId() (localStorage 'buddies-entity-id'). Read
// straight from localStorage to avoid a circular import on hooks.ts.
function notifyBackend(event: 'start' | 'end'): void {
  let session_id = '';
  let user_id = '';
  try {
    session_id = localStorage.getItem('buddies-active-session') || '';
    user_id = localStorage.getItem('buddies-entity-id') || '';
  } catch {}
  // Tag this request to the current session generation so a stale late response
  // can't re-anchor a newer session (see startGeneration doc).
  const sentGeneration = startGeneration;
  apiFetch(`${CONFIG_SERVER}/session-event`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      event,
      session_id,
      user_id,
      started_at: state.startTime,
      ended_at: event === 'end' ? state.endedAt ?? Date.now() : null,
      timestamp: Date.now(),
    }),
  })
    .then((res) => (event === 'start' && res.ok ? res.json() : null))
    .then((body) => {
      // Anchor the feed filter to the server clock the standup was stamped with.
      // Apply ONLY if the session is still active AND this is still the same
      // generation that issued the request — otherwise a stale response from an
      // ended/superseded session would set a too-early anchor and bleed its old
      // feed into the current one (Codex MAJOR).
      if (
        body && typeof body.server_time === 'number'
        && state.active && sentGeneration === startGeneration
      ) {
        state = { ...state, serverStartTime: body.server_time };
        notify();
      }
    })
    .catch(() => {});
}

// ── Public API ──

export function getSessionState(): SessionState {
  return state;
}

/**
 * The session-start reference the war-room/chat feed should filter against.
 * Prefer the SERVER clock (skew-proof — the standup is stamped by the backend);
 * fall back to the browser clock for the brief gap before the START response
 * lands, and to 0 when no session is active (show everything). See the
 * serverStartTime field doc for why a single clock matters.
 */
export function getFilterStart(): number {
  return state.serverStartTime ?? state.startTime ?? 0;
}

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function startSession(breakStyle?: string): void {
  if (!breakStyle) {
    try {
      const onboarding = JSON.parse(localStorage.getItem('buddies-onboarding') || '{}');
      breakStyle = onboarding?.preferences?.breakStyle || 'pomodoro';
    } catch {
      breakStyle = 'pomodoro';
    }
  }
  // Preserve customWorkMin/customRestMin across sessions — without the spread,
  // the new state literal would drop these and break custom break style
  // (getBreakInterval would return { work: undefined, rest: undefined } → NaN timer).
  state = {
    ...state,
    active: true,
    startTime: Date.now(),
    // Reset the server anchor for the NEW session; notifyBackend('start') fills
    // it from the START response. Browser startTime is the fallback meanwhile.
    serverStartTime: null,
    endedAt: null,
    breakStyle: breakStyle || 'pomodoro',
    totalBreaksTaken: 0,
    lastBreakAt: null,
  };
  // Bump BEFORE firing the request so its response is tagged to THIS session.
  startGeneration += 1;
  notify();
  fireLifecycle('start');
  notifyBackend('start');
}

export function endSession(): void {
  state = {
    ...state,
    active: false,
    endedAt: Date.now(),
  };
  notify();
  fireLifecycle('end');
  notifyBackend('end');
}

export function resetIdentitySessionState(): void {
  state = defaultState();
  notify();
}

export function takeBreak(): void {
  state = {
    ...state,
    totalBreaksTaken: state.totalBreaksTaken + 1,
    lastBreakAt: Date.now(),
  };
  notify();
}

/**
 * Switch session type WITHOUT losing elapsed work time.
 * The current cycle's start point (lastBreakAt or startTime) is preserved,
 * so a switch from pomodoro at 20 min into deep-work shows 70 min remaining,
 * not 90. The total session duration is also unaffected.
 */
export function setBreakStyle(breakStyle: string): void {
  if (!BREAK_INTERVALS[breakStyle]) return;
  state = {
    ...state,
    breakStyle,
    // Intentionally do NOT touch lastBreakAt or startTime — we want the
    // existing elapsed time to carry over into the new interval.
  };
  notify();
}

/**
 * Set custom work/rest durations and switch to the custom style in one call.
 */
export function setCustomDurations(workMin: number, restMin: number): void {
  // Sanity bounds
  const work = Math.max(1, Math.min(480, Math.round(workMin)));
  const rest = Math.max(1, Math.min(120, Math.round(restMin)));
  state = {
    ...state,
    customWorkMin: work,
    customRestMin: rest,
    breakStyle: 'custom',
  };
  notify();
}

export function getAvailableBreakStyles(): string[] {
  return Object.keys(BREAK_INTERVALS);
}

export function getElapsedSeconds(): number {
  if (!state.active || !state.startTime) return 0;
  return Math.floor((Date.now() - state.startTime) / 1000);
}

export function getBreakInterval(): { work: number; rest: number } {
  if (state.breakStyle === 'custom') {
    return { work: state.customWorkMin, rest: state.customRestMin };
  }
  return BREAK_INTERVALS[state.breakStyle] || BREAK_INTERVALS.pomodoro;
}

export function getNextBreakIn(): number {
  if (!state.active || !state.startTime) return 0;
  const interval = getBreakInterval();
  const workMs = interval.work * 60 * 1000;
  const lastRef = state.lastBreakAt || state.startTime;
  const elapsed = Date.now() - lastRef;
  const remaining = workMs - elapsed;
  return Math.max(0, Math.floor(remaining / 1000));
}

export function isBreakDue(): boolean {
  return state.active && getNextBreakIn() === 0;
}

export function useSession(): SessionState {
  return useSyncExternalStore(subscribe, getSessionState);
}
