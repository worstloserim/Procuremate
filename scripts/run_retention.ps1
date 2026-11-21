# Runs every retention / housekeeping job, one service after another.
#   .\scripts\run_retention.ps1                 -> real run
#   .\scripts\run_retention.ps1 -DryRun         -> only count, change nothing
#   .\scripts\run_retention.ps1 -DaysAhead 31   -> demo: pretend it is 31 days later
param([switch]$DryRun, [int]$DaysAhead = 0)

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "retention.log"

function Run-Job($service, [string[]]$jobArgs) {
    Write-Host "`n=== $service ===" -ForegroundColor Cyan
    Push-Location (Join-Path $root "services\$service")
    try {
        & $python -m app.jobs @jobArgs 2>&1 | Tee-Object -FilePath $log -Append
        if ($LASTEXITCODE -ne 0) { Write-Host "$service job FAILED (exit $LASTEXITCODE)" -ForegroundColor Red }
    } finally { Pop-Location }
}

$common = @("--days-ahead", "$DaysAhead")
if ($DryRun) {
    Write-Host "Identity housekeeping skipped in dry-run (it has no dry-run mode)." -ForegroundColor Yellow
} else {
    Run-Job "identity" (@("housekeeping") + $common)
}
$extra = @(); if ($DryRun) { $extra = @("--dry-run") }
Run-Job "chat" (@("retention") + $common + $extra)
Run-Job "knowledge" (@("housekeeping") + $common + $extra)
Run-Job "human_support" (@("housekeeping") + $common + $extra)
Write-Host "`nDone. Log: $log" -ForegroundColor Green
