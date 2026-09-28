$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$FrontendDirectory = Join-Path $ProjectRoot 'frontend'
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path $Python)) {
    $Python = 'python'
}

Write-Host 'Starting PostgreSQL and MinIO...'
docker compose up -d db minio
if ($LASTEXITCODE -ne 0) { throw 'Could not start Docker services. Make sure Docker Desktop is running and the MinIO image registry is accessible.' }

Write-Host 'Applying database migrations...'
& $Python -m alembic upgrade head
if ($LASTEXITCODE -ne 0) { throw 'Database migration failed.' }

Write-Host 'Seeding default avatars into MinIO...'
& $Python scripts/seed-default-avatars.py
if ($LASTEXITCODE -ne 0) { throw 'Default avatar seeding failed. Check that MinIO is running.' }

Write-Host 'Starting PixelBase backend at http://127.0.0.1:8000'
$Backend = Start-Process -FilePath $Python `
    -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--reload') `
    -WorkingDirectory $ProjectRoot `
    -PassThru

Write-Host 'Starting PixelBase frontend at http://localhost:5173'
$Frontend = Start-Process -FilePath 'npm.cmd' `
    -ArgumentList @('run', 'dev') `
    -WorkingDirectory $FrontendDirectory `
    -PassThru

function Stop-ProcessTree($ProcessId) {
    & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
}

try {
    Write-Host 'Both servers are running in separate windows. Press Ctrl+C here to stop both.'
    while (-not $Backend.HasExited -and -not $Frontend.HasExited) {
        Start-Sleep -Seconds 1
    }
}
finally {
    if (-not $Backend.HasExited) { Stop-ProcessTree $Backend.Id }
    if (-not $Frontend.HasExited) { Stop-ProcessTree $Frontend.Id }
}
