# PixelBase frontend

This directory is self-contained. To move the frontend, move this folder and install its dependencies with `npm install`.

## Development

1. Copy `.env.example` to `.env`.
2. Set `VITE_API_URL` to the backend API base URL, for example `http://127.0.0.1:8000/api/v1`.
3. Run `npm run dev`.

The backend must allow the frontend origin through its `CORS_ORIGINS` setting.

## Structure

- `src/pages` — route-level screens
- `src/components` — reusable UI components
- `src/hooks` — reusable React/browser behavior
- `src/services` — API requests and client-side persistence
- `src/styles.css` — global design tokens and shared styles
- `public` — frontend-owned static assets

`App.jsx` only composes pages and shared hooks. New frontend code should stay inside this directory; backend changes belong in the repository backend packages.
