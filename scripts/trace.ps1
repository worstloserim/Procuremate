# Use: .\scripts\trace.ps1 5cae9f2b   (POST /v1/chat ke jawab ka request_id)
param([Parameter(Mandatory = $true)][string]$RequestId)
$root = Split-Path -Parent $PSScriptRoot
$rows = foreach ($file in Get-ChildItem "$root\logs\*.log") {
    Get-Content $file.FullName |
        Where-Object { $_ -like '{*' -and $_ -like "*$RequestId*" } |
        ForEach-Object { $_ | ConvertFrom-Json }
}
if (-not $rows) { "Is ID ki koi line nahi mili."; return }
$skip = 'ts', 'level', 'service', 'request_id', 'event'
$rows | Sort-Object ts | ForEach-Object {
    $time = if ($_.ts -is [datetime]) { $_.ts.ToString("HH:mm:ss.fff") } else { ([string]$_.ts).Substring(11, 12) }
    $extra = ($_.PSObject.Properties | Where-Object { $_.Name -notin $skip -and $null -ne $_.Value } |
              ForEach-Object { "$($_.Name)=$($_.Value)" }) -join "  "
    "{0}  {1,-9} {2,-26} {3}" -f $time, $_.service, $_.event, $extra
}