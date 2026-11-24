# One-time setup for the P2P service (Batch P2P-0). Run from the project folder:
#   .\scripts\setup_p2p.ps1                  # auto: native PostgreSQL if its Windows service runs, else Docker
#   .\scripts\setup_p2p.ps1 -Target native   # native PostgreSQL 18 (asks for the postgres superuser password)
#   .\scripts\setup_p2p.ps1 -Target docker   # the Docker postgres container (no password prompt)
#
# Before: add P2P_DB_PASSWORD=<your choice> to the root .env yourself.
# It is idempotent: role ff_p2p and database ff_p2p_db are created only when missing, otherwise skipped.
# It never prints a password and never puts one on a command line (psql reads it with \getenv).
# Steps: 1. role + database  2. check the password works  3. services\p2p\.env  4. alembic upgrade head
#   -UpdatePassword   the role already exists but P2P_DB_PASSWORD was changed: set the role's password to the
#                     .env value and rewrite services\p2p\.env (only with this switch; otherwise existing = skipped)
param(
    [ValidateSet("auto", "native", "docker")][string]$Target = "auto",
    [switch]$UpdatePassword
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
function Ok($msg)   { Write-Host "  OK    $msg" -ForegroundColor Green }
function Bad($msg)  { Write-Host "  FAIL  $msg" -ForegroundColor Red }

# ---------- 0. Password from the root .env (kept in memory only) ----------
$rootEnv = Join-Path $root ".env"
$line = Select-String -Path $rootEnv -Pattern "^\s*P2P_DB_PASSWORD\s*=" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $line) { Bad "P2P_DB_PASSWORD is not in the root .env. Add it (any strong value) and run again."; exit 1 }
$p2pPassword = ($line.Line -split "=", 2)[1].Trim().Trim('"').Trim("'")
$line = $null
if (-not $p2pPassword) { Bad "P2P_DB_PASSWORD in the root .env is empty."; exit 1 }
# docker-compose.yml puts the password into DATABASE_URL as it is (like every other DB password),
# so URL characters would break the address inside the containers.
if ($p2pPassword -match '[@/:#?%\s]') {
    $p2pPassword = $null
    Bad "P2P_DB_PASSWORD contains one of  @ / : # ? %  or a space. Docker puts it into a URL unchanged."
    Write-Host "        Choose one with letters, digits and - _ . ~ only, then run:  .\scripts\setup_p2p.ps1 -UpdatePassword" -ForegroundColor Yellow
    exit 1
}

if ($Target -eq "auto") {
    $native = Get-Service -Name "postgresql*" -ErrorAction SilentlyContinue | Where-Object Status -eq "Running"
    $Target = if ($native) { "native" } else { "docker" }
}
Write-Host "`nP2P setup on $Target PostgreSQL" -ForegroundColor Cyan

# Idempotent SQL. psql variables (:'p2p_pw') quote the value safely; \getenv reads it from the environment.
$sql = @'
\getenv p2p_pw P2P_DB_PASSWORD
SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ff_p2p') AS role_exists \gset
\if :role_exists
\if :update_pw
ALTER ROLE ff_p2p PASSWORD :'p2p_pw';
\echo '  OK    role ff_p2p: already exists, password updated (-UpdatePassword)'
\else
\echo '  OK    role ff_p2p: already exists, skipped'
\endif
\else
CREATE ROLE ff_p2p LOGIN PASSWORD :'p2p_pw';
\echo '  OK    role ff_p2p: created'
\endif
SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'ff_p2p_db') AS db_exists \gset
\if :db_exists
\echo '  OK    database ff_p2p_db: already exists, skipped'
\else
CREATE DATABASE ff_p2p_db OWNER ff_p2p;
\echo '  OK    database ff_p2p_db: created'
\endif
REVOKE CONNECT ON DATABASE ff_p2p_db FROM PUBLIC;
GRANT CONNECT ON DATABASE ff_p2p_db TO ff_p2p;
'@
$check = "SELECT current_user || ' can open ' || current_database();"
$updateFlag = "update_pw=$(if ($UpdatePassword) { 'true' } else { 'false' })"   # not a secret

