# Switch from the native Windows setup to Docker.
# Run in PowerShell **as Administrator** (stopping Windows services needs it), from the project folder:
#   .\scripts\use_docker.ps1                 # core
#   .\scripts\use_docker.ps1 -Profile full
#
# What it does (nothing is uninstalled, nothing is changed in the native setup):
#   1. Stops the native Windows services that use the same ports:
#        postgresql* (e.g. postgresql-x64-18, port 5432), Memurai* (6379), Grafana* (3000)
#   2. Stops the processes started by start_demo.ps1 / start_all.ps1 / start_monitoring.ps1:
#        uvicorn on 8001-8005, the P2P worker (no port), Vite on 5173, Prometheus on 9090
#   3. Runs docker_up.ps1
# Back to native: .\scripts\use_native.ps1
param([ValidateSet("core", "full")][string]$Profile = "core")

. (Join-Path $PSScriptRoot "docker_common.ps1")

Write-Host "`n1. Stop native Windows services" -ForegroundColor Cyan
$running = @()
foreach ($pattern in $nativeWindowsServices) {
    $running += Get-Service -Name $pattern -ErrorAction SilentlyContinue | Where-Object Status -eq "Running"
}
if ($running.Count -gt 0 -and -not (Test-Admin)) {
    Bad ("these Windows services are running: " + (($running | ForEach-Object Name) -join ", "))
    Write-Host "        Stopping them needs Administrator. Open PowerShell as Administrator and run this script again." -ForegroundColor Yellow
    exit 1
}
foreach ($svc in $running) {
    try { Stop-Service -Name $svc.Name -ErrorAction Stop; Ok "$($svc.Name) stopped" }
    catch { Bad "could not stop $($svc.Name): $($_.Exception.Message)"; exit 1 }
}
if ($running.Count -eq 0) { Ok "no native Windows service running" }

Write-Host "`n2. Stop native processes" -ForegroundColor Cyan
$ports = [ordered]@{ 8001 = "identity"; 8002 = "knowledge"; 8003 = "chat"; 8004 = "human_support"; 8005 = "p2p"; 5173 = "Vite"; 9090 = "Prometheus" }
foreach ($port in $ports.Keys) {
    $listeners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($l in $listeners) {
        $proc = Get-Process -Id $l.OwningProcess -ErrorAction SilentlyContinue
        # Docker Desktop's own port forwarders are left alone
        if ($proc -and $proc.ProcessName -notmatch "docker|wslrelay|vpnkit|com.docker") {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            Ok "$($ports[$port]) ($($proc.ProcessName)) on $port stopped"
        }
    }
}
# The native P2P worker has no port: find it by its command line (the Docker one runs inside a container)
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "-m app\.worker" } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Ok "p2p_worker (python, pid $($_.ProcessId)) stopped"
    }

Write-Host "`n3. Docker" -ForegroundColor Cyan
& (Join-Path $PSScriptRoot "docker_up.ps1") -Profile $Profile
exit $LASTEXITCODE
