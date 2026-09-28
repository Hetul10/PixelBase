#!/usr/bin/env bash

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONTEND_DIR="$PROJECT_ROOT/frontend"

if [[ -x "$PROJECT_ROOT/.venv/Scripts/python.exe" ]]; then
  PYTHON="$PROJECT_ROOT/.venv/Scripts/python.exe"
elif [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  PYTHON="$PROJECT_ROOT/.venv/bin/python"
else
  PYTHON="python"
fi

echo "Starting PostgreSQL and MinIO..."
docker compose up -d db minio

echo "Applying database migrations..."
(cd "$PROJECT_ROOT" && "$PYTHON" -m alembic upgrade head)

echo "Seeding default avatars into MinIO..."
(cd "$PROJECT_ROOT" && "$PYTHON" scripts/seed-default-avatars.py)

cleanup() {
  trap - INT TERM EXIT
  [[ -n "${BACKEND_PID:-}" ]] && kill "$BACKEND_PID" 2>/dev/null || true
  [[ -n "${FRONTEND_PID:-}" ]] && kill "$FRONTEND_PID" 2>/dev/null || true
}

trap cleanup INT TERM EXIT

echo "Starting PixelBase backend at http://127.0.0.1:8000"
(cd "$PROJECT_ROOT" && "$PYTHON" -m uvicorn app.main:app --reload) &
BACKEND_PID=$!

echo "Starting PixelBase frontend at http://localhost:5173"
(cd "$FRONTEND_DIR" && npm run dev) &
FRONTEND_PID=$!

echo "Both servers are running. Press Ctrl+C to stop both."
wait -n "$BACKEND_PID" "$FRONTEND_PID"
