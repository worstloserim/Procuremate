# Stops and removes the ProcureMate containers (core, full and storage profiles).
# Data stays: the Docker volumes (database, files, cold storage, Grafana ...) are NOT removed.
# Run from the project folder:   .\scripts\docker_down.ps1
. (Join-Path $PSScriptRoot "docker_common.ps1")

if (-not (Test-DockerRunning)) { Warn "Docker Desktop is not running: nothing to stop."; exit 0 }

Compose --profile full --profile storage down
if ($LASTEXITCODE -ne 0) { Bad "docker compose down failed (see above)."; exit 1 }
Ok "ProcureMate containers stopped. Data volumes kept (see: docker volume ls)."
