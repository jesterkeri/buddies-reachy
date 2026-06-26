import { useEffect, useMemo, useState } from 'react';
import {
  getReachyHealth, reachyPose, reachySay, reachyAnimate, reachyIdle, reachyBody, getReachyBodyStatus,
  type ReachyHealth, type ReachyBodyStatus, type ReachyBodyAction,
} from '../../api/hooks';

// Buddy is the only embodied agent; these are her body expressions. Each maps to
// an underlying signature pose in the adapter, but the UI shows plain gestures so
// it never reads as five separate agents driving the robot.
// Each pose has its own short R2-D2-style "phrase": a run of swept, warbling
// blips. freq -> to is a pitch glide; the warble LFO gives the droid character.
type R2Note = { freq: number; to?: number; dur: number; type?: OscillatorType };
const POSES: { label: string; agent: string; phrase: R2Note[] }[] = [
  { label: 'Greet', agent: 'Buddy', phrase: [
    { freq: 620, to: 1180, dur: 0.10 }, { freq: 980, to: 1500, dur: 0.08 }, { freq: 1320, dur: 0.07, type: 'triangle' },
  ] },
  { label: 'Attentive', agent: 'Chief', phrase: [
    { freq: 860, to: 520, dur: 0.09 }, { freq: 700, to: 1060, dur: 0.11 },
  ] },
  { label: 'Focus', agent: 'Hawk', phrase: [
    { freq: 1060, to: 600, dur: 0.13 }, { freq: 720, to: 920, dur: 0.07 },
  ] },
  { label: 'Scan', agent: 'Radar', phrase: [
    { freq: 520, to: 1260, dur: 0.10 }, { freq: 1260, to: 520, dur: 0.10 }, { freq: 780, dur: 0.06 },
  ] },
  { label: 'Alert', agent: 'Bounty Hunter', phrase: [
    { freq: 1200, dur: 0.05 }, { freq: 1520, dur: 0.05 }, { freq: 1880, to: 1400, dur: 0.08 },
  ] },
  { label: 'Neutral', agent: 'neutral', phrase: [
    { freq: 660, to: 420, dur: 0.14, type: 'sine' },
  ] },
];

// Multi-step animations (the backend choreographs the moves); each gets its own
// longer R2 phrase.
const ANIMATIONS: { label: string; name: string; phrase: R2Note[] }[] = [
  { label: 'Dance', name: 'dance', phrase: [
    { freq: 700, to: 1150, dur: 0.09 }, { freq: 1100, to: 720, dur: 0.09 }, { freq: 920, to: 1450, dur: 0.09 }, { freq: 1300, dur: 0.07, type: 'triangle' },
  ] },
  { label: 'Nod', name: 'nod', phrase: [{ freq: 820, to: 600, dur: 0.10 }, { freq: 700, to: 920, dur: 0.10 }] },
  { label: 'Shake', name: 'shake', phrase: [{ freq: 620, to: 920, dur: 0.08 }, { freq: 920, to: 620, dur: 0.08 }, { freq: 740, dur: 0.06 }] },
  { label: 'Wiggle', name: 'wiggle', phrase: [{ freq: 1000, to: 1450, dur: 0.06 }, { freq: 1250, to: 950, dur: 0.06 }, { freq: 1150, to: 1550, dur: 0.06 }] },
  { label: 'Look', name: 'look_around', phrase: [{ freq: 540, to: 1150, dur: 0.12 }, { freq: 1150, to: 540, dur: 0.12 }] },
  { label: 'Celebrate', name: 'celebrate', phrase: [{ freq: 900, to: 1500, dur: 0.07 }, { freq: 1350, to: 1850, dur: 0.07 }, { freq: 1650, to: 2050, dur: 0.08 }, { freq: 1950, dur: 0.06 }] },
];

