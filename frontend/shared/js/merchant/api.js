// Same-origin API access for the merchant portal's shared Core API session.

export async function merchantRequest(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set('Accept', 'application/json');
  if (options.body !== undefined) headers.set('Content-Type', 'application/json');
  const requestOptions = { ...options, headers, credentials: 'same-origin' };
  let response;
  try {
    response = await fetch(path, requestOptions);
  } catch {
    throw new Error('Unable to reach the service. Check your connection and retry.');
  }
  if (response.status === 401 && path !== '/auth/refresh') {
    const refreshed = await fetch('/auth/refresh', { method: 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' } }).then((r) => r.ok).catch(() => false);
    if (refreshed) response = await fetch(path, requestOptions);
  }
  if (response.status === 401) {
    window.location.assign(`/login?next=${encodeURIComponent(`${window.location.pathname}${window.location.search}`)}`);
    throw new Error('Your session has expired. Sign in again.');
  }
  if (response.status === 204) return null;
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = payload?.detail;
    const error = new Error(typeof detail === 'object' ? detail.detail || 'The request could not be completed.' : detail || 'The request could not be completed.');
    error.status = response.status;
    error.code = typeof detail === 'object' ? detail.code : payload?.code;
    error.currentStatus = typeof detail === 'object' ? detail.current_status : null;
    throw error;
  }
  if (payload === null) throw new Error('The service returned an unreadable response.');
  return payload;
}
