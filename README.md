# PixelBase

Backend-focused social media platform for learning system design.

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Set POSTGRES_PASSWORD and the matching password in DATABASE_URL, a random
# JWT_SECRET, and matching MINIO_ACCESS_KEY / MINIO_SECRET_KEY in .env.
docker compose up -d db
alembic upgrade head
fastapi dev app/main.py
```

Avatar files use the local MinIO S3-compatible object store. Start it with:

```powershell
docker compose up -d minio
```

MinIO's API is available at <http://127.0.0.1:9000> and its console at <http://127.0.0.1:9001>.
Set the MinIO credentials and `MINIO_LICENSE_PATH` in `.env`; Compose mounts the license read-only. The application creates the `pixelbase` bucket on the first avatar upload. Keep `.env` private and out of Git. Existing PostgreSQL and MinIO volumes retain their initialized credentials; changing `.env` alone does not rotate them.

To start the backend and frontend together from Git Bash, WSL, or another Bash shell:

```bash
bash scripts/start-dev.sh
```

The backend runs at <http://127.0.0.1:8000> and the frontend runs at <http://localhost:5173>.
Press `Ctrl+C` to stop both servers.

On Windows PowerShell, use the native launcher instead:

```powershell
.\scripts\start-dev.ps1
```

The launcher only starts the API and frontend. Start PostgreSQL and MinIO, apply migrations, and seed defaults separately when needed:

```powershell
.\.venv\Scripts\python.exe scripts\seed-default-avatars.py
```

To run the backend directly with Uvicorn:

```powershell
uvicorn app.main:app --reload
```

Open the API documentation at <http://127.0.0.1:8000/docs>.

## Phase 1 worker and reconciliation commands

Ensure PostgreSQL (`docker compose up -d db` + `alembic upgrade head`) and MinIO (`docker compose up -d minio`) are running before starting the API or worker. Both `app/main.py` and the worker run `check_database_connection()` at startup and fail fast if PostgreSQL is unreachable.

Run the durable outbox media/cleanup worker:

```powershell
# Process at most one due outbox job and exit cleanly:
.\.venv\Scripts\python.exe scripts\run-worker.py --once

# Run in continuous polling mode:
.\.venv\Scripts\python.exe scripts\run-worker.py
```

Reconcile materialized `UserStats` and `PostStats` counters:

```powershell
# Dry-run: report drift without changing database rows:
.\.venv\Scripts\python.exe scripts\reconcile-counters.py

# Apply repairs to drifted counters:
.\.venv\Scripts\python.exe scripts\reconcile-counters.py --apply
```

Run the test suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Current endpoints

- `POST /api/v1/auth/register` — create an account
- `POST /api/v1/auth/login` — get a JWT access token
- `GET /api/v1/auth/me` — get the authenticated user
- `GET /api/v1/profile` — read the authenticated user's profile
- `PATCH /api/v1/profile` — update the authenticated user's username or bio
- `GET /health` — health check

PostgreSQL runs in Docker and its data is stored in the `postgres_data` Docker volume. Database schema changes are managed with Alembic migrations.

See the [product requirements](docs/prd.md) and [engineering best practices](docs/engineering-best-practices.md).
