import type { QueryClient } from '@tanstack/react-query';
import { apiJson } from '../api/apiFetch';
import { resetWorldCreated } from '../api/client';
import { resetIdentityChatState } from '../api/hooks';
import { resetIdentitySessionState } from '../components/session/sessionStore';

export interface Bootstrap {
  origin: string;
  chain_allowlist: string[];
  domain: string;
  uri: string;
  feed_epoch: string;
}

export interface AuthIdentity {
  wallet: string;
  entity_id: string;
  is_owner: boolean;
}

export async function getBootstrap(): Promise<Bootstrap> {
  return apiJson('/api/auth/bootstrap');
}

export async function getMe(): Promise<AuthIdentity> {
  return apiJson('/api/auth/me');
}

export async function logout(): Promise<void> {
  await apiJson('/api/auth/logout', { method: 'POST', body: '{}' });
}

export async function resetForCanonicalIdentity(entityId: string, queryClient: QueryClient): Promise<void> {
  await queryClient.cancelQueries();
  queryClient.clear();
  resetWorldCreated();
  resetIdentityChatState();
  resetIdentitySessionState();
  localStorage.setItem('buddies-entity-id', entityId);
}
