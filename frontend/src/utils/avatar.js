export function initials(username) {
  return (username || 'PB').slice(0, 2).toUpperCase();
}

export function createInitialsAvatar(username) {
  const label = initials(username);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#d97706"/><stop offset="1" stop-color="#c2410c"/></linearGradient></defs><rect width="512" height="512" rx="256" fill="url(#a)"/><text x="256" y="292" fill="white" font-family="Arial,sans-serif" font-size="170" font-weight="700" text-anchor="middle">${label}</text></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

export const CROP_VIEWPORT_SIZE = 288;

function getCoverScale(image, zoom, viewportSize) {
  return Math.max(viewportSize / image.naturalWidth, viewportSize / image.naturalHeight) * zoom;
}

export function getCropBounds(image, zoom, viewportSize = CROP_VIEWPORT_SIZE) {
  const scale = getCoverScale(image, zoom, viewportSize);
  return {
    x: Math.max(0, (image.naturalWidth * scale - viewportSize) / 2),
    y: Math.max(0, (image.naturalHeight * scale - viewportSize) / 2),
  };
}

export function clampCropOffset(image, zoom, offset, viewportSize = CROP_VIEWPORT_SIZE) {
  const bounds = getCropBounds(image, zoom, viewportSize);
  return {
    x: Math.max(-bounds.x, Math.min(bounds.x, offset.x)),
    y: Math.max(-bounds.y, Math.min(bounds.y, offset.y)),
  };
}

export function getCropSourceRect(image, zoom, offset, viewportSize = CROP_VIEWPORT_SIZE) {
  const scale = getCoverScale(image, zoom, viewportSize);
  const safeOffset = clampCropOffset(image, zoom, offset, viewportSize);
  const side = viewportSize / scale;

  return {
    x: (image.naturalWidth - side) / 2 - safeOffset.x / scale,
    y: (image.naturalHeight - side) / 2 - safeOffset.y / scale,
    side,
  };
}
