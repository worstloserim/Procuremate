# Key NAMES of .env-style files. Values are never kept, returned or printed.
# Used by docker_up.ps1: every key in services\<name>\.env.docker.example must also be in
# services\<name>\.env.docker (24 Nov: IDENTITY_URL was missing for p2p and the partner check failed).
# Load with:  . (Join-Path $PSScriptRoot "env_keys.ps1")

function Get-EnvKeyNames([string]$path) {
    # "NAME=..." or "export NAME=..."; comment and blank lines are skipped. Only the name is taken.
    $names = @()
    foreach ($match in (Select-String -Path $path -Pattern '^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=' -Encoding utf8)) {
        $names += $match.Matches[0].Groups[1].Value
    }
    return $names
}

function Get-MissingEnvKeys([string]$example, [string]$target) {
    # Names that are in the example but not in the target, in the example's order.
    $have = @(Get-EnvKeyNames $target)
    return @(Get-EnvKeyNames $example | Where-Object { $have -notcontains $_ } | Select-Object -Unique)
}
