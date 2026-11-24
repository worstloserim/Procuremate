# Shared helpers for the docker_*.ps1 and use_*.ps1 scripts. Not run on its own; the other scripts
# load it with:  . (Join-Path $PSScriptRoot "docker_common.ps1")

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Ok($msg)   { Write-Host "  OK    $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "  WARN  $msg" -ForegroundColor Yellow }
function Bad($msg)  { Write-Host "  FAIL  $msg" -ForegroundColor Red }

# The FinanceFlow services and their ports (same in Docker and native)
$services = [ordered]@{ identity = 8001; knowledge = 8002; chat = 8003; human_support = 8004; p2p = 8005 }
# Background workers: no port, health comes from the container healthcheck (heartbeat file)
$workers = @("p2p_worker")

function Get-ContainerHealth([string]$service) {
    # "healthy", "unhealthy", "starting", "running" (no healthcheck) or "missing"
    $row = Compose ps $service --format json 2>$null | Where-Object { $_ -match "^\s*[\[{]" } |
        ForEach-Object { $_ | ConvertFrom-Json } | ForEach-Object { $_ } | Select-Object -First 1
    if (-not $row) { return "missing" }
    if ($row.State -ne "running") { return $row.State }
    if ($row.Health) { return $row.Health }
    return "running"
}

# Docker Desktop does not always put docker.exe on PATH, so look in the usual places too.
function Find-Docker {
    $cmd = Get-Command docker.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        "$env:ProgramFiles\Docker\Docker\resources\bin\docker.exe",
        "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin\docker.exe"
    )
    foreach ($path in $candidates) { if (Test-Path $path) { return $path } }
    return $null
}

$docker = Find-Docker
if (-not $docker) {
    Bad "docker.exe not found. Install and start Docker Desktop."
    exit 1
}
# docker.exe needs its helpers (docker-credential-desktop ...) from the same folder on PATH
$dockerBin = Split-Path -Parent $docker
if (($env:Path -split ";") -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }

function Compose {
    # docker compose with the project's compose file, from the project root
    & $docker compose @args
}

function Test-DockerRunning {
    & $docker info --format "{{.ServerVersion}}" *> $null
    return ($LASTEXITCODE -eq 0)
}

function Test-PortBusy([int]$port) {
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Native Windows services that use the same ports as the Docker containers.
# Same name patterns as start_demo.ps1. Nothing is ever uninstalled.
$nativeWindowsServices = @("postgresql*", "Memurai*", "Grafana*")
