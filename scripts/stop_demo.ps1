# Stops the 5 services, the P2P worker and Prometheus. PostgreSQL, Memurai, Ollama and Grafana keep running.
# Run from the project folder:   .\scripts\stop_demo.ps1
8001, 8002, 8003, 8004, 8005, 9090 | ForEach-Object {
    $port = $_
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "stopped port $port"
    }
}
# The P2P worker has no port: find it by its command line
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "-m app\.worker" } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "stopped p2p_worker (pid $($_.ProcessId))"
    }
Write-Host "Done." -ForegroundColor Green
