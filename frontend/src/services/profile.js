import { apiRequest, jsonHeaders } from './api';

function authHeaders(auth) {
  return { Authorization: `Bearer ${auth.access_token}`, ...jsonHeaders() };
}

export function getProfile(auth, signal) {
  return apiRequest('/profile', { headers: authHeaders(auth), signal });
}

export function getProfileStats(auth, signal) {
  return apiRequest('/profile/stats', { headers: authHeaders(auth), signal });
}

export function updateProfile(auth, profile) {
  return apiRequest('/profile', {
    method: 'PATCH',
    headers: authHeaders(auth),
    body: JSON.stringify(profile),
  });
}

export function uploadAvatar(auth, file) {
  const body = new FormData();
  body.append('file', file);
  return apiRequest('/profile/avatar', {
    method: 'POST',
    headers: { Authorization: `Bearer ${auth.access_token}` },
    body,
  });
}

export function chooseDefaultAvatar(auth, name) {
  return apiRequest(`/profile/avatar/default/${name}`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${auth.access_token}` },
  });
}

export function getDefaultAvatar(name) {
  return fetch(`/api/v1/profile/avatar/defaults/${name}.svg`);
}
