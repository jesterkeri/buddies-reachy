export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, message: string, code = '') {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

function isBuddiesUrl(input: RequestInfo | URL): boolean {
  const url = requestUrl(input);
  if (url.startsWith('/')) return true;
  try {
    return new URL(url, window.location.origin).origin === window.location.origin;
  } catch {
    return false;
  }
}

export interface MemoryLockedDetail {
  wallet: string;
  unlockMessage: string;
}

export interface WrongKeyDetail {
  error: string;
}

export async function apiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const buddies = isBuddiesUrl(input);
  const headers = new Headers(init.headers || {});
  const method = (init.method || 'GET').toUpperCase();
  if (buddies && !['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    headers.set('X-Buddies-CSRF', '1');
  }
  const response = await fetch(input, {
    ...init,
    headers,
    credentials: buddies ? 'include' : 'omit',
  });
  if (response.status === 401 && !requestUrl(input).includes('/api/auth/')) {
    window.dispatchEvent(new CustomEvent('buddies-auth-required'));
  }
  // #58 unlock UI — encrypted storage modules return 412 MEMORY_LOCKED
  // with the exact unlock_message the wallet must sign, and 409
  // WRONG_KEY when the cached key doesn't decrypt (user connected the
  // wrong wallet, or signature drifted). Peek the JSON to surface both
  // to the global modal without forcing every caller to handle them.
  // Avoid consuming bodies for /api/auth/* and /api/encryption/derive
  // itself so their callers can read the body normally.
  if (
    buddies
    && (response.status === 412 || response.status === 409)
    && !requestUrl(input).includes('/api/auth/')
    && !requestUrl(input).includes('/api/encryption/derive')
  ) {
    const cloned = response.clone();
    cloned
      .json()
      .then((body: any) => {
        if (response.status === 412 && body?.code === 'MEMORY_LOCKED') {
          window.dispatchEvent(
            new CustomEvent<MemoryLockedDetail>('buddies-memory-locked', {
              detail: {
                wallet: String(body.wallet || ''),
                unlockMessage: String(body.unlock_message || ''),
              },
            }),
          );
        } else if (response.status === 409 && body?.code === 'WRONG_KEY') {
          window.dispatchEvent(
            new CustomEvent<WrongKeyDetail>('buddies-wrong-key', {
              detail: { error: String(body.error || 'wrong wallet for this data') },
            }),
          );
        }
      })
      .catch(() => {
        /* body not JSON or already consumed — let the caller handle */
      });
  }
  return response;
}

export async function apiJson<T>(input: RequestInfo | URL, init: RequestInit = {}): Promise<T> {
  const response = await apiFetch(input, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(response.status, body?.error || body?.detail || `Request failed (${response.status})`, body?.code || '');
  }
  return response.json();
}
