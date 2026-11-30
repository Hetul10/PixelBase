import { logger } from './logger';

const API_PREFIX = import.meta.env.VITE_API_URL || '/api/v1';

async function getErrorMessage(response, fallback) {
  const contentType = response.headers.get('content-type') || '';
  if (!contentType.includes('application/json')) return fallback;
  const body = await response.json().catch(() => ({}));
  return body.detail || fallback;
}

export async function apiRequest(path, options = {}) {
  const response = await fetch(`${API_PREFIX}${path}`, options);
  if (!response.ok) {
    const message = await getErrorMessage(response, 'Something went wrong. Please try again.');
    logger.error('API request failed', { path, status: response.status, message });
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

export function formHeaders() { return { 'Content-Type': 'application/x-www-form-urlencoded' }; }
export function jsonHeaders() { return { 'Content-Type': 'application/json' }; }
