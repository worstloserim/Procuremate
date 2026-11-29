# Use (project folder se):   . .\scripts\ff.ps1
# Shuru ka "." zaroori hai: isse functions isi terminal mein aa jaate hain.

function Get-FFToken($email) {
    $s = Read-Host "Password ($email)" -AsSecureString
    $p = [System.Net.NetworkCredential]::new("", $s).Password
    $b = @{ email = $email; password = $p } | ConvertTo-Json
    (Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8001/auth/login -ContentType "application/json" -Body $b).access_token
}

function FF-Auth($token) { @{ Authorization = "Bearer $token" } }

"ProcureMate helpers ready: Get-FFToken, FF-Auth"