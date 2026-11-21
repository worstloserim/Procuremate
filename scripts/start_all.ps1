# Teeno services alag windows mein. Har service ke logs logs\<service>.log mein bhi save honge.
$root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force "$root\logs" | Out-Null
$services = @(
    @{ name = "identity";  port = 8001 },
    @{ name = "knowledge"; port = 8002 },
    @{ name = "chat";      port = 8003 },
    @{ name = "human_support"; port = 8004 }
)
foreach ($s in $services) {
    $cmd = @"
`$env:PYTHONUNBUFFERED = '1'
& '$root\.venv\Scripts\Activate.ps1'
Set-Location '$root\services\$($s.name)'
`$Host.UI.RawUI.WindowTitle = 'FinanceFlow $($s.name) :$($s.port)'
uvicorn app.main:app --port $($s.port) | Tee-Object -FilePath '$root\logs\$($s.name).log' -Append
"@
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd
    Start-Sleep 2
}
"Chaaron services shuru ho rahi hain. API docs: http://127.0.0.1:8003/docs"
