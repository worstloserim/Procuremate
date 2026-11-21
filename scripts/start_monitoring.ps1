# Starts Prometheus (Grafana runs as a Windows service after its installer).
#   .\scripts\start_monitoring.ps1
#   .\scripts\start_monitoring.ps1 -PromDir "D:\tools\prometheus"
param([string]$PromDir = "C:\financeflow\tools\prometheus")

$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $PromDir "prometheus.exe"
if (-not (Test-Path $exe)) { throw "prometheus.exe not found in $PromDir. Extract the Prometheus zip there." }

$config = Join-Path $root "monitoring\prometheus.yml"
& (Join-Path $PromDir "promtool.exe") check config $config
if ($LASTEXITCODE -ne 0) { throw "prometheus.yml has an error (see above)." }

$data = "C:\financeflow\prometheus-data"   # outside OneDrive: many small files
New-Item -ItemType Directory -Force $data, (Join-Path $root "logs") | Out-Null
Start-Process -FilePath $exe -WindowStyle Minimized `
    -RedirectStandardError (Join-Path $root "logs\prometheus.log") `
    -ArgumentList "--config.file=`"$config`"", "--storage.tsdb.path=`"$data`"", "--storage.tsdb.retention.time=15d"

Start-Sleep 3
try {
    $targets = (Invoke-RestMethod http://127.0.0.1:9090/api/v1/targets).data.activeTargets
    $targets | ForEach-Object { "{0,-10} {1}" -f $_.labels.job, $_.health }
    Write-Host "Prometheus: http://127.0.0.1:9090   Grafana: http://127.0.0.1:3000" -ForegroundColor Green
} catch { Write-Host "Prometheus did not answer yet. See logs\prometheus.log" -ForegroundColor Yellow }
