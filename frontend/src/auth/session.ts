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

/**
 * Full user-driven sign-out. Calls the backend logout (revokes the device
 * token, evicts the wallet-key cache, deletes the cookie), then resets
 * frontend state (TanStack cache, world-created flag, chat + session state),
 * and finally dispatches `buddies-auth-required` so AuthGuard re-renders
 * LoginScreen. Errors are swallowed: even if the network call fails the
 * client side still tears down so the UI returns to a signed-out state.
 */
export async function signOut(queryClient: QueryClient): Promise<void> {
  try {
    await logout();
  } catch {
    // Best effort; backend may be unreachable but we still want to
    // unwind the client. The cookie may persist server-side until expiry.
  }
  await queryClient.cancelQueries();
  queryClient.clear();
  resetWorldCreated();
  resetIdentityChatState();
  resetIdentitySessionState();
  localStorage.removeItem('buddies-entity-id');
  window.dispatchEvent(new CustomEvent('buddies-auth-required'));
}

export async function resetForCanonicalIdentity(entityId: string, queryClient: QueryClient): Promise<void> {
  await queryClient.cancelQueries();
  queryClient.clear();
  resetWorldCreated();
  resetIdentityChatState();
  resetIdentitySessionState();
  localStorage.setItem('buddies-entity-id', entityId);
}
