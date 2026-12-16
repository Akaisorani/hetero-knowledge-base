# Run after staging the Windows runtime. No model downloads or live service calls.
param([switch]$Tests)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$oldTarget = $env:CARGO_TARGET_DIR
$oldPath = $env:Path
Push-Location $projectRoot
try {
    . (Join-Path $PSScriptRoot 'enter-dev.ps1')
    $env:CARGO_TARGET_DIR = Join-Path $projectRoot 'target'
    cargo clippy --offline --locked --workspace -- -D warnings
    if ($LASTEXITCODE) { throw 'Workspace lint failed' }
    if ($Tests) {
        $env:Path = "$projectRoot\target\debug\deps;$projectRoot\target\debug;$env:Path"
        cargo test --offline --locked --workspace --no-fail-fast -- --test-threads=3
        if ($LASTEXITCODE) { throw 'Workspace tests failed' }
    }
    $env:CARGO_TARGET_DIR = Join-Path $projectRoot 'target/desktop'
    $manifest = Join-Path $projectRoot 'apps/desktop/Cargo.toml'
    cargo clippy --offline --locked --release --manifest-path $manifest -- -D warnings
    if ($LASTEXITCODE) { throw 'Desktop lint failed' }
    if ($Tests) {
        cargo test --offline --locked --release --manifest-path $manifest
        if ($LASTEXITCODE) { throw 'Desktop tests failed' }
    }
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    foreach ($file in Get-ChildItem -LiteralPath 'apps/desktop/ui' -File -Filter '*.js') {
        Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | node --input-type=module --check
        if ($LASTEXITCODE) { throw "Invalid JS module $($file.Name)" }
    }
    Write-Output 'PASS workspace and desktop checks'
} finally {
    $env:CARGO_TARGET_DIR = $oldTarget
    $env:Path = $oldPath
    Pop-Location
}
