# Quick check that the Docker setup works. Run after docker_up.ps1, from the project folder:
#   .\scripts\docker_smoke.ps1
# Checks: container health, each service on its own port, the nginx gateway (React app, /api routes,
# internal endpoints blocked), Redis, Ollama on the Windows host as seen from inside a container, and (full
# profile) Grafana /api/health and every Prometheus target up.
# Read-only: it creates nothing and needs no password.
. (Join-Path $PSScriptRoot "docker_common.ps1")
Add-Type -AssemblyName System.Net.Http

$client = New-Object System.Net.Http.HttpClient
$client.Timeout = [TimeSpan]::FromSeconds(10)
$script:failed = 0

function Get-Status([string]$method, [string]$url) {
    try {
        $request = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::new($method), $url)
        if ($method -eq "POST") { $request.Content = New-Object System.Net.Http.StringContent("{}", [Text.Encoding]::UTF8, "application/json") }
        $response = $client.SendAsync($request).Result
        return @{ code = [int]$response.StatusCode; body = $response.Content.ReadAsStringAsync().Result }
    } catch { return @{ code = 0; body = "" } }
}

function Expect([string]$label, [string]$method, [string]$url, [int[]]$codes) {
    $r = Get-Status $method $url
    if ($codes -contains $r.code) { Ok "$label -> $($r.code)" }
    else { Bad "$label -> $($r.code) (expected $($codes -join ' or '))"; $script:failed++ }
    return $r
}

if (-not (Test-DockerRunning)) { Bad "Docker Desktop is not running."; exit 1 }

# ---------- 1. Containers ----------
Write-Host "`n1. Containers" -ForegroundColor Cyan
$rows = Compose ps --all --format json | Where-Object { $_ -match "^\s*[\[{]" } | ForEach-Object { $_ | ConvertFrom-Json } | ForEach-Object { $_ }
if (-not $rows) { Bad "no ProcureMate containers. Start them: .\scripts\docker_up.ps1"; exit 1 }
foreach ($c in $rows) {
    if ($c.Service -in "migrate", "minio-init", "pg-monitor-init") {   # one-off containers: exit 0 is fine
        if ($c.State -eq "exited" -and $c.ExitCode -eq 0) { Ok "$($c.Service): finished" }
        else { Bad "$($c.Service): $($c.State) (exit $($c.ExitCode)). Logs: docker compose logs $($c.Service)"; $script:failed++ }
    } elseif ($c.State -ne "running") {
        Bad "$($c.Service): $($c.State)"; $script:failed++
    } elseif ($c.Health -and $c.Health -ne "healthy") {
        Bad "$($c.Service): $($c.Health)"; $script:failed++
    } else { Ok "$($c.Service): running $(if ($c.Health) { "($($c.Health))" })" }
}
# Workers must exist and be healthy (heartbeat younger than 2 x P2P_TIMER_INTERVAL_SECONDS)
foreach ($name in $workers) {
    $health = Get-ContainerHealth $name
    if ($health -eq "healthy") { Ok "$name is running and healthy (heartbeat fresh)" }
    else { Bad "$name is $health (expected healthy). Logs: docker compose logs $name"; $script:failed++ }
}

# ---------- 2. Services on their own ports ----------
Write-Host "`n2. Services (direct ports)" -ForegroundColor Cyan
foreach ($name in $services.Keys) {
    $port = $services[$name]
    Expect "$name /health/live" GET "http://127.0.0.1:$port/health/live" 200 | Out-Null
    $r = Get-Status GET "http://127.0.0.1:$port/health/ready"
    if ($r.code -eq 200) { Ok "$name /health/ready -> ready" }
    else { Warn "$name /health/ready -> $($r.code) $($r.body)" }
    Expect "$name /metrics (for Prometheus)" GET "http://127.0.0.1:$port/metrics" 200 | Out-Null
}