// Tiny R2-D2 synth: plays a phrase of swept square-wave blips with a fast
// vibrato (warble). Reuses one AudioContext; silent if Web Audio is blocked.
let _audioCtx: AudioContext | null = null;
function playR2Sound(phrase: R2Note[]) {
  try {
    if (!_audioCtx) {
      const Ctx = window.AudioContext
        || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      _audioCtx = new Ctx();
    }
    const ctx = _audioCtx;
    if (ctx.state === 'suspended') void ctx.resume();
    let t = ctx.currentTime;
    for (const n of phrase) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = n.type || 'square';
      osc.frequency.setValueAtTime(n.freq, t);
      if (n.to) osc.frequency.exponentialRampToValueAtTime(Math.max(40, n.to), t + n.dur);
      // warble (fast vibrato) — the droid character
      const lfo = ctx.createOscillator();
      const lfoGain = ctx.createGain();
      lfo.type = 'sine';
      lfo.frequency.value = 30;
      lfoGain.gain.value = n.freq * 0.05;
      lfo.connect(lfoGain);
      lfoGain.connect(osc.frequency);
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.13, t + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + n.dur);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t);
      lfo.start(t);
      osc.stop(t + n.dur + 0.02);
      lfo.stop(t + n.dur + 0.02);
      t += n.dur + 0.025;
    }
  } catch {
    /* audio unavailable — ignore */
  }
}

