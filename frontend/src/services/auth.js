import { apiRequest, formHeaders, jsonHeaders } from './api';

const TOKEN_KEY = 'pixelbase.auth';
const pendingRestores = new Map();

export function readAuth() { try { return JSON.parse(sessionStorage.getItem(TOKEN_KEY)) || null; } catch { return null; } }
export function saveAuth(auth) { sessionStorage.setItem(TOKEN_KEY, JSON.stringify(auth)); }
export function clearAuth() { sessionStorage.removeItem(TOKEN_KEY); }
export function refreshAccessToken(refreshToken) { return apiRequest('/auth/refresh', { method: 'POST', headers: jsonHeaders(), body: JSON.stringify({ refresh_token: refreshToken }) }); }

export function restoreAuth(auth) {
  const refreshToken = auth.refresh_token;
  const pending = pendingRestores.get(refreshToken);
  if (pending) return pending;

  const restore = apiRequest('/auth/me', {
    headers: { Authorization: `Bearer ${auth.access_token}` },
  })
    .then(() => auth)
    .catch((error) => {
      if (error.status !== 401) throw error;
      return refreshAccessToken(refreshToken);
    })
    .finally(() => pendingRestores.delete(refreshToken));

  pendingRestores.set(refreshToken, restore);
  return restore;
}

export function login(identifier, password) { return apiRequest('/auth/login', { method: 'POST', headers: formHeaders(), body: new URLSearchParams({ username: identifier, password }) }); }
export async function register(form) { await apiRequest('/auth/register', { method: 'POST', headers: jsonHeaders(), body: JSON.stringify(form) }); return login(form.email, form.password); }
export function logout(auth) { return apiRequest('/auth/logout', { method: 'POST', headers: { Authorization: `Bearer ${auth.access_token}`, ...jsonHeaders() }, body: JSON.stringify({ refresh_token: auth.refresh_token }) }).catch(() => undefined); }