# ---------- 3. Gateway ----------
$published = (Compose port nginx 80 2>$null | Select-Object -First 1)
if (-not $published) { Bad "nginx has no published port"; exit 1 }
$gw = "http://" + ($published -replace "^0\.0\.0\.0", "127.0.0.1")
Write-Host "`n3. Gateway $gw" -ForegroundColor Cyan
$page = Expect "React app /" GET "$gw/" 200
if ($page.body -notmatch 'id="root"') { Bad "React app: index.html without the root element"; $script:failed++ }
Expect "React app deep link /anything (SPA fallback)" GET "$gw/some/page" 200 | Out-Null
foreach ($svc in "identity", "knowledge", "chat", "support", "p2p") {
    Expect "/api/$svc/health/ready" GET "$gw/api/$svc/health/ready" 200, 503 | Out-Null
}
Expect "/api/identity/.well-known/jwks.json" GET "$gw/api/identity/.well-known/jwks.json" 200 | Out-Null
Expect "/.well-known/jwks.json (direct path)"  GET "$gw/.well-known/jwks.json" 200 | Out-Null
Expect "/auth/login reaches identity (empty body)" POST "$gw/auth/login" 422 | Out-Null
Expect "/users/me needs a token" GET "$gw/users/me" 401 | Out-Null
Expect "/admin/users needs a token (identity)" GET "$gw/admin/users" 401 | Out-Null
Expect "/admin/retention-policies needs a token (chat)" GET "$gw/admin/retention-policies" 401 | Out-Null
Expect "/v1/conversations needs a token (chat)" GET "$gw/v1/conversations" 401 | Out-Null
Expect "/api/chat/v1/chat/stream needs a token" POST "$gw/api/chat/v1/chat/stream" 401 | Out-Null
Expect "/documents needs a token (knowledge)" GET "$gw/documents" 401 | Out-Null
Expect "/handoffs/queue needs a token (human_support)" GET "$gw/handoffs/queue" 401 | Out-Null
$p2pTitle = Get-Status GET "$gw/api/p2p/openapi.json"
if ($p2pTitle.code -eq 200 -and $p2pTitle.body -match '"title":\s*"p2p"') { Ok "/api/p2p/ reaches the p2p service" }
else { Bad "/api/p2p/openapi.json -> $($p2pTitle.code) (expected the p2p service)"; $script:failed++ }

Write-Host "`n4. Internal endpoints are blocked at the gateway" -ForegroundColor Cyan
foreach ($path in "/search", "/api/knowledge/search", "/api/knowledge//search",
                  "/citations/validate", "/api/knowledge/citations/validate") {
    Expect "POST $path" POST "$gw$path" 404 | Out-Null
}
foreach ($path in "/metrics", "/api/identity/metrics", "/api/knowledge/metrics", "/api/chat/metrics", "/api/support/metrics", "/api/p2p/metrics") {
    Expect "GET $path" GET "$gw$path" 404 | Out-Null
}
foreach ($path in "/handoffs", "/api/support/handoffs") { Expect "POST $path (Chat only)" POST "$gw$path" 404 | Out-Null }
$anyUser = [guid]::NewGuid()
foreach ($path in "/api/identity/internal/users/$anyUser/hierarchy", "/internal/users/$anyUser/hierarchy") {
    Expect "GET $path (services only)" GET "$gw$path" 404 | Out-Null
}
# P2.2 (owner decision B1): P2P's model call through Chat is service-to-service only
foreach ($path in "/api/chat/internal/llm/json", "/internal/llm/json") {
    Expect "POST $path (P2P only)" POST "$gw$path" 404 | Out-Null
}
Expect "old page /demo (removed 19 Nov)" GET "$gw/api/chat/demo" 404 | Out-Null
Expect "old page /agent (removed 19 Nov)" GET "$gw/agent" 404 | Out-Null

