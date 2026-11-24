# Stops and removes the FinanceFlow containers (core and full profile).
# Data stays: the Docker volumes (database, files, cold storage, Grafana ...) are NOT removed.
# Run from the project folder:   .\scripts\docker_down.ps1
. (Join-Path $PSScriptRoot "docker_common.ps1")

if (-not (Test-DockerRunning)) { Warn "Docker Desktop is not running: nothing to stop."; exit 0 }

Compose --profile full down
if ($LASTEXITCODE -ne 0) { Bad "docker compose down failed (see above)."; exit 1 }
Ok "FinanceFlow containers stopped. Data volumes kept (see: docker volume ls)."
