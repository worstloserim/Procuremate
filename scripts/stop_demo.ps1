# Stops the 4 services and Prometheus. PostgreSQL, Memurai, Ollama and Grafana keep running.
# Run from the project folder:   .\scripts\stop_demo.ps1
8001, 8002, 8003, 8004, 9090 | ForEach-Object {
    $port = $_
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "stopped port $port"
    }
}
Write-Host "Done." -ForegroundColor Green
