# Saari services alag windows mein. Har service ke logs logs\<service>.log mein bhi save honge.
$root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force "$root\logs" | Out-Null
$services = @(
    @{ name = "identity";  port = 8001 },
    @{ name = "knowledge"; port = 8002 },
    @{ name = "chat";      port = 8003 },
    @{ name = "human_support"; port = 8004 },
    @{ name = "p2p";       port = 8005 },
    # P2P worker: no API port; runs inside services\p2p (timers, docs/P2P_DESIGN.md section 11).
    # P4.2: it serves its metrics for Prometheus on 127.0.0.1:9105 (P2P_WORKER_METRICS_PORT).
    @{ name = "p2p_worker"; folder = "p2p"; run = "python -m app.worker" }
)
foreach ($s in $services) {
    $folder = if ($s.folder) { $s.folder } else { $s.name }
    $run = if ($s.run) { $s.run } else { "uvicorn app.main:app --port $($s.port)" }
    $title = if ($s.port) { "FinanceFlow $($s.name) :$($s.port)" } else { "FinanceFlow $($s.name)" }
    $cmd = @"
`$env:PYTHONUNBUFFERED = '1'
& '$root\.venv\Scripts\Activate.ps1'
Set-Location '$root\services\$folder'
`$Host.UI.RawUI.WindowTitle = '$title'
$run | Tee-Object -FilePath '$root\logs\$($s.name).log' -Append
"@
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd
    Start-Sleep 2
}
"Saari services shuru ho rahi hain (8001-8005 + p2p_worker). API docs: http://127.0.0.1:8003/docs"
