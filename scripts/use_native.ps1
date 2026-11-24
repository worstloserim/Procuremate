# Switch from Docker back to the native Windows setup.
# Run in PowerShell **as Administrator** (starting Windows services needs it), from the project folder:
#   .\scripts\use_native.ps1
#
# What it does:
#   1. docker compose down (containers stop; Docker volumes and their data are kept)
#   2. Starts the native Windows services again: postgresql*, Memurai*, Grafana*
#   3. Runs start_demo.ps1 (the 5 services on 8001-8005, the P2P worker, Ollama check, Prometheus)
# First time with P2P on native PostgreSQL: .\scripts\setup_p2p.ps1 -Target native (creates ff_p2p / ff_p2p_db)
param([switch]$NoBrowser)

. (Join-Path $PSScriptRoot "docker_common.ps1")

Write-Host "`n1. Stop Docker containers" -ForegroundColor Cyan
& (Join-Path $PSScriptRoot "docker_down.ps1")

Write-Host "`n2. Start native Windows services" -ForegroundColor Cyan
foreach ($pattern in $nativeWindowsServices) {
    $svc = Get-Service -Name $pattern -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $svc) { Warn "$pattern service not found"; continue }
    if ($svc.Status -eq "Running") { Ok "$($svc.Name) already running"; continue }
    try { Start-Service -Name $svc.Name -ErrorAction Stop; Ok "$($svc.Name) started" }
    catch { Bad "could not start $($svc.Name). Run this script as Administrator." }
}

Write-Host "`n3. Native services (start_demo.ps1)" -ForegroundColor Cyan
if ($NoBrowser) { & (Join-Path $PSScriptRoot "start_demo.ps1") -NoBrowser }
else { & (Join-Path $PSScriptRoot "start_demo.ps1") }
