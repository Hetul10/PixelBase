import { apiRequest, jsonHeaders } from './api';

function authHeaders(auth) {
  return { Authorization: `Bearer ${auth.access_token}`, ...jsonHeaders() };
}

export function getProfile(auth) {
  return apiRequest('/profile', { headers: authHeaders(auth) });
}

export function updateProfile(auth, profile) {
  return apiRequest('/profile', {
    method: 'PATCH',
    headers: authHeaders(auth),
    body: JSON.stringify(profile),
  });
}
