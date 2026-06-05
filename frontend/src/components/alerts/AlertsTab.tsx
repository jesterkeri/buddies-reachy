import { useCallback, useEffect, useState } from 'react';
import {
  acknowledgeAlert,
  dismissAlert,
  getAlertPreview,
  getAlerts,
  getAlertScanStatus,
  getAlertSources,
  setAlertConsent,
  startAlertScan,
  type AlertPreview,
  type AlertScanStatus,
} from '../../api/hooks';
import type { SecurityAlert } from '../../types';
import AlertCard from './AlertCard';
import ConsentPreviewPanel from './ConsentPreviewPanel';

export default function AlertsTab() {
  const [preview, setPreview] = useState<AlertPreview | null>(null);
  const [alerts, setAlerts] = useState<SecurityAlert[]>([]);
  const [filter, setFilter] = useState<'active' | 'history'>('active');
  const [privateDeps, setPrivateDeps] = useState<Set<string>>(new Set());
  const [status, setStatus] = useState<AlertScanStatus | null>(null);
  const [source, setSource] = useState('not checked yet');
  const [capacityDropped, setCapacityDropped] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    const [nextPreview, rows, sources] = await Promise.all([
      getAlertPreview(), getAlerts(filter), getAlertSources(),
    ]);
    setPreview(nextPreview);
    setPrivateDeps(new Set(nextPreview.consented_private_deps));
    if (rows.storage_error) throw new Error(`Alert storage unavailable: ${rows.storage_error}`);
    setAlerts(rows.alerts);
    setCapacityDropped(rows.incomplete_capacity_dropped_recent);
    if (rows.scan) setStatus(rows.scan);
    const osv = sources.sources.osv;
    setSource(osv ? (osv.available ? 'OSV available' : `OSV unavailable: ${osv.last_error || 'unknown error'}`) : 'OSV not checked yet');
  }, [filter]);

  useEffect(() => { load().catch((err) => setError(String(err.message || err))); }, [load]);

  useEffect(() => {
    if (!status?.scan_id || ['completed', 'failed', 'opted_out', 'consent_drift'].includes(status.status)) return;
    const timer = setInterval(async () => {
      const next = await getAlertScanStatus(status.scan_id);
      setStatus(next);
      if (['completed', 'failed', 'opted_out', 'consent_drift'].includes(next.status)) {
        await load();
      }
    }, 1200);
    return () => clearInterval(timer);
  }, [status, load]);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError('');
    try { await fn(); } catch (err: any) { setError(err.message || String(err)); }
    finally { setBusy(false); }
  };
  const queryCounts = (status?.summary?.query_status_counts || {}) as Record<string, number>;
  const incompleteQueries = Object.entries(queryCounts)
    .filter(([name]) => name !== 'SUCCESS')
    .reduce((total, [, count]) => total + count, 0);
  const consentDirty = preview ? (
    [...privateDeps].sort().join('|') !== [...preview.consented_private_deps].sort().join('|')
  ) : false;

  return (
    <div className="h-full overflow-y-auto p-4 space-y-4 bg-[--color-slate]">
      <div className="flex items-end justify-between border-b-4 border-[--color-ink] pb-3">
        <div>
          <h2 className="font-display text-2xl text-[--color-paper]">DEPENDENCY ALERTS</h2>
          <p className="font-mono text-[11px] text-[--color-paper]/50">Real OSV scans against versions observed in connected repos.</p>
        </div>
        <div className="font-mono text-[10px] text-[--color-paper]/60">{source}</div>
      </div>

      {error && <div className="border-2 border-[--color-red] bg-[--color-ink] p-3 font-mono text-xs text-[--color-red]">{error}</div>}
      {capacityDropped > 0 && <div className="border-2 border-[--color-yellow] p-3 font-mono text-xs text-[--color-yellow]">{capacityDropped} new alerts could not be stored because the alert envelope reached its byte cap.</div>}
      {incompleteQueries > 0 && <div className="border-2 border-[--color-yellow] p-3 font-mono text-xs text-[--color-yellow]">{incompleteQueries} dependency queries were incomplete in the latest scan. Existing alerts were not resolved from those results.</div>}

      {preview && <ConsentPreviewPanel preview={preview} privateDeps={privateDeps} busy={busy}
        onPrivateChange={(identity, checked) => setPrivateDeps((old) => {
          const next = new Set(old); checked ? next.add(identity) : next.delete(identity); return next;
        })}
        onEnable={() => run(async () => {
          await setAlertConsent({ optedIn: true, previewToken: preview.preview_token, privateDeps: [...privateDeps] });
          await load();
        })}
        onDisable={() => run(async () => { await setAlertConsent({ optedIn: false }); await load(); })}
      />}

      <div className="flex items-center gap-2">
        <button disabled={busy || !preview?.opted_in || preview.queries.length === 0 || consentDirty}
          onClick={() => run(async () => {
            const result = await startAlertScan(preview!.preview_token);
            setStatus({ scan_id: result.scan_id, status: 'queued' });
          })}
          className="px-3 py-2 border-2 border-[--color-ink] bg-[--color-teal] font-display text-xs disabled:opacity-40">
          SCAN NOW
        </button>
        <button onClick={() => setFilter('active')} className={`px-3 py-2 border-2 border-[--color-ink] font-mono text-xs ${filter === 'active' ? 'bg-[--color-yellow]' : 'bg-[--color-paper]'}`}>ACTIVE</button>
        <button onClick={() => setFilter('history')} className={`px-3 py-2 border-2 border-[--color-ink] font-mono text-xs ${filter === 'history' ? 'bg-[--color-yellow]' : 'bg-[--color-paper]'}`}>HISTORY</button>
        {status && <span className="font-mono text-[10px] text-[--color-paper]/60">scan: {status.status}</span>}
        {consentDirty && <span className="font-mono text-[10px] text-[--color-yellow]">reconfirm changed private-package choices before scanning</span>}
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        {alerts.map((alert) => <AlertCard key={alert.id} alert={alert}
          onAck={() => run(async () => { await acknowledgeAlert(alert.id); await load(); })}
          onDismiss={() => run(async () => { await dismissAlert(alert.id); await load(); })}
        />)}
      </div>
      {alerts.length === 0 && <div className="border-2 border-[--color-paper]/20 p-6 text-center font-mono text-xs text-[--color-paper]/40">No {filter} alerts. Buddies never fabricates a clean scan.</div>}
    </div>
  );
}