# ---------- 5. Redis and Ollama ----------
Write-Host "`n5. Redis and Ollama" -ForegroundColor Cyan
$pong = Compose exec -T redis redis-cli ping 2>$null
if ($pong -eq "PONG") { Ok "redis answers PONG" } else { Bad "redis does not answer"; $script:failed++ }

$probe = "import urllib.request,json; d=json.load(urllib.request.urlopen('http://host.docker.internal:11434/api/tags', timeout=5)); print(','.join(m['name'] for m in d.get('models', [])))"
$models = Compose exec -T knowledge python -c $probe 2>$null
if ($LASTEXITCODE -eq 0) {
    Ok "Ollama reachable from the knowledge container (models: $models)"
    if ($models -notmatch "nomic-embed-text") { Warn "nomic-embed-text is missing: run  ollama pull nomic-embed-text" }
} else {
    Bad "Ollama is NOT reachable from inside Docker (http://host.docker.internal:11434)"
    Write-Host "        Hint: Ollama listens only on 127.0.0.1 by default. Set a user environment variable" -ForegroundColor Yellow
    Write-Host "        OLLAMA_HOST=0.0.0.0 (Windows Settings > Environment Variables), quit Ollama from the" -ForegroundColor Yellow
    Write-Host "        tray and start it again, then run this check again." -ForegroundColor Yellow
    $script:failed++
}

# ---------- 6. Monitoring (full profile only; P4.2) ----------
# Reads no .env file and logs in nowhere (owner decision 29 Nov): Grafana's /api/health needs no login, Prometheus'
# targets API has none. The dashboards are checked by the owner after logging in to Grafana.
Write-Host "`n6. Monitoring (Prometheus and Grafana)" -ForegroundColor Cyan
$promPort = (Compose port prometheus 9090 2>$null | Select-Object -First 1)
$grafPort = (Compose port grafana 3000 2>$null | Select-Object -First 1)
if (-not $promPort -and -not $grafPort) {
    Write-Host "  monitoring skipped (core profile; start with  .\scripts\docker_up.ps1 -Profile full)" -ForegroundColor Yellow
} else {
    if ($grafPort) {
        $graf = "http://" + ($grafPort -replace "^0\.0\.0\.0", "127.0.0.1")
        $h = Expect "Grafana /api/health" GET "$graf/api/health" 200
        if ($h.body -match '"database":\s*"ok"') { Ok "Grafana database ok" }
        else { Bad "Grafana /api/health does not say database ok"; $script:failed++ }
    } else { Bad "grafana has no published port"; $script:failed++ }
    if ($promPort) {
        $prom = "http://" + ($promPort -replace "^0\.0\.0\.0", "127.0.0.1")
        $t = Expect "Prometheus /api/v1/targets" GET "$prom/api/v1/targets?state=active" 200
        try { $targets = ($t.body | ConvertFrom-Json).data.activeTargets } catch { $targets = @() }
        if (-not $targets) { Bad "Prometheus has no active targets"; $script:failed++ }
        # C1: the Redis and PostgreSQL exporters must be scraped too (full profile)
        $jobs = @($targets | ForEach-Object { $_.labels.job })
        foreach ($needed in @("postgres", "redis")) {
            if ($jobs -notcontains $needed) { Bad "Prometheus has no $needed target (exporter missing)"; $script:failed++ }
        }
        foreach ($target in $targets) {
            $job = $target.labels.job
            if ($target.health -eq "up") { Ok "Prometheus target $job is up" }
            else { Bad "Prometheus target $job is $($target.health): $($target.lastError)"; $script:failed++ }
        }
    } else { Bad "prometheus has no published port"; $script:failed++ }
}

$client.Dispose()
Write-Host ""
if ($script:failed -eq 0) { Write-Host "Smoke test passed." -ForegroundColor Green; exit 0 }
Write-Host "Smoke test: $($script:failed) check(s) failed (see above)." -ForegroundColor Red
exit 1
