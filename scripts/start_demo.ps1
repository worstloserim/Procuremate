# Starts everything for the FinanceFlow AI demo and checks it.
# Run from the project folder:   .\scripts\start_demo.ps1
#   -NoBrowser   do not open the browser tabs
param([switch]$NoBrowser)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Ok($msg)   { Write-Host "  OK    $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "  WARN  $msg" -ForegroundColor Yellow }
function Bad($msg)  { Write-Host "  FAIL  $msg" -ForegroundColor Red }

# ---------- 1. Things the services need ----------
Write-Host "`n1. Dependencies" -ForegroundColor Cyan
foreach ($name in @("postgresql*", "Memurai*", "Grafana*")) {
    $svc = Get-Service -Name $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $svc) { Warn "$name service not found"; continue }
    if ($svc.Status -ne "Running") {
        try { Start-Service $svc.Name; Ok "$($svc.Name) started" }
        catch { Bad "$($svc.Name) is stopped. Start it as admin: Start-Service $($svc.Name)" }
    } else { Ok "$($svc.Name) running" }
}
try {
    Invoke-RestMethod http://127.0.0.1:11434/api/tags -TimeoutSec 3 | Out-Null; Ok "Ollama running"
} catch {
    Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep 5
    try { Invoke-RestMethod http://127.0.0.1:11434/api/tags -TimeoutSec 3 | Out-Null; Ok "Ollama started" }
    catch { Bad "Ollama is not running. Open the Ollama app or run: ollama serve" }
}

# ---------- 2. Stop old copies, start the 5 services and the P2P worker ----------
Write-Host "`n2. Services" -ForegroundColor Cyan
8001, 8002, 8003, 8004, 8005 | ForEach-Object {
    Get-NetTCPConnection -LocalPort $_ -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}
# The P2P worker has no port: find it by its command line
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "-m app\.worker" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep 1
& (Join-Path $PSScriptRoot "start_all.ps1")

# ---------- 3. Wait until every service is ready, on the right port ----------
$expected = [ordered]@{ 8001 = "identity"; 8002 = "knowledge"; 8003 = "chat"; 8004 = "human_support"; 8005 = "p2p" }
$allReady = $true
foreach ($port in $expected.Keys) {
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $h = Invoke-RestMethod "http://127.0.0.1:$port/health/ready" -TimeoutSec 2
            if ($h.status -eq "ready") { $ready = $true; break }
        } catch { }
        Start-Sleep 2
    }
    if (-not $ready) { Bad "$($expected[$port]) on $port is not ready. See logs\$($expected[$port]).log"; $allReady = $false; continue }
    $title = (Invoke-RestMethod "http://127.0.0.1:$port/openapi.json").info.title
    if ($title -ne $expected[$port]) { Bad "port $port runs '$title', expected '$($expected[$port])'"; $allReady = $false }
    else { Ok "$title ready on $port" }
}
$workerUp = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "-m app\.worker" }
if ($workerUp) { Ok "p2p_worker running (logs\p2p_worker.log)" }
else { Bad "p2p_worker is not running. See logs\p2p_worker.log"; $allReady = $false }

# ---------- 4. Prometheus ----------
Write-Host "`n3. Monitoring" -ForegroundColor Cyan
if (Get-NetTCPConnection -LocalPort 9090 -State Listen -ErrorAction SilentlyContinue) { Ok "Prometheus already running" }
else { & (Join-Path $PSScriptRoot "start_monitoring.ps1") }

# ---------- 5. Links ----------
Write-Host ""
if ($allReady) { Write-Host "Everything is up." -ForegroundColor Green }
else { Write-Host "Some checks failed (see above)." -ForegroundColor Red }
Write-Host "  API docs      : http://127.0.0.1:8001/docs  8002/docs  8003/docs  8004/docs  8005/docs"
Write-Host "  Grafana       : http://localhost:3000"
Write-Host "  Prometheus    : http://127.0.0.1:9090"
if (-not $NoBrowser) {
    Start-Process "http://localhost:3000"
}
