param([switch]$RequireBuildTools)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'enter-dev.ps1')
$missing = @()
foreach ($name in @('rustup', 'cargo', 'rustc', 'cl', 'cmake', 'protoc', 'openssl', 'python')) {
    $command = Get-Command $name -ErrorAction SilentlyContinue
    if ($command) {
        Write-Host "[FOUND] $name : $($command.Source)"
    } else {
        Write-Host "[MISSING] $name"
        $missing += $name
    }
}
if (Get-Command rustup -ErrorAction SilentlyContinue) {
    & rustup toolchain list
}
if ($RequireBuildTools -and $missing.Count -gt 0) {
    throw "Missing development tools: $($missing -join ', '). See docs/windows-development.md."
}