$env:P2P_DB_PASSWORD = $p2pPassword
try {
    if ($Target -eq "native") {
        $psql = Get-ChildItem "C:\Program Files\PostgreSQL\*\bin\psql.exe" | Sort-Object FullName -Descending | Select-Object -First 1
        if (-not $psql) { Bad "psql.exe not found under C:\Program Files\PostgreSQL"; exit 1 }
        $super = Read-Host "PostgreSQL superuser (postgres) password" -AsSecureString
        $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
            [Runtime.InteropServices.Marshal]::SecureStringToBSTR($super))
        # 1. role + database
        $sql | & $psql.FullName -X -q -v ON_ERROR_STOP=1 -v $updateFlag -h 127.0.0.1 -U postgres -d postgres
        if ($LASTEXITCODE -ne 0) { Bad "creating role/database failed (see the message above)"; exit 1 }
        # 2. the password in .env really opens ff_p2p_db
        $env:PGPASSWORD = $p2pPassword
        $out = & $psql.FullName -X -tA -h 127.0.0.1 -U ff_p2p -d ff_p2p_db -c $check
    } else {
        . (Join-Path $PSScriptRoot "docker_common.ps1")
        if (-not (Test-DockerRunning)) { Bad "Docker Desktop is not running."; exit 1 }
        Compose up -d postgres
        for ($i = 0; $i -lt 30 -and (Get-ContainerHealth postgres) -ne "healthy"; $i++) { Start-Sleep 2 }
        # 1. role + database  (-e NAME without a value passes this process's variable, not on the command line)
        # (docker is called directly: a PowerShell function would not pass the piped SQL on)
        $sql | & $docker compose exec -T -e P2P_DB_PASSWORD postgres psql -X -q -v ON_ERROR_STOP=1 -v $updateFlag -U postgres -d postgres
        if ($LASTEXITCODE -ne 0) { Bad "creating role/database failed (see the message above)"; exit 1 }
        # 2. the password in .env really opens ff_p2p_db (over TCP, so the password is checked)
        $env:PGPASSWORD = $p2pPassword
        $out = & $docker compose exec -T -e PGPASSWORD postgres psql -X -tA -h 127.0.0.1 -U ff_p2p -d ff_p2p_db -c $check
    }
    if ($LASTEXITCODE -ne 0) {
        Bad "ff_p2p cannot log in with P2P_DB_PASSWORD. If the role already existed, its password is different."
        Write-Host "        Fix: .\scripts\setup_p2p.ps1 -Target $Target -UpdatePassword" -ForegroundColor Yellow
        exit 1
    }
    Ok $out
} finally {
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
    Remove-Item Env:P2P_DB_PASSWORD -ErrorAction SilentlyContinue
    $super = $null
}

# ---------- 3. services\p2p\.env (only DATABASE_URL; shared keys come from the root .env) ----------
$p2pEnv = Join-Path $root "services\p2p\.env"
if ($UpdatePassword -or -not (Test-Path $p2pEnv)) {
    $encoded = [uri]::EscapeDataString($p2pPassword)
    Set-Content -Path $p2pEnv -Encoding ascii -Value "DATABASE_URL=postgresql+asyncpg://ff_p2p:$encoded@127.0.0.1:5432/ff_p2p_db"
    Ok "services\p2p\.env written (database ff_p2p_db, user ff_p2p)"
} else { Ok "services\p2p\.env already exists, kept" }
$p2pPassword = $null; $encoded = $null

# ---------- 4. Migrations (same as the migrate container does in Docker) ----------
Push-Location (Join-Path $root "services\p2p")
try {
    & (Join-Path $root ".venv\Scripts\python.exe") -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { Bad "alembic upgrade head failed"; exit 1 }
    Ok "ff_p2p_db is at the latest migration"
} finally { Pop-Location }
Write-Host "`nP2P setup done. Tests: cd services\p2p; ..\..\.venv\Scripts\python.exe -m pytest -q" -ForegroundColor Green
