import type { AlertPreview } from '../../api/hooks';

export default function ConsentPreviewPanel({ preview, privateDeps, onPrivateChange, onEnable, onDisable, busy }: {
  preview: AlertPreview;
  privateDeps: Set<string>;
  onPrivateChange: (identity: string, checked: boolean) => void;
  onEnable: () => void;
  onDisable: () => void;
  busy: boolean;
}) {
  const privateQueries = preview.queries.filter((q) => q.likely_private);
  const willSend = preview.queries.filter((q) => !q.likely_private || privateDeps.has(q.identity));
  return (
    <section className="border-2 border-[--color-ink] bg-[--color-paper] shadow-[3px_3px_0px_var(--color-ink)]">
      <div className="px-3 py-2 bg-[--color-ink] text-[--color-paper] font-display text-sm">OSV WATCH CONSENT</div>
      <div className="p-3 space-y-3 font-mono text-[11px]">
        <p>
          OSV receives the package ecosystem, name, and exact version for rows marked WILL SEND.
          Repo names stay inside Buddies. This preview is bound to the next consent or scan request.
        </p>
        <div className="border-2 border-[--color-ink] max-h-48 overflow-y-auto">
          <div className="px-2 py-1 bg-[--color-ink] text-[--color-paper] font-bold">
            OUTBOUND PREVIEW: {willSend.length} OF {preview.queries.length}
          </div>
          {preview.queries.map((query) => {
            const sends = !query.likely_private || privateDeps.has(query.identity);
            return (
              <div key={`${query.identity}:${query.version}`} className="flex items-center gap-2 px-2 py-1 border-t border-[--color-ink]/20">
                <span className="font-bold" style={{ color: sends ? 'var(--color-teal)' : 'var(--color-red)' }}>
                  {sends ? 'WILL SEND' : 'WITHHELD'}
                </span>
                <span>{query.identity} @{query.version}</span>
              </div>
            );
          })}
          {preview.queries.length === 0 && <div className="px-2 py-2">No versioned dependencies observed.</div>}
        </div>
        {privateQueries.length > 0 && (
          <div className="border-2 border-[--color-red] p-2 space-y-1">
            <strong className="text-[--color-red]">Likely-private package scopes require separate opt-in:</strong>
            {privateQueries.map((query) => (
              <label key={`${query.identity}:${query.version}`} className="flex items-center gap-2">
                <input type="checkbox" checked={privateDeps.has(query.identity)}
                  onChange={(event) => onPrivateChange(query.identity, event.target.checked)} />
                <span>{query.identity} @{query.version}</span>
              </label>
            ))}
          </div>
        )}
        <div className="flex gap-2">
          <button disabled={busy || preview.queries.length === 0 || willSend.length === 0} onClick={onEnable} className="px-3 py-1.5 border-2 border-[--color-ink] bg-[--color-yellow] font-bold disabled:opacity-50">
            {preview.opted_in ? 'RECONFIRM WATCH' : 'ENABLE WATCH'}
          </button>
          {preview.opted_in && (
            <button disabled={busy} onClick={onDisable} className="px-3 py-1.5 border-2 border-[--color-ink] bg-[--color-red] text-[--color-paper] font-bold disabled:opacity-50">
              OPT OUT
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
