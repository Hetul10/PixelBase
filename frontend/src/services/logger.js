const LOG_ENDPOINT = `${import.meta.env.VITE_API_URL || '/api/v1'}/logs/frontend`;

const LEVELS = {
  debug: { method: 'debug', color: '#22d3ee' },
  info: { method: 'info', color: '#22c55e' },
  warning: { method: 'warn', color: '#f59e0b' },
  error: { method: 'error', color: '#ef4444' },
};

function sendToBackend(entry) {
  if (!navigator.onLine) return;
  fetch(LOG_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(entry),
    keepalive: true,
  }).catch(() => undefined);
}

export function log(level, message, context = {}) {
  const config = LEVELS[level] || LEVELS.info;
  const entry = { level, message, context: Object.fromEntries(Object.entries(context).map(([key, value]) => [key, String(value)])) };
  console[config.method](`%c[${level.toUpperCase()}] ${message}`, `color: ${config.color}; font-weight: 700`, context);
  sendToBackend(entry);
}

export const logger = {
  debug: (message, context) => log('debug', message, context),
  info: (message, context) => log('info', message, context),
  warning: (message, context) => log('warning', message, context),
  error: (message, context) => log('error', message, context),
};
