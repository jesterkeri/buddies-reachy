import { useReceipts, type Receipt } from '../../api/hooks';
import { getAgentColor } from '../../types';
import AgentAvatar from '../shared/AgentAvatar';

const KIND_LABELS: Record<string, { label: string; color: string }> = {
  chat: { label: 'CHAT', color: '#2BB6B3' },
  relay: { label: 'RELAY', color: '#a855f7' },
  triage: { label: 'TRIAGE', color: '#F9D616' },
  stt: { label: 'STT', color: '#3b82f6' },
};

function formatTime(ts: number): string {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function latencyColor(ms: number): string {
  if (ms === 0) return '#E41937';      // error / no latency
  if (ms < 1500) return '#22C55E';
  if (ms < 4000) return '#F9D616';
  return '#E41937';
}

export default function ReceiptTrail() {
  const { data: receipts = [] } = useReceipts();
  const ordered: Receipt[] = [...receipts].reverse(); // newest first

  const totalCalls = receipts.length;
  const okCalls = receipts.filter((r) => r.status === 'ok').length;
  const avgLatency = okCalls
    ? Math.round(receipts.filter((r) => r.status === 'ok').reduce((s, r) => s + r.latencyMs, 0) / okCalls)
    : 0;

  return (
    <div className="h-full panel flex flex-col" style={{ backgroundColor: '#232A38' }}>
      <div className="tape tape-tr" />
      <div className="panel-header">
        <span>0G_LEDGER</span>
        <span className="badge badge-live">● 0G COMPUTE</span>
      </div>

      <div className="px-4 py-2 border-b-2 border-[--color-paper]/10 text-[11px] font-mono text-[--color-paper]/50">
        Every agent reply is a live inference call on the 0G Compute Network (Direct/Advanced).
      </div>

      <div className="flex-1 overflow-y-auto">
        {ordered.map((r, i) => {
          const kind = KIND_LABELS[r.kind] || { label: r.kind.toUpperCase(), color: '#94a3b8' };
          const agentColor = getAgentColor(r.agent);
          return (
            <div
              key={`${r.timestamp}-${i}`}
              className="flex items-center gap-3 px-4 py-3 border-b border-[--color-paper]/5"
              style={{ backgroundColor: i % 2 === 0 ? 'transparent' : 'rgba(242,244,243,0.04)' }}
            >
              <div className="text-[11px] font-mono text-white w-20 shrink-0">
                [{formatTime(r.timestamp)}]
              </div>

              <span
                className="text-[10px] font-mono font-bold px-2 py-0.5 border shrink-0"
                style={{ borderColor: kind.color, color: kind.color }}
              >
                {kind.label}
              </span>

              <AgentAvatar name={r.agent} size="sm" />

              <div className="flex-1 min-w-0">
                <div className="flex items-baseline gap-2">
                  <span className="text-sm font-display uppercase tracking-wider" style={{ color: agentColor }}>
                    {r.agent}
                  </span>
                  <span className="text-[11px] font-mono text-white/60 truncate">{r.model}</span>
                </div>
                <div className="text-[11px] font-mono text-[--color-paper]/40">
                  provider: 0G · {r.status === 'ok' ? 'settled' : r.status}
                </div>
              </div>

              <div
                className="text-[12px] font-mono font-bold shrink-0"
                style={{ color: latencyColor(r.status === 'ok' ? r.latencyMs : 0) }}
              >
                {r.status === 'ok' ? `${r.latencyMs}ms` : 'ERR'}
              </div>
            </div>
          );
        })}

        {ordered.length === 0 && (
          <div className="flex items-center justify-center h-full">
            <p className="text-sm font-mono text-[--color-paper]/20">// NO 0G CALLS YET — TALK TO BUDDY</p>
          </div>
        )}
      </div>

      <div className="flex items-center gap-4 px-4 py-1.5 border-t-2 border-[--color-paper]/10 text-[10px] font-mono font-bold">
        <span style={{ color: '#F9D616' }}>CALLS: {totalCalls}</span>
        <span style={{ color: '#22C55E' }}>OK: {okCalls}</span>
        <span style={{ color: '#2BB6B3' }}>AVG: {avgLatency}ms</span>
        <span className="ml-auto" style={{ color: '#a855f7' }}>0G DIRECT/ADVANCED</span>
      </div>
    </div>
  );
}
