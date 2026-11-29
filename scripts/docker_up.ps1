# Starts FinanceFlow in Docker and waits until it is healthy.
# Run from the project folder:
#   .\scripts\docker_up.ps1                  # core: postgres, redis, migrate, 5 services, p2p_worker, nginx (~2.7 GB RAM)
# First time after P2P was added, on an old postgres volume: .\scripts\setup_p2p.ps1 -Target docker
#   .\scripts\docker_up.ps1 -Profile full    # core + rabbitmq, prometheus, grafana, Redis/PostgreSQL exporters (~3 GB RAM)
#   .\scripts\docker_up.ps1 -Profile storage # full + minio (C1: only once MINIO_IMAGE / MINIO_MC_IMAGE are set in .env)
#   -NoBuild   start without rebuilding the images
# The native services must be stopped first (they use the same ports): .\scripts\use_docker.ps1 does both.
param(
    [ValidateSet("core", "full", "storage")][string]$Profile = "core",
    [switch]$NoBuild
)

. (Join-Path $PSScriptRoot "docker_common.ps1")
$profileArgs = @()
if ($Profile -eq "full")    { $profileArgs = @("--profile", "full") }
if ($Profile -eq "storage") { $profileArgs = @("--profile", "full", "--profile", "storage") }   # C1: MinIO separate

# ---------- 1. Checks ----------
Write-Host "`n1. Checks" -ForegroundColor Cyan
if (-not (Test-DockerRunning)) { Bad "Docker Desktop is not running. Start it and try again."; exit 1 }
Ok "Docker is running"

if (-not (Test-Path (Join-Path $root ".env"))) { Bad "Root .env not found."; exit 1 }

# .env.docker for every service (container hostnames only, no secrets), made from the example once
foreach ($name in $services.Keys) {
    $example = Join-Path $root "services\$name\.env.docker.example"
    $target  = Join-Path $root "services\$name\.env.docker"
    if (-not (Test-Path $target)) { Copy-Item $example $target; Ok "services\$name\.env.docker created from the example" }
}

# An older .env.docker may miss a key that was added to the example later (P1.3c). Key names only, never values.
. (Join-Path $PSScriptRoot "env_keys.ps1")
$keyProblems = @()
foreach ($name in $services.Keys) {
    $missing = Get-MissingEnvKeys (Join-Path $root "services\$name\.env.docker.example") (Join-Path $root "services\$name\.env.docker")
    if ($missing.Count -gt 0) { $keyProblems += "services\$name\.env.docker is missing: $($missing -join ', ')" }
}
if ($keyProblems.Count -gt 0) {
    foreach ($problem in $keyProblems) { Bad $problem }
    Write-Host "        Copy the missing lines from the matching .env.docker.example, then run this script again." -ForegroundColor Yellow
    exit 1
}
Ok "every services\*\.env.docker has all the keys of its example"

# compose checks that every needed key is in the root .env (it prints only errors, never values)
Compose @profileArgs config --quiet
if ($LASTEXITCODE -ne 0) { Bad "docker-compose.yml or the root .env has a problem (see the message above)."; exit 1 }
Ok "compose file and .env keys are complete"

# Gateway port: 80, or 8080 when something on Windows already uses 80 (IIS, HTTP.sys ...)
if (-not $env:NGINX_PORT) {
    $config = (Compose config --format json 2>$null | Out-String | ConvertFrom-Json)  # kept in memory, never printed
    $gatewayPort = [int]($config.services.nginx.ports | Select-Object -First 1).published
    $config = $null
    if ($gatewayPort -eq 80 -and (Test-PortBusy 80)) {
        $env:NGINX_PORT = "8080"
        Warn "port 80 is busy on Windows: the gateway uses http://localhost:8080 (set NGINX_PORT in .env to choose)"
        $gatewayPort = 8080
    }
} else { $gatewayPort = [int]$env:NGINX_PORT }

# Ports the containers need must be free (a native copy still running is the usual reason)
$needed = @{ $gatewayPort = "nginx" }
foreach ($name in $services.Keys) { $needed[$services[$name]] = $name }
if (-not $env:DOCKER_PG_PORT)    { $needed[5432] = "postgres (native PostgreSQL?)" }
if (-not $env:DOCKER_REDIS_PORT) { $needed[6379] = "redis (Memurai?)" }
if ($Profile -ne "core") {
    if (-not $env:DOCKER_GRAFANA_PORT)    { $needed[3000] = "grafana (native Grafana?)" }
    if (-not $env:DOCKER_PROMETHEUS_PORT) { $needed[9090] = "prometheus (native Prometheus?)" }
}
$running = (Compose ps --services --status running 2>$null)
$busy = @()
foreach ($port in $needed.Keys) {
    $owner = $needed[$port]
    $mine = $running -contains (($owner -split " ")[0])   # already our own container: fine
    if (-not $mine -and (Test-PortBusy $port)) { $busy += "$port ($owner)" }
}
if ($busy.Count -gt 0) {
    Bad ("these ports are already in use: " + ($busy -join ", "))
    Write-Host "        Stop the native copies first: .\scripts\use_docker.ps1 (as Administrator)" -ForegroundColor Yellow
    exit 1
}
Ok "ports are free"

