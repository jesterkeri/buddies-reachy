import type { AiConfig } from '../components/settings/settingsStore';
import type { AgentHealth, AgentInfo } from '../types';

// [buddies-reachy demo patch 2a] '0g' added so all-0G agents count as online
// without a user-supplied key (the product runs on bundled 0G inference).
const FREE_PROVIDERS = ['ollama', 'nosana', '0g'];

export type AgentConnectionState = 'disconnected' | 'default' | 'configured';

export interface AgentConnectionInfo {
  state: AgentConnectionState;
  label: string;
  color: string;
  detail: string;
}

/**
 * UI-level connectivity heuristic: is an agent configured and allowed to count as online?
 * Checks per-agent config + default provider/key fallback + free-provider handling.
 * Also checks `hasApiKey` boolean from backend (survives localStorage clears).
 * Shared between Sidebar and PixelOffice for consistent behavior.
 */
export function getAgentConnectionState(agentName: string, aiConfig: AiConfig, registeredAgents: AgentInfo[]): AgentConnectionState {
  // Must be registered in ElizaOS
  if (!registeredAgents.some((a) => a.name === agentName)) return 'disconnected';

  const agentConfig = aiConfig.perAgent[agentName] as any;

  // Explicitly disconnected
  if (agentConfig?.provider === 'none') return 'disconnected';

  const hasPerAgentProvider = agentConfig?.provider && agentConfig.provider !== '';

  if (hasPerAgentProvider) {
    const isFree = FREE_PROVIDERS.includes(agentConfig.provider);
    if (isFree) return 'default';

    const hasPerAgentKey = !!(agentConfig?.apiKey && agentConfig.apiKey.length > 5) || !!(agentConfig?.hasApiKey);
    return hasPerAgentKey ? 'configured' : 'disconnected';
  }

  // No per-agent config: fall back to the default provider/runtime
  const provider = aiConfig.defaultProvider;
  if (!provider || provider === 'none') return 'disconnected';

  const isFree = FREE_PROVIDERS.includes(provider);
  if (isFree) return 'default';

  const hasDefaultKey = !!(aiConfig.defaultApiKey && aiConfig.defaultApiKey.length > 5) || !!((aiConfig as any).hasDefaultApiKey);
  return hasDefaultKey ? 'configured' : 'disconnected';
}

export function isAgentConnected(agentName: string, aiConfig: AiConfig, registeredAgents: AgentInfo[]): boolean {
  return getAgentConnectionState(agentName, aiConfig, registeredAgents) !== 'disconnected';
}

export function getAgentConnectionInfo(agentName: string, aiConfig: AiConfig, registeredAgents: AgentInfo[]): AgentConnectionInfo {
  const state = getAgentConnectionState(agentName, aiConfig, registeredAgents);

  if (state === 'configured') {
    return {
      state,
      label: 'CONFIGURED',
      color: '#2BB6B3',
      detail: 'Using user-provided provider settings',
    };
  }

  if (state === 'default') {
    return {
      state,
      label: 'DEFAULT',
      color: '#22C55E',
      detail: 'Using the default runtime/provider',
    };
  }

  return {
    state,
    label: 'DISCONNECTED',
    color: '#E41937',
    detail: 'No usable provider is configured',
  };
}

/**
 * #106 — overlay LIVE health (the agent's last real 0G call, from the
 * backend receipts ledger) on top of the config-derived state. The config
 * answer is "could this agent work?"; the health answer is "did it,
 * last time we tried?". The badge shows the stronger signal:
 *  - last call errored  -> ERROR (red) with the failure reason
 *  - last call ok       -> LIVE (green) with the model that answered
 *  - no call yet        -> config label in neutral grey ("unproven") —
 *    never a green badge for an agent that hasn't proven itself this
 *    session. DISCONNECTED config always wins (no provider = no calls).
 */
export function getAgentLiveInfo(
  base: AgentConnectionInfo,
  health: AgentHealth | null | undefined,
): AgentConnectionInfo {
  if (base.state === 'disconnected') return base;

  if (health?.status === 'error') {
    return {
      state: base.state,
      label: 'ERROR',
      color: '#E41937',
      detail: `Last 0G call failed${health.reason ? `: ${health.reason}` : ''}`,
    };
  }

  if (health?.status === 'ok') {
    return {
      state: base.state,
      label: 'LIVE',
      color: '#22C55E',
      // kind included (Codex #106 NIT) so a triage receipt on Chief reads
      // "ok • triage • qwen..." instead of looking like a wrong-model bug
      // (the classifier deliberately runs on Buddy's engine, #105).
      detail: `Last call ok • ${health.kind} • ${health.model}`,
    };
  }

  return {
    ...base,
    color: '#9CA3AF',
    detail: `${base.detail} — not yet called this session`,
  };
}
