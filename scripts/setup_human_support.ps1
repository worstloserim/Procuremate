# One-time setup for Batch 6 (Human Support). Run from the project folder:
#   .\scripts\setup_human_support.ps1
# It never prints a password or key.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$rootEnv = Join-Path $root ".env"
$chatEnv = Join-Path $root "services\chat\.env"
$supportEnv = Join-Path $root "services\human_support\.env"

# 1. Shared key: only the Chat service may create support requests
if (-not (Select-String -Path $rootEnv -Pattern "^INTERNAL_SERVICE_KEY=" -Quiet)) {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $key = -join ($bytes | ForEach-Object { $_.ToString("x2") })
    Add-Content -Path $rootEnv -Value "INTERNAL_SERVICE_KEY=$key"
    Write-Host "INTERNAL_SERVICE_KEY added to the root .env" -ForegroundColor Green
} else { Write-Host "INTERNAL_SERVICE_KEY already in the root .env" }

# 2. Human Support DATABASE_URL = Chat's, with the ff_support_db database
if (-not (Test-Path $supportEnv)) {
    $line = (Select-String -Path $chatEnv -Pattern "^DATABASE_URL=").Line
    if (-not $line) { throw "DATABASE_URL not found in services\chat\.env" }
    $dbName = ($line -split "/")[-1]
    $newLine = $line.Substring(0, $line.Length - $dbName.Length) + "ff_support_db"
    Set-Content -Path $supportEnv -Encoding utf8 -Value $newLine
    Write-Host "services\human_support\.env created (database ff_support_db; chat uses $dbName)" -ForegroundColor Green
} else { Write-Host "services\human_support\.env already exists" }

# 3. start_all.ps1: add human_support on 8004
$startAll = Join-Path $PSScriptRoot "start_all.ps1"
$text = Get-Content $startAll -Raw
if ($text -notmatch "human_support") {
    $text = $text -replace '(@\{\s*name\s*=\s*"chat";\s*port\s*=\s*8003\s*\})', ('$1,' + "`r`n" + '    @{ name = "human_support"; port = 8004 }')
    Set-Content -Path $startAll -Value $text -Encoding utf8
    Write-Host "start_all.ps1 now also starts human_support on 8004" -ForegroundColor Green
} else { Write-Host "start_all.ps1 already has human_support" }
Select-String -Path $startAll -Pattern "port\s*=\s*800"