function ReachyControls({ acting, voiceText, actionMsg, idle, onPose, onAnimate, onSay, onVoiceChange, onIdleToggle }: {
  acting: string | null;
  voiceText: string;
  actionMsg: string;
  idle: boolean;
  onPose: (agent: string) => void;
  onAnimate: (name: string) => void;
  onSay: () => void;
  onVoiceChange: (text: string) => void;
  onIdleToggle: () => void;
}) {
  return (
    <div className="space-y-3">
      <div>
        <p className="text-[10px] font-mono uppercase text-white/40 mb-2">Poses — Buddy's expressions</p>
        <div className="grid grid-cols-3 gap-2">
          {POSES.map((p) => (
            <button
              key={p.label}
              type="button"
              disabled={acting !== null}
              onClick={() => onPose(p.agent)}
              className="py-2 border-2 border-ink font-display text-[11px] uppercase disabled:opacity-50 transition-all hover:translate-x-[1px] hover:translate-y-[1px]"
              style={{
                backgroundColor: acting === p.agent ? '#22c55e' : '#232A38',
                color: acting === p.agent ? '#0A0A0A' : '#F2F4F3',
              }}
            >
              {p.label}
            </button>
          ))}
        </div>
      </div>
      <div>
        <p className="text-[10px] font-mono uppercase text-white/40 mb-2">Animations</p>
        <div className="grid grid-cols-3 gap-2">
          {ANIMATIONS.map((a) => (
            <button
              key={a.name}
              type="button"
              disabled={acting !== null}
              onClick={() => onAnimate(a.name)}
              className="py-2 border-2 border-ink font-display text-[11px] uppercase disabled:opacity-50 transition-all hover:translate-x-[1px] hover:translate-y-[1px]"
              style={{
                backgroundColor: acting === a.name ? '#22c55e' : '#3a2f4a',
                color: acting === a.name ? '#0A0A0A' : '#F2F4F3',
              }}
            >
              {a.label}
            </button>
          ))}
        </div>
      </div>
      <div className="flex items-center justify-between border-2 border-white/10 bg-black/25 px-3 py-2">
        <span className="text-[10px] font-mono uppercase text-white/55">Idle animation</span>
        <button
          type="button"
          onClick={onIdleToggle}
          className="px-3 py-1 border-2 border-ink font-display text-[10px] uppercase"
          style={{ backgroundColor: idle ? '#22c55e' : '#232A38', color: idle ? '#0A0A0A' : '#F2F4F3' }}
        >
          {idle ? 'On' : 'Off'}
        </button>
      </div>
      <div>
        <p className="text-[10px] font-mono uppercase text-white/40 mb-2">Voice — Buddy speaks aloud</p>
        <div className="flex gap-2">
          <input
            value={voiceText}
            onChange={(e) => onVoiceChange(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') onSay(); }}
            placeholder="Type something for Buddy to say..."
            className="flex-1 px-3 py-2 bg-black/30 border-2 border-white/15 text-white text-[11px] font-mono focus:outline-none focus:border-[#F9D616]"
          />
          <button
            type="button"
            disabled={acting !== null || !voiceText.trim()}
            onClick={onSay}
            className="px-4 py-2 border-2 border-ink font-display text-xs uppercase disabled:opacity-50"
            style={{ backgroundColor: '#2BB6B3', color: '#0A0A0A' }}
          >
            {acting === 'say' ? '...' : 'Speak'}
          </button>
        </div>
      </div>
      <p className="text-[10px] font-mono text-white/55 border-2 border-white/10 bg-black/25 p-2">
        {actionMsg || 'Click a pose to drive the body, or type for Buddy to speak. Watch the SIM VIEW.'}
      </p>
    </div>
  );
}

type Mode = 'sim' | 'hardware';

const COMMANDS = {
  install: '.\\.venv\\Scripts\\python -m pip install "reachy-mini[mujoco]" pillow pyttsx3',
  sim: 'reachy-mini-daemon --sim --no-media',
  poses: '.\\.venv\\Scripts\\python reachy\\reachy_adapter.py',
  voice: '.\\.venv\\Scripts\\python reachy\\voice.py',
  feed: '.\\.venv\\Scripts\\python reachy\\voice.py --listen-feed',
  simview: '.\\.venv\\Scripts\\python reachy\\sim_bridge.py',
};

function CopyButton({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      setCopied(false);
    }
  };

  return (
    <button
      type="button"
      onClick={copy}
      className="px-2 py-1 border-2 border-ink text-[9px] font-display uppercase transition-all hover:translate-x-[1px] hover:translate-y-[1px]"
      style={{ backgroundColor: copied ? '#22c55e' : '#F9D616', color: '#0A0A0A' }}
      title="Copy command"
    >
      {copied ? 'COPIED' : 'COPY'}
    </button>
  );
}

function CommandRow({ label, command, note }: { label: string; command: string; note?: string }) {
  return (
    <div className="border-2 border-white/10 bg-[#10131b] p-3">
      <div className="flex items-center justify-between gap-3 mb-2">
        <span className="font-display text-xs text-white">{label}</span>
        <CopyButton value={command} />
      </div>
      <code className="block text-[11px] font-mono text-[#F9D616] break-all">{command}</code>
      {note && <p className="mt-2 text-[10px] font-mono text-white/45">{note}</p>}
    </div>
  );
}

// "Wake the body" entry point. The button-driven twin of the chat path: the
// backend spawns the daemon (+ sim bridge for sim) on the machine it runs on.
// Owner only; reports "disabled" on the hosted demo / with the kill switch off.
function BodyPowerCard({ status, busy, onStart, onStop }: {
  status: ReachyBodyStatus | null;
  busy: ReachyBodyAction | null;
  onStart: (action: ReachyBodyAction) => void;
  onStop: () => void;
}) {
  const disabled = status?.enabled === false;
  const running = !!status?.running;
  return (
    <div className="border-2 border-ink bg-[#1a1d27] shadow-[3px_3px_0px_var(--color-ink)]">
      <div className="px-4 py-2 border-b-2 border-ink flex items-center justify-between" style={{ backgroundColor: '#0A0A0A' }}>
        <span className="font-display text-sm text-[#F9D616]">BODY POWER</span>
        <span className="text-[9px] font-mono text-white/40">
          {running ? `running · ${status?.mode || 'sim'}` : 'start the body from here or chat'}
        </span>
      </div>
      <div className="p-3 space-y-3">
        <p className="text-[11px] font-mono text-white/55 leading-relaxed">
          Buddy can do this from chat too: say "start reachy" or "connect the reachy hardware" and she starts it for you. Owner only, and only on a local backend (the hosted demo can't reach your machine).
        </p>
        {disabled ? (
          <p className="text-[10px] font-mono text-white/45 border-2 border-white/10 bg-black/25 p-2">
            Local body control is disabled here (hosted demo, or BUDDIES_BODY_SPAWN=0). Run the backend on your own machine to use it.
          </p>
        ) : (
          <div className="grid grid-cols-3 gap-2">
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => onStart('start-sim')}
              className="py-2 border-2 border-ink font-display text-[11px] uppercase disabled:opacity-50 transition-all hover:translate-x-[1px] hover:translate-y-[1px]"
              style={{ backgroundColor: running && status?.mode === 'sim' ? '#22c55e' : '#2BB6B3', color: '#0A0A0A' }}
            >
              {busy === 'start-sim' ? '...' : 'Start sim'}
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => onStart('start-hardware')}
              className="py-2 border-2 border-ink font-display text-[11px] uppercase disabled:opacity-50 transition-all hover:translate-x-[1px] hover:translate-y-[1px]"
              style={{ backgroundColor: running && status?.mode === 'hardware' ? '#22c55e' : '#F9D616', color: '#0A0A0A' }}
            >
              {busy === 'start-hardware' ? '...' : 'Connect HW'}
            </button>
            <button
              type="button"
              disabled={busy !== null || !running}
              onClick={onStop}
              className="py-2 border-2 border-ink font-display text-[11px] uppercase disabled:opacity-50 transition-all hover:translate-x-[1px] hover:translate-y-[1px]"
              style={{ backgroundColor: '#E41937', color: '#F2F4F3' }}
            >
              {busy === 'stop' ? '...' : 'Stop'}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function StatusPill({ label, tone }: { label: string; tone: 'ready' | 'pending' | 'manual' }) {
  const colors = {
    ready: '#22c55e',
    pending: '#F9D616',
    manual: '#2BB6B3',
  };
  return (
    <span
      className="inline-flex items-center px-2 py-1 border-2 border-ink text-[9px] font-mono font-bold uppercase"
      style={{ backgroundColor: colors[tone], color: '#0A0A0A' }}
    >
      {label}
    </span>
  );
}

function HealthDot({ ok, label }: { ok: boolean; label: string }) {
  return (
    <div className="flex items-center justify-between gap-3 border-2 border-white/10 bg-black/20 px-3 py-2">
      <span className="text-[10px] font-mono uppercase text-white/50">{label}</span>
      <span
        className="w-3 h-3 border-2 border-ink"
        style={{ backgroundColor: ok ? '#22c55e' : '#E41937' }}
      />
    </div>
  );
}

function ConnectionCard({
  mode,
  active,
  health,
  loading,
  onCheck,
  onMoveCheck,
}: {
  mode: Mode;
  active: boolean;
  health: ReachyHealth | null;
  loading: boolean;
  onCheck: () => void;
  onMoveCheck: () => void;
}) {
  const title = mode === 'sim' ? 'SIM CONNECTION' : 'HARDWARE CONNECTION';
  const subtitle = mode === 'sim'
    ? 'daemon target: reachy-mini-daemon --sim --no-media'
    : 'daemon target: physical Reachy Mini';
  return (
    <div
      className="border-2 border-ink shadow-[3px_3px_0px_var(--color-ink)] overflow-hidden"
      style={{ backgroundColor: active ? '#1a1d27' : '#232A38' }}
    >
      <div className="px-4 py-2 border-b-2 border-ink flex items-center justify-between" style={{ backgroundColor: '#0A0A0A' }}>
        <div>
          <span className="font-display text-sm" style={{ color: active ? '#F9D616' : '#F2F4F3' }}>{title}</span>
          <p className="text-[9px] font-mono text-white/35">{subtitle}</p>
        </div>
        <span
          className="px-2 py-1 border-2 border-ink text-[9px] font-mono font-bold uppercase"
          style={{ backgroundColor: health?.ok ? '#22c55e' : '#E41937', color: '#0A0A0A' }}
        >
          {health?.ok ? 'READY' : 'NOT READY'}
        </span>
      </div>
      <div className="p-3 space-y-3">
        <div className="grid grid-cols-2 gap-2">
          <HealthDot ok={!!health?.sdk_installed} label="SDK" />
          <HealthDot ok={!!health?.daemon_cli_found} label="CLI" />
          <HealthDot ok={!!health?.adapter_loaded} label="Adapter" />
          <HealthDot ok={!!health?.connected} label="Body" />
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={onCheck}
            disabled={loading}
            className="flex-1 py-2 border-2 border-ink font-display text-xs uppercase disabled:opacity-50"
            style={{ backgroundColor: '#2BB6B3', color: '#0A0A0A' }}
          >
            {loading ? 'CHECKING' : 'CHECK'}
          </button>
          <button
            type="button"
            onClick={onMoveCheck}
            disabled={loading}
            className="flex-1 py-2 border-2 border-ink font-display text-xs uppercase disabled:opacity-50"
            style={{ backgroundColor: '#F9D616', color: '#0A0A0A' }}
          >
            MOVE TEST
          </button>
        </div>
        <div className="min-h-14 border-2 border-white/10 bg-black/25 p-2">
          <p className="text-[10px] font-mono text-white/55">
            {health
              ? health.error || (health.motion_tested ? 'Motion check completed.' : 'Connection check completed.')
              : 'No health check run yet.'}
          </p>
          {health?.daemon_cli && (
            <p className="mt-1 text-[9px] font-mono text-white/25 break-all">{health.daemon_cli}</p>
          )}
        </div>
      </div>
    </div>
  );
}

export default function ReachyMiniTab() {
  const [mode, setMode] = useState<Mode>('sim');
  const [simUrl, setSimUrl] = useState('http://localhost:6080');
  const [health, setHealth] = useState<Record<Mode, ReachyHealth | null>>({ sim: null, hardware: null });
  const [checking, setChecking] = useState<Mode | null>(null);
  const [streamOn, setStreamOn] = useState(false);
  const [simExpanded, setSimExpanded] = useState(false);
  const [acting, setActing] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState('');
  const [voiceText, setVoiceText] = useState('');
  const [idle, setIdle] = useState(false);
  const [bodyStatus, setBodyStatus] = useState<ReachyBodyStatus | null>(null);
  const [bodyBusy, setBodyBusy] = useState<ReachyBodyAction | null>(null);
  const canEmbed = useMemo(() => /^https?:\/\//i.test(simUrl.trim()), [simUrl]);

  // Reflect any already-running daemon/bridge (and the disabled state on the
  // hosted demo) on mount. Silent on failure — a non-owner just sees no card.
  useEffect(() => {
    let cancelled = false;
    getReachyBodyStatus()
      .then((s) => { if (!cancelled) setBodyStatus(s); })
      .catch(() => { /* not reachable / not owner — leave the card in its default */ });
    return () => { cancelled = true; };
  }, []);

  const runBody = async (action: ReachyBodyAction) => {
    setBodyBusy(action);
    setActionMsg('');
    try {
      const s = await reachyBody(action);
      setBodyStatus(s);
      // the control single-flight can return ok:false (busy / timed out) with a
      // 200; surface that honestly instead of the optimistic "starting" message.
      if (s.ok === false) {
        setActionMsg(s.error || 'body control is busy, try again in a moment');
        return;
      }
      if (action === 'stop') {
        setStreamOn(false);
        setActionMsg('Stopped the local daemon and sim bridge.');
      } else if (action === 'start-sim') {
        // light the SIM VIEW; the bridge shows "connecting" until frames arrive
        setMode('sim');
        setSimUrl(s.bridge_url || 'http://localhost:6080');
        setStreamOn(true);
        setActionMsg('Starting the simulator and sim view. Give it a few seconds to boot, then run CHECK.');
      } else {
        setMode('hardware');
        setActionMsg('Connecting to the Reachy Mini hardware. Give it a few seconds, then run CHECK.');
      }
    } catch (error) {
      setActionMsg(error instanceof Error ? error.message : 'body control failed');
    } finally {
      setBodyBusy(null);
    }
  };

  const runPose = async (agent: string) => {
    playR2Sound(POSES.find((p) => p.agent === agent)?.phrase ?? [{ freq: 600, to: 420, dur: 0.12 }]);
    setActing(agent);
    setActionMsg('');
    try {
      const r = await reachyPose(agent);
      setActionMsg(r.ok ? `Posed: ${agent === 'neutral' ? 'Neutral' : agent}` : (r.error || 'pose failed'));
    } catch (error) {
      setActionMsg(error instanceof Error ? error.message : 'pose failed');
    } finally {
      setActing(null);
    }
  };

  const runSay = async () => {
    const text = voiceText.trim();
    if (!text) return;
    setActing('say');
    setActionMsg('');
    try {
      const r = await reachySay(text);
      setActionMsg(r.ok ? `Buddy said: "${text}"` : (r.error || 'voice failed'));
    } catch (error) {
      setActionMsg(error instanceof Error ? error.message : 'voice failed');
    } finally {
      setActing(null);
    }
  };

  const runAnimate = async (name: string) => {
    playR2Sound(ANIMATIONS.find((a) => a.name === name)?.phrase ?? [{ freq: 800, dur: 0.1 }]);
    setActing(name);
    setActionMsg('');
    try {
      const r = await reachyAnimate(name);
      const label = ANIMATIONS.find((a) => a.name === name)?.label ?? name;
      setActionMsg(r.ok ? `Animation: ${label}` : (r.error || 'animation failed'));
    } catch (error) {
      setActionMsg(error instanceof Error ? error.message : 'animation failed');
    } finally {
      setActing(null);
    }
  };

  const toggleIdle = async () => {
    const next = !idle;
    setIdle(next);
    try {
      await reachyIdle(next);
    } catch {
      setIdle(!next); // revert on failure
    }
  };

  const runHealth = async (target: Mode, move = false) => {
    setChecking(target);
    try {
      const next = await getReachyHealth(target, move);
      setHealth((prev) => ({ ...prev, [target]: next }));
    } catch (error) {
      setHealth((prev) => ({
        ...prev,
        [target]: {
          ok: false,
          mode: target,
          sdk_installed: false,
          daemon_cli: '',
          daemon_cli_found: false,
          adapter_loaded: false,
          connected: false,
          motion_tested: false,
          error: error instanceof Error ? error.message : 'Reachy health check failed',
        },
      }));
    } finally {
      setChecking(null);
    }
  };

  return (
    <div className="h-full overflow-y-auto p-5">
      <div className="max-w-[1600px] mx-auto space-y-4">
        <div className="border-4 border-ink shadow-[6px_6px_0px_var(--color-ink)] bg-[#F2F4F3]">
          <div className="px-5 py-3 border-b-4 border-ink flex items-center justify-between gap-4" style={{ backgroundColor: '#0A0A0A' }}>
            <div>
              <h2 className="font-display text-2xl text-[#F9D616] tracking-wider">REACHY MINI</h2>
              <p className="text-[11px] font-mono text-white/50">body + voice peripheral</p>
            </div>
            <div className="flex flex-wrap gap-2 justify-end">
              <StatusPill label="adapter built" tone="ready" />
              <StatusPill label="sim smoke pending" tone="pending" />
              <StatusPill label="optional" tone="manual" />
            </div>
          </div>

          <div className="px-5 py-2 border-b-2 border-ink bg-[#10131b]">
            <p className="text-[11px] font-mono text-white/60 leading-relaxed">
              Reachy Mini is an optional desk-robot body for Buddy: she can speak and strike per-agent poses on real hardware or the MuJoCo simulator. It is fully detachable, so the web app runs fine without it. On this hosted demo the dots stay red because the robot and the simulator run on your own machine, not on the server. Follow the steps below to run it locally.
            </p>
          </div>

          <div className="grid grid-cols-1 xl:grid-cols-[1fr_520px] gap-4 p-4">
            <section className="space-y-4">
              <div className="grid grid-cols-2 border-2 border-ink">
                {(['sim', 'hardware'] as Mode[]).map((item) => (
                  <button
                    key={item}
                    type="button"
                    onClick={() => setMode(item)}
                    className="py-2 font-display text-sm uppercase border-r-2 last:border-r-0 border-ink"
                    style={{
                      backgroundColor: mode === item ? '#F9D616' : '#232A38',
                      color: mode === item ? '#0A0A0A' : '#F2F4F3',
                    }}
                  >
                    {item === 'sim' ? 'SIMULATOR' : 'HARDWARE'}
                  </button>
                ))}
              </div>

              <BodyPowerCard
                status={bodyStatus}
                busy={bodyBusy}
                onStart={runBody}
                onStop={() => runBody('stop')}
              />

              <div className="grid md:grid-cols-2 gap-3">
                <ConnectionCard
                  mode="sim"
                  active={mode === 'sim'}
                  health={health.sim}
                  loading={checking === 'sim'}
                  onCheck={() => runHealth('sim')}
                  onMoveCheck={() => runHealth('sim', true)}
                />
                <ConnectionCard
                  mode="hardware"
                  active={mode === 'hardware'}
                  health={health.hardware}
                  loading={checking === 'hardware'}
                  onCheck={() => runHealth('hardware')}
                  onMoveCheck={() => runHealth('hardware', true)}
                />
              </div>

              <div className="border-2 border-ink bg-[#1a1d27] shadow-[3px_3px_0px_var(--color-ink)]">
                <div className="px-4 py-2 border-b-2 border-ink flex items-center justify-between" style={{ backgroundColor: '#0A0A0A' }}>
                  <span className="font-display text-sm text-[#F9D616]">CONTROLS</span>
                  <span className="text-[9px] font-mono text-white/40">Buddy's body (owner only)</span>
                </div>
                <div className="p-3">
                  <ReachyControls
                    acting={acting}
                    voiceText={voiceText}
                    actionMsg={actionMsg}
                    idle={idle}
                    onPose={runPose}
                    onAnimate={runAnimate}
                    onSay={runSay}
                    onVoiceChange={setVoiceText}
                    onIdleToggle={toggleIdle}
                  />
                </div>
              </div>

              <div className="grid md:grid-cols-2 gap-3">
                <CommandRow
                  label="Install"
                  command={COMMANDS.install}
                  note="Run once inside the repo venv. The Reachy SDK stays optional and is not required by the web app."
                />
                {mode === 'sim' ? (
                  <CommandRow
                    label="Start sim daemon"
                    command={COMMANDS.sim}
                    note="Keep this terminal open while testing movement."
                  />
                ) : (
                  <CommandRow
                    label="Connect body daemon"
                    command="reachy-mini-daemon"
                    note="Use the hardware daemon mode recommended by the SDK for the robot on your network/USB setup."
                  />
                )}
                <CommandRow
                  label="Pose cycle"
                  command={COMMANDS.poses}
                  note="Pass condition: adapter prints body connected and cycles each agent pose."
                />
                <CommandRow
                  label="Voice loop"
                  command={COMMANDS.voice}
                  note="Requires BUDDIES_REACHY_DEVICE_TOKEN and a running backend."
                />
              </div>

              <div className="border-2 border-ink bg-[#1a1d27] shadow-[3px_3px_0px_var(--color-ink)]">
                <div className="px-4 py-2 border-b-2 border-ink flex items-center justify-between" style={{ backgroundColor: '#0A0A0A' }}>
                  <span className="font-display text-sm text-[#2BB6B3]">SMOKE ORDER</span>
                  <span className="text-[9px] font-mono text-white/40">local machine</span>
                </div>
                <ol className="grid md:grid-cols-4 gap-2 p-3">
                  {[
                    'Install SDK',
                    mode === 'sim' ? 'Start simulator' : 'Start daemon',
                    'Cycle poses',
                    'Run voice loop',
                  ].map((step, index) => (
                    <li key={step} className="border-2 border-white/10 bg-black/25 p-3 min-h-20">
                      <div className="font-display text-xl text-[#F9D616]">{index + 1}</div>
                      <div className="text-[11px] font-mono text-white/75">{step}</div>
                    </li>
                  ))}
                </ol>
              </div>
            </section>

            <aside className="space-y-4">
              <div className="border-2 border-ink bg-[#1a1d27] shadow-[3px_3px_0px_var(--color-ink)]">
                <div className="px-4 py-2 border-b-2 border-ink" style={{ backgroundColor: '#0A0A0A' }}>
                  <span className="font-display text-sm text-[#E41937]">DEVICE TOKEN</span>
                </div>
                <div className="p-3 space-y-3">
                  <p className="text-[11px] font-mono text-white/55">
                    The voice process authenticates with the backend using BUDDIES_REACHY_DEVICE_TOKEN.
                  </p>
                  <div className="border-2 border-white/10 bg-black/25 p-3">
                    <code className="block text-[11px] font-mono text-[#F9D616] break-all">
                      $env:BUDDIES_REACHY_DEVICE_TOKEN="..."
                    </code>
                  </div>
                  <CommandRow
                    label="Speak feed"
                    command={COMMANDS.feed}
                    note="Buddy proactive messages are read from /api/reachy/feed."
                  />
                </div>
              </div>

              <div className="border-2 border-ink bg-[#1a1d27] shadow-[3px_3px_0px_var(--color-ink)]">
                <div className="px-4 py-2 border-b-2 border-ink flex items-center justify-between" style={{ backgroundColor: '#0A0A0A' }}>
                  <span className="font-display text-sm text-[#F9D616]">SIM VIEW</span>
                  <button
                    type="button"
                    disabled={!streamOn || !canEmbed}
                    onClick={() => setSimExpanded(true)}
                    className="px-2 py-1 border-2 border-ink text-[9px] font-display uppercase disabled:opacity-40"
                    style={{ backgroundColor: '#F9D616', color: '#0A0A0A' }}
                    title="Expand the sim view"
                  >
                    Expand
                  </button>
                </div>
                <div className="p-3 space-y-3">
                  <CommandRow
                    label="Start sim view"
                    command={COMMANDS.simview}
                    note="Streams the live simulation as MJPEG on http://localhost:6080. Keep the daemon running."
                  />
                  <input
                    value={simUrl}
                    onChange={(event) => { setSimUrl(event.target.value); setStreamOn(false); }}
                    className="w-full px-3 py-2 bg-black/30 border-2 border-white/15 text-white text-[11px] font-mono focus:outline-none focus:border-[#F9D616]"
                    placeholder="http://localhost:6080"
                  />
                  <div className="aspect-video border-2 border-white/10 bg-black/30 overflow-hidden">
                    {streamOn && canEmbed ? (
                      <iframe
                        title="Reachy Mini simulator stream"
                        src={simUrl}
                        className="w-full h-full bg-black"
                      />
                    ) : (
                      <div className="h-full flex flex-col items-center justify-center gap-2 text-[11px] font-mono text-white/35">
                        <span>{canEmbed ? 'Stream not loaded yet' : 'Enter a stream URL above'}</span>
                        <button
                          type="button"
                          disabled={!canEmbed}
                          onClick={() => setStreamOn(true)}
                          className="px-3 py-1 border-2 border-ink font-display text-[10px] uppercase disabled:opacity-40"
                          style={{ backgroundColor: '#2BB6B3', color: '#0A0A0A' }}
                        >
                          Load stream
                        </button>
                      </div>
                    )}
                  </div>
                  <p className="text-[10px] font-mono text-white/45">
                    Renders the live robot from the running daemon. Start the bridge (command above) and the daemon, then Load stream. Local http only: the hosted demo can't embed a localhost stream.
                  </p>
                </div>
              </div>
            </aside>
          </div>
        </div>
      </div>

      {simExpanded && (
        <div
          className="fixed inset-0 z-50 bg-black/85 flex items-center justify-center p-4 md:p-8"
          onClick={() => setSimExpanded(false)}
        >
          <div
            className="relative w-[94vw] h-[88vh] border-4 border-ink bg-[#0e1118] shadow-[6px_6px_0px_var(--color-ink)] overflow-hidden flex flex-col md:flex-row"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="relative flex-1 min-h-0 bg-black">
              <button
                type="button"
                onClick={() => setSimExpanded(false)}
                className="absolute top-2 right-2 z-10 px-3 py-1 border-2 border-ink font-display text-xs uppercase"
                style={{ backgroundColor: '#E41937', color: '#F2F4F3' }}
              >
                Retract
              </button>
              {streamOn && canEmbed ? (
                <iframe
                  title="Reachy Mini simulator (expanded)"
                  src={simUrl}
                  className="w-full h-full bg-black"
                />
              ) : (
                <div className="h-full flex items-center justify-center text-[12px] font-mono text-white/40">
                  Load the stream first.
                </div>
              )}
            </div>
            <div className="w-full md:w-[360px] shrink-0 p-3 border-t-4 md:border-t-0 md:border-l-4 border-ink bg-[#1a1d27] overflow-y-auto">
              <ReachyControls
                acting={acting}
                voiceText={voiceText}
                actionMsg={actionMsg}
                idle={idle}
                onPose={runPose}
                onAnimate={runAnimate}
                onSay={runSay}
                onVoiceChange={setVoiceText}
                onIdleToggle={toggleIdle}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
