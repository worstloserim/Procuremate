# Fills an EMPTY Docker database with a first admin and the test policies.
# Run from the project folder, after .\scripts\docker_up.ps1:
#   .\scripts\docker_seed.ps1 -AdminEmail you@company.com
#   .\scripts\docker_seed.ps1 -AdminEmail you@company.com -PoliciesDir seed\policies -SkipAdmin
#
# 1. Creates the admin with the existing Identity command (python -m app.cli create-user) inside the
#    identity container, with roles finance_admin (users) + knowledge_admin (documents).
#    The password is asked INSIDE the container (hidden typing), never stored or printed.
# 2. Signs in as that admin (password asked again, hidden) and uploads every PDF/DOCX/MD/TXT file
#    in -PoliciesDir through POST /documents with roles "employee". README.md is skipped.
#    A document whose title already exists is skipped, so running the script twice is safe.
param(
    [Parameter(Mandatory = $true)][string]$AdminEmail,
    [string]$AdminName = "FinanceFlow Admin",
    [string]$PoliciesDir = "seed\policies",
    [string]$Roles = "employee",
    [switch]$SkipAdmin
)

. (Join-Path $PSScriptRoot "docker_common.ps1")
Add-Type -AssemblyName System.Net.Http

$identityUrl  = "http://127.0.0.1:8001"
$knowledgeUrl = "http://127.0.0.1:8002"

# ---------- 1. Admin user ----------
Write-Host "`n1. Admin user" -ForegroundColor Cyan
if ($SkipAdmin) { Ok "skipped (-SkipAdmin)" }
else {
    Write-Host "  Type the new admin password twice (input is hidden):"
    Compose exec identity python -m app.cli create-user --email $AdminEmail --name $AdminName `
        --role finance_admin --role knowledge_admin
    if ($LASTEXITCODE -ne 0) { Warn "admin not created (already there?). Continuing with sign-in." }
}

# ---------- 2. Sign in ----------
Write-Host "`n2. Sign in as $AdminEmail" -ForegroundColor Cyan
$secure = Read-Host "  Password for $AdminEmail (hidden)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $body = @{ email = $AdminEmail; password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } | ConvertTo-Json
    $tokens = Invoke-RestMethod "$identityUrl/auth/login" -Method Post -ContentType "application/json" -Body $body
} catch {
    Bad "sign-in failed (wrong password, or the admin lacks knowledge_admin)."
    exit 1
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    $body = $null
}
$auth = @{ Authorization = "Bearer $($tokens.access_token)" }
Ok "signed in"

# ---------- 3. Upload policies ----------
Write-Host "`n3. Policies from $PoliciesDir (roles: $Roles)" -ForegroundColor Cyan
$folder = Join-Path $root $PoliciesDir
if (-not (Test-Path $folder)) { Bad "folder not found: $folder"; exit 1 }
$files = Get-ChildItem $folder -File | Where-Object { $_.Extension -in ".pdf", ".docx", ".md", ".txt" -and $_.Name -ne "README.md" }
if ($files.Count -eq 0) { Warn "no PDF/DOCX/MD/TXT files in $folder"; exit 0 }

try { $existing = (Invoke-RestMethod "$knowledgeUrl/documents" -Headers $auth).documents | ForEach-Object title }
catch { Bad "cannot list documents (does $AdminEmail have knowledge_admin?)"; exit 1 }

$client = New-Object System.Net.Http.HttpClient
$client.DefaultRequestHeaders.Authorization = New-Object System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", $tokens.access_token)
$failed = 0
foreach ($file in $files) {
    # "travel-expense-policy.md" -> "Travel Expense Policy"
    $title = (Get-Culture).TextInfo.ToTitleCase(($file.BaseName -replace "[-_]+", " "))
    if ($existing -contains $title) { Ok "$title already there, skipped"; continue }

    $form = New-Object System.Net.Http.MultipartFormDataContent
    $bytes = New-Object System.Net.Http.ByteArrayContent(,[IO.File]::ReadAllBytes($file.FullName))
    $form.Add($bytes, "file", $file.Name)
    $form.Add((New-Object System.Net.Http.StringContent($title)), "title")
    $form.Add((New-Object System.Net.Http.StringContent($Roles)), "allowed_roles")
    $response = $client.PostAsync("$knowledgeUrl/documents", $form).Result
    if ($response.IsSuccessStatusCode) { Ok "$title uploaded (processing)" }
    else { Bad "$($title): HTTP $([int]$response.StatusCode) $($response.Content.ReadAsStringAsync().Result)"; $failed++ }
    $form.Dispose()
}
$client.Dispose()

# ---------- 4. Wait for processing (chunks + embeddings via Ollama on the host) ----------
Write-Host "`n4. Processing" -ForegroundColor Cyan
for ($i = 0; $i -lt 30; $i++) {
    $docs = (Invoke-RestMethod "$knowledgeUrl/documents" -Headers $auth).documents
    $pending = @($docs | Where-Object { $_.latest_version.status -eq "processing" })
    if ($pending.Count -eq 0) { break }
    Start-Sleep 2
}
foreach ($d in $docs) {
    $v = $d.latest_version
    if ($v.status -eq "ready") { Ok "$($d.title): ready, $($v.chunks) chunks, roles $($d.allowed_roles -join ',')" }
    else { Warn "$($d.title): $($v.status) $($v.error)"; if ($v.status -ne "processing") { $failed++ } }
}
$tokens = $null; $auth = $null
if ($failed -gt 0) { Write-Host "`nSome uploads failed (see above). Is Ollama running on the host?" -ForegroundColor Red; exit 1 }
Write-Host "`nSeed done. Sign in at the gateway (http://localhost or :8080) with $AdminEmail." -ForegroundColor Green
