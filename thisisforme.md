# PixelBase local-service checks

Run these commands from the project root in PowerShell:

```powershell
cd D:\Instagram
```

## Fastest status check

```powershell
docker compose ps
```

Expected services:

- `pixelbase-postgres` - PostgreSQL on port `5432`
- `pixelbase-minio` - MinIO API on port `9000`, console on port `9001`

`running` means the container is started. For PostgreSQL, also check that its health is `healthy`.

## Is Docker itself running?

```powershell
docker info
docker context ls
docker desktop status
```

If `docker info` reports that it cannot connect to `//./pipe/docker_engine`, Docker's engine is not running.

Start Docker Desktop from the command line (current Docker Desktop versions):

```powershell
docker desktop start
```

Start it without waiting for the command to finish:

```powershell
docker desktop start --detach
```

Then wait until this succeeds before starting containers:

```powershell
docker info
```

## Start or stop this project's Docker services

Start PostgreSQL and MinIO:

```powershell
docker compose up -d db minio
```

Stop them while preserving their database and object-storage volumes:

```powershell
docker compose stop db minio
```

See container logs:

```powershell
docker compose logs --tail 100 db
docker compose logs --tail 100 minio
docker compose logs -f db minio
```

## Check PostgreSQL

Check the container's own PostgreSQL readiness probe:

```powershell
docker compose exec db pg_isready -U pixelbase -d pixelbase
```

Inspect the container's state and health:

```powershell
docker inspect --format '{{.State.Status}} | {{if .State.Health}}{{.State.Health.Status}}{{end}}' pixelbase-postgres
```

Check that Windows is listening on PostgreSQL's port:

```powershell
Test-NetConnection 127.0.0.1 -Port 5432
```

## Check MinIO

Check MinIO's live and ready endpoints:

```powershell
Invoke-WebRequest http://127.0.0.1:9000/minio/health/live -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:9000/minio/health/ready -UseBasicParsing
```

Check its API and console ports:

```powershell
Test-NetConnection 127.0.0.1 -Port 9000
Test-NetConnection 127.0.0.1 -Port 9001
```

## Check the PixelBase API

The API is not a Docker Compose service in this project; it runs locally with Uvicorn.

```powershell
Invoke-WebRequest http://127.0.0.1:8000/health -UseBasicParsing
```

Expected response body:

```json
{"status":"ok"}
```

Check whether anything is listening on its port:

```powershell
Test-NetConnection 127.0.0.1 -Port 8000
Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue
```

Start the API after Docker, database migrations, and the virtual environment are ready:

```powershell
.\.venv\Scripts\Activate.ps1
alembic upgrade head
uvicorn app.main:app --reload
```

## Check the React frontend

The frontend also runs outside Docker:

```powershell
Invoke-WebRequest http://127.0.0.1:5173 -UseBasicParsing
Test-NetConnection 127.0.0.1 -Port 5173
```

Start it in another PowerShell window:

```powershell
cd D:\Instagram\frontend
npm run dev
```

If Vite chooses a different port because `5173` is busy, use the address it prints.

## One complete local start sequence

Open separate PowerShell windows for the API and frontend, then run:

```powershell
# Window 1: Docker services
cd D:\Instagram
docker desktop start
docker compose up -d db minio
docker compose ps
docker compose exec db pg_isready -U pixelbase -d pixelbase
Invoke-WebRequest http://127.0.0.1:9000/minio/health/ready -UseBasicParsing
```

```powershell
# Window 2: API
cd D:\Instagram
.\.venv\Scripts\Activate.ps1
alembic upgrade head
uvicorn app.main:app --reload
```

```powershell
# Window 3: frontend
cd D:\Instagram\frontend
npm run dev
```

Finally, verify:

```powershell
Invoke-WebRequest http://127.0.0.1:8000/health -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:5173 -UseBasicParsing
```

## Important notes

- `docker compose down` stops and removes containers and networks, but keeps named volumes by default.
- Do **not** add `-v` to `docker compose down` unless you intentionally want to delete the local PostgreSQL and MinIO data.
- This repository's Compose file currently includes only PostgreSQL and MinIO. The API and frontend are local processes.
- On Windows, the normal Linux-container setup needs Docker Desktop (or an alternative Docker-compatible engine). You can start Docker Desktop from the CLI with `docker desktop start`; it does not require manually opening the dashboard.
- The Windows `com.docker.service` helper alone is not the Linux Docker engine used by this project. To avoid Docker Desktop entirely, install and configure another Docker-compatible Linux engine, such as Docker Engine inside WSL2, Rancher Desktop, or Podman, then make sure `docker compose` is pointed at that engine.
