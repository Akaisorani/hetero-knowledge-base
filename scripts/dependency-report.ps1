param([string]$OutputPath = '.local/reports/dependencies.json')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'enter-dev.ps1')
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $json = & cargo metadata --locked --format-version 1 --filter-platform x86_64-pc-windows-msvc
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read locked dependency metadata' }
    $metadata = $json | ConvertFrom-Json
    $resolvedIds = @{}
    foreach ($node in $metadata.resolve.nodes) { $resolvedIds[$node.id] = $true }
    $packages = @($metadata.packages | Where-Object { $resolvedIds.ContainsKey($_.id) } |
        Sort-Object name, version | Select-Object name, version, license, license_file, repository, source)
    $parent = Split-Path -Parent $OutputPath
    if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    [ordered]@{
        target = 'x86_64-pc-windows-msvc'
        lockfile_sha256 = (Get-FileHash -LiteralPath Cargo.lock -Algorithm SHA256).Hash
        scope = 'Cargo-resolved Windows graph including build/dev dependencies; native bundled licenses require separate review'
        packages = $packages
    } | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $OutputPath -Encoding utf8
    Write-Host "Recorded $($packages.Count) packages in $OutputPath"
} finally { Pop-Location }