# ---------- 2. Build and start ----------
Write-Host "`n2. Start ($Profile)" -ForegroundColor Cyan
# Build first, so the services below are down only for the migration itself
if (-not $NoBuild) {
    Compose @profileArgs build
    if ($LASTEXITCODE -ne 0) { Bad "docker compose build failed (see the messages above)."; exit 1 }
}

# Migrations never run while an OLD p2p or p2p_worker is running (P2.5, owner decision 28 Nov): old code does not
# know new timer kinds and cancels them (seen: the fresh_rfq timer of RT0002540). So: stop both (no data change),
# run migrate on its own and wait for it, and start them again only after migrate finished OK.
Compose stop p2p_worker p2p
if ($LASTEXITCODE -ne 0) { Bad "could not stop p2p and p2p_worker. Logs: docker compose logs p2p"; exit 1 }
Ok "p2p and p2p_worker stopped for the migration"
Compose @profileArgs run --rm -T migrate
if ($LASTEXITCODE -ne 0) {
    Bad "migrate failed; p2p and p2p_worker stay stopped. Logs: docker compose logs migrate"
    exit 1
}
Ok "migrate finished OK"

$upArgs = @("up", "-d", "--no-build")       # the images were built above (or -NoBuild)
Compose @profileArgs @upArgs
if ($LASTEXITCODE -ne 0) {
    Bad "docker compose up failed. Logs: docker compose logs migrate   (or identity, knowledge ...)"
    exit 1
}

# nginx looks up the service IPs once at start. When services are rebuilt but nginx is not
# (its image came from cache), it keeps the old IPs and answers 502. So: always restart it.
Compose restart nginx
if ($LASTEXITCODE -ne 0) { Bad "nginx restart failed. Logs: docker compose logs nginx"; exit 1 }
$nginxHealth = "missing"
for ($i = 0; $i -lt 30; $i++) {
    $nginxHealth = Get-ContainerHealth "nginx"
    if ($nginxHealth -eq "healthy") { break }
    Start-Sleep 2
}
if ($nginxHealth -eq "healthy") { Ok "nginx restarted (fresh service addresses) and healthy" }
else { Bad "nginx is $nginxHealth after the restart. Logs: docker compose logs nginx"; exit 1 }
# C1: Prometheus reads its mounted config only at start; a restart picks up new scrape jobs (exporters)
if ($Profile -ne "core") {
    Compose restart prometheus
    if ($LASTEXITCODE -ne 0) { Bad "prometheus restart failed. Logs: docker compose logs prometheus"; exit 1 }
    Ok "prometheus restarted (current scrape jobs)"
}

# ---------- 3. Wait until healthy ----------
Write-Host "`n3. Health" -ForegroundColor Cyan
$allOk = $true
foreach ($name in $services.Keys) {
    $port = $services[$name]; $state = "down"
    for ($i = 0; $i -lt 45; $i++) {
        try {
            $ready = Invoke-RestMethod "http://127.0.0.1:$port/health/ready" -TimeoutSec 3
            if ($ready.status -eq "ready") { $state = "ready"; break }
        } catch {
            if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 503) { $state = "degraded" }
        }
        Start-Sleep 2
    }
    if ($state -eq "ready") { Ok "$name ready on $port" }
    elseif ($state -eq "degraded") { Warn "$name is up on $port but a dependency is failing (see /health/ready)"; $allOk = $false }
    else { Bad "$name is not answering on $port. Logs: docker compose logs $name"; $allOk = $false }
}
# Workers have no port: wait for the container healthcheck (heartbeat file fresh)
foreach ($name in $workers) {
    $health = "missing"
    for ($i = 0; $i -lt 45; $i++) {
        $health = Get-ContainerHealth $name
        if ($health -eq "healthy") { break }
        Start-Sleep 2
    }
    if ($health -eq "healthy") { Ok "$name running (healthy)" }
    else { Bad "$name is $health. Logs: docker compose logs $name"; $allOk = $false }
}
try { Invoke-WebRequest "http://127.0.0.1:$gatewayPort/" -UseBasicParsing -TimeoutSec 5 | Out-Null; Ok "nginx gateway on http://localhost:$gatewayPort" }
catch { Bad "nginx gateway is not answering on $gatewayPort. Logs: docker compose logs nginx"; $allOk = $false }

Write-Host ""
if ($allOk) { Write-Host "ProcureMate is running in Docker ($Profile)." -ForegroundColor Green }
else { Write-Host "Some checks failed (see above). Details: .\scripts\docker_smoke.ps1" -ForegroundColor Red }
Write-Host "  App (React)   : http://localhost:$gatewayPort"
Write-Host "  API docs      : http://127.0.0.1:8001/docs  8002/docs  8003/docs  8004/docs  8005/docs"
if ($Profile -ne "core") {
    Write-Host "  Grafana       : http://localhost:3000      Prometheus : http://127.0.0.1:9090"
    Write-Host "  RabbitMQ UI   : http://localhost:15672"
}
if ($Profile -eq "storage") { Write-Host "  MinIO         : http://localhost:9001" }
Write-Host "  Empty database? Create the admin and test policies: .\scripts\docker_seed.ps1 -AdminEmail you@company.com"
if (-not $allOk) { exit 1 }
# Success. Without this the script returns the exit code of its last docker call, which is -1
# when Get-ContainerHealth's Select-Object -First 1 stops docker.exe early.
exit 0
