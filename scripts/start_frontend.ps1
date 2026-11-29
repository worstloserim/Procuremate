# Starts the React frontend (Vite) in its own window: http://127.0.0.1:5173
# Run from the project folder:   .\scripts\start_frontend.ps1
# The backend services must run too (.\scripts\start_all.ps1). First time only: npm install (done here).
$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root "frontend"
if (-not (Test-Path (Join-Path $frontend "node_modules"))) {
    Push-Location $frontend
    try { npm install } finally { Pop-Location }
}
$cmd = @"
Set-Location '$frontend'
`$Host.UI.RawUI.WindowTitle = 'ProcureMate frontend :5173'
npm run dev
"@
Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd
"Frontend shuru ho raha hai: http://127.0.0.1:5173"
