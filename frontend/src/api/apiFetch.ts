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
