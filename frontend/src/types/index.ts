export const AGENT_COLORS: Record<string, string> = {
  Chief: '#3b82f6',
  Hawk: '#E41937',
  Radar: '#2BB6B3',
  'Bounty Hunter': '#F9D616',
  Buddy: '#a855f7',
};

export const AGENT_NAMES = ['Chief', 'Hawk', 'Radar', 'Bounty Hunter', 'Buddy'] as const;

export type AgentName = (typeof AGENT_NAMES)[number];

export interface AgentInfo {
  id: string;
  name: string;
  color: string;
}

export interface ChatMessage {
  id: string;
  authorId: string;
  authorName: string;
  isAgent: boolean;
  content: string;
  timestamp: number;
  agentColor?: string;
}

export interface AgentHealth {
  status: string; // "ok" | "error" — outcome of the agent's last 0G call OR background activity
  model?: string; // present for a real 0G inference; absent for a #109 background activity ping
  kind: string;
  at: number;
  reason?: string;
  activity?: string; // #109 — background work label ("devpost", "osv") when there's no model
}

export interface AgentState {
  agentName: string;
  status: string;
  currentTask?: string;
  lastUpdated: number;
  // #106 — last-call health from the backend receipts ledger; null until
  // the agent's first call this session.
  health?: AgentHealth | null;
}

export interface AlertAffectedInstance {
  version: string;
  repo_full_names: string[];
  stale: boolean;
  severity_per_instance: string;
}

export interface AlertEvidenceRevision {
  fetched_at_ms: number;
  raw_evidence: Record<string, unknown>;
}

export interface SecurityAlert {
  id: string;
  fingerprint: string;
  osv_primary_id: string;
  aliases: string[];
  ecosystem: string;
  dep_name: string;
  status: 'active' | 'resolved' | 'withdrawn';
  source_status: 'available' | 'missing' | 'check_incomplete';
  severity: 'critical' | 'high' | 'medium' | 'low' | 'unknown';
  source_url: string;
  acked: boolean;
  dismissed: boolean;
  affected_instances: AlertAffectedInstance[];
  evidence_revisions: AlertEvidenceRevision[];
  raw_evidence: {
    advisory_summary?: string;
    range_count?: number;
    severity_vector?: string;
  };
}

export type TabId = 'chat' | 'office' | 'tasks' | 'activity' | 'session' | 'connect' | 'receipts' | 'settings' | 'devinfo' | 'alerts' | 'reachy';

export function getAgentColor(name: string): string {
  return AGENT_COLORS[name] || '#64748b';
}

export function getUserEntityId(): string {
  const KEY = 'buddies-entity-id';
  let id = localStorage.getItem(KEY);
  if (!id) {
    id = crypto.randomUUID();
    localStorage.setItem(KEY, id);
  }
  return id;
}
