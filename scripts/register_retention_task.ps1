# Optional: run all retention jobs every night at 02:30 (Windows Task Scheduler). Run once as admin.
$script = Join-Path $PSScriptRoot "run_retention.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Daily -At 2:30am
Register-ScheduledTask -TaskName "FinanceFlow Retention" -Action $action -Trigger $trigger `
    -Description "FinanceFlow AI: archive, cold storage, outbox and token cleanup" -Force
Write-Host "Registered. Check: Get-ScheduledTask -TaskName 'FinanceFlow Retention'"
