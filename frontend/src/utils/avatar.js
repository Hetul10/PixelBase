export function initials(username) {
  return (username || 'PB').slice(0, 2).toUpperCase();
}

export function createInitialsAvatar(username) {
  const label = initials(username);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#d97706"/><stop offset="1" stop-color="#c2410c"/></linearGradient></defs><rect width="512" height="512" rx="256" fill="url(#a)"/><text x="256" y="292" fill="white" font-family="Arial,sans-serif" font-size="170" font-weight="700" text-anchor="middle">${label}</text></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

export function getCropSourceRect(image, zoom, offset) {
  const side = Math.min(image.naturalWidth, image.naturalHeight) / zoom;
  const baseSide = Math.min(image.naturalWidth, image.naturalHeight);
  const scale = baseSide / (288 * zoom);

  return {
    x: (image.naturalWidth - side) / 2 - offset.x * scale,
    y: (image.naturalHeight - side) / 2 - offset.y * scale,
    side,
  };
}
