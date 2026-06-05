import type { SecurityAlert } from '../../types';

const colors: Record<string, string> = {
  critical: 'var(--color-red)',
  high: 'var(--color-red)',
  medium: 'var(--color-yellow)',
  low: 'var(--color-teal)',
  unknown: 'var(--color-slate)',
};

export default function AlertCard({ alert, onAck, onDismiss }: {
  alert: SecurityAlert;
  onAck: () => void;
  onDismiss: () => void;
}) {
  const color = colors[alert.severity] || colors.unknown;
  const repos = [...new Set(alert.affected_instances.flatMap((row) => row.repo_full_names))];
  const versions = [...new Set(alert.affected_instances.map((row) => row.version))];
  return (
    <article className="border-2 border-[--color-ink] bg-[--color-paper] text-[--color-ink] shadow-[3px_3px_0px_var(--color-ink)]">
      <div className="flex items-center gap-2 px-3 py-2 border-b-2 border-[--color-ink]" style={{ backgroundColor: color }}>
        <strong className="font-display text-sm uppercase">{alert.severity}</strong>
        <span className="font-mono text-xs font-bold">{alert.osv_primary_id}</span>
        <span className="ml-auto text-[9px] font-mono uppercase">{alert.status}</span>
      </div>
      <div className="p-3 space-y-2">
        <div className="font-mono text-sm font-bold">{alert.ecosystem}:{alert.dep_name}</div>
        <p className="font-mono text-[11px] leading-relaxed">{alert.raw_evidence?.advisory_summary || 'OSV did not provide a summary.'}</p>
        <div className="text-[10px] font-mono text-[--color-ink]/60">
          versions: {versions.join(', ') || '?'} | repos: {repos.join(', ') || 'unknown'}
        </div>
        {alert.source_status !== 'available' && (
          <div className="text-[10px] font-mono font-bold text-[--color-red]">
            source status: {alert.source_status}
          </div>
        )}
        <div className="flex gap-2 pt-1">
          <a href={alert.source_url} target="_blank" rel="noreferrer" className="px-2 py-1 border-2 border-[--color-ink] bg-[--color-paper] font-mono text-[10px] font-bold">OPEN OSV</a>
          {!alert.acked && alert.status === 'active' && (
            <button onClick={onAck} className="px-2 py-1 border-2 border-[--color-ink] bg-[--color-teal] font-mono text-[10px] font-bold">ACK</button>
          )}
          {alert.status === 'active' && (
            <button onClick={onDismiss} className="px-2 py-1 border-2 border-[--color-ink] bg-[--color-ink] text-[--color-paper] font-mono text-[10px] font-bold">DISMISS</button>
          )}
        </div>
      </div>
    </article>
  );
}
