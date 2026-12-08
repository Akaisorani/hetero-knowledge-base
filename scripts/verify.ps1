param([switch]$Locked)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'enter-dev.ps1')
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $lockArgs = @()
    if ($Locked) { $lockArgs = @('--locked') }
    & (Join-Path $PSScriptRoot 'build.ps1')
    & cargo fmt --all -- --check
    if ($LASTEXITCODE -ne 0) { throw 'Formatting check failed' }
    & cargo test --workspace @lockArgs
    if ($LASTEXITCODE -ne 0) { throw 'Workspace tests failed' }
    & cargo clippy --workspace --all-targets @lockArgs -- -D warnings
    if ($LASTEXITCODE -ne 0) { throw 'Clippy check failed' }
} finally { Pop-Location }
