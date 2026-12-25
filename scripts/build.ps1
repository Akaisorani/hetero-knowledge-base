param([switch]$Release, [switch]$Offline, [string]$TargetDirectory = '', [switch]$ExecutablesOnly)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'enter-dev.ps1')
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    $buildArgs = @('build', '--locked', '--message-format=json-render-diagnostics')
    if ($ExecutablesOnly) { $buildArgs += @('-p', 'kb-cli', '-p', 'kb-agent-bridge') }
    else { $buildArgs += @('--workspace', '--exclude', 'kb-center', '--exclude', 'kb-transport', '--tests') }
    if (-not $TargetDirectory) {
        $TargetDirectory = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { 'target' }
    }
    if (-not [System.IO.Path]::IsPathRooted($TargetDirectory)) {
        $TargetDirectory = Join-Path $projectRoot $TargetDirectory
    }
    $TargetDirectory = [System.IO.Path]::GetFullPath($TargetDirectory)
    $buildArgs += @('--target-dir', $TargetDirectory)
    if ($Release) { $buildArgs += '--release' }
    if ($Offline) { $buildArgs += '--offline' }
    # Keep the storage SDK's Cargo features out of the Lance/DataFusion build.
    $centerArgs = @('build', '--locked', '-p', 'kb-center', '-p', 'kb-transport', '--target-dir', $TargetDirectory)
    if ($Release) { $centerArgs += '--release' }
    if ($Offline) { $centerArgs += '--offline' }
    & cargo @centerArgs
    if ($LASTEXITCODE -ne 0) { throw 'Center or transport compilation failed' }
    $messages = & cargo @buildArgs
    if ($LASTEXITCODE -ne 0) { throw 'Workspace compilation failed' }
    $parsed = @($messages | ForEach-Object { $_ | ConvertFrom-Json })
    $native = $parsed | Where-Object {
        $_.reason -eq 'build-script-executed' -and $_.package_id -match '#lbug@'
    } | Select-Object -Last 1
    if (-not $native) { throw 'Cargo did not report the Ladybug build output directory' }
    $library = Join-Path $native.out_dir 'build/src/lbug_shared.dll'
    if (-not (Test-Path -LiteralPath $library)) { throw "Ladybug DLL not found: $library" }
    $profile = if ($Release) { 'release' } else { 'debug' }
    $destination = Join-Path $TargetDirectory $profile
    $runtimeFiles = @(
        $library,
        (Join-Path $projectRoot '.tools/openssl/bin/libssl-3-x64.dll'),
        (Join-Path $projectRoot '.tools/openssl/bin/libcrypto-3-x64.dll')
    )
    $onnxRuntime = Join-Path $projectRoot '.tools/onnxruntime/onnxruntime-win-x64-1.32.0/lib/onnxruntime.dll'
    $pdfiumRuntime = Join-Path $projectRoot '.tools/pdfium/bin/pdfium.dll'
    if (Test-Path -LiteralPath $pdfiumRuntime) { $runtimeFiles += $pdfiumRuntime }
    else { Write-Warning 'PDF parsing needs scripts/setup-pdfium.ps1.' }
    if (Test-Path -LiteralPath $onnxRuntime) {
        $runtimeFiles += $onnxRuntime
        foreach ($name in 'onnxruntime-dml.dll','DirectML.dll') {
            $gpu = Join-Path $projectRoot ".tools/onnxruntime/dml/$name"
            if (Test-Path -LiteralPath $gpu) { $runtimeFiles += $gpu }
        }
        $providers = Join-Path (Split-Path $onnxRuntime) 'onnxruntime_providers_shared.dll'
        if (Test-Path -LiteralPath $providers) { $runtimeFiles += $providers }
    } else { Write-Warning 'Local Embedding needs scripts/setup-local-model.ps1; test embedding remains available.' }
    foreach ($file in $runtimeFiles) {
        Copy-Item -LiteralPath $file -Destination $destination -Force
        Copy-Item -LiteralPath $file -Destination (Join-Path $destination 'deps') -Force
    }
    New-Item -ItemType Directory -Path .local/reports -Force | Out-Null
    Get-FileHash -LiteralPath ([string[]]$runtimeFiles) -Algorithm SHA256 | Select-Object Path, Hash |
        ConvertTo-Json | Set-Content -LiteralPath .local/reports/runtime-provenance.json -Encoding utf8
    Write-Host "Built $profile engine; native DLLs staged beside executables."
} finally { Pop-Location }
