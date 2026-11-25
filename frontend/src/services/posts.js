import { apiRequest } from './api';

const apiBase = (import.meta.env.VITE_API_URL || '/api/v1').replace(/\/$/, '');

export function postImageUrl(path) {
  return `${apiBase}${path.slice('/api/v1'.length)}`;
}

export function createPhotoPost(auth, { photo, caption, location, key }, signal) {
  const body = new FormData();
  body.append('file', photo);
  if (caption) body.append('caption', caption);
  if (location) body.append('location_name', location);

  return apiRequest('/posts', {
    method: 'POST',
    headers: { Authorization: `Bearer ${auth.access_token}`, 'Idempotency-Key': key },
    body,
    signal,
  });
}

export function getPost(auth, postId, signal) {
  return apiRequest(`/posts/${postId}`, {
    headers: { Authorization: `Bearer ${auth.access_token}` },
    signal,
  });
}
