param([switch]$Release)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$profile = if ($Release) { 'release' } else { 'debug' }
$binary = Join-Path $projectRoot "target/$profile/kb.exe"
if (-not (Test-Path -LiteralPath $binary)) { throw "Build the CLI first: $binary" }
$package = Join-Path $projectRoot ('.local/packages/smoke-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $package -Force | Out-Null
Copy-Item -LiteralPath $binary -Destination (Join-Path $package 'kb.exe')
Copy-Item -LiteralPath (Join-Path $projectRoot "target/$profile/lbug_shared.dll") -Destination $package
foreach ($name in @('libssl-3-x64.dll', 'libcrypto-3-x64.dll')) {
    Copy-Item -LiteralPath (Join-Path $projectRoot ".tools/openssl/bin/$name") -Destination $package
}
Copy-Item -LiteralPath (Join-Path $projectRoot '.tools/openssl/licenses/LICENSE.txt') -Destination (Join-Path $package 'OpenSSL-LICENSE.txt')
foreach ($name in @('onnxruntime.dll', 'onnxruntime-dml.dll', 'DirectML.dll', 'onnxruntime_providers_shared.dll', 'pdfium.dll')) {
    $runtime = Join-Path $projectRoot "target/$profile/$name"
    if (Test-Path -LiteralPath $runtime) { Copy-Item -LiteralPath $runtime -Destination $package }
}
if (Test-Path -LiteralPath (Join-Path $projectRoot '.tools/onnxruntime/dml')) {
    Copy-Item -Path (Join-Path $projectRoot '.tools/onnxruntime/dml/*.txt') -Destination $package
}
$onnxDistribution = Join-Path $projectRoot '.tools/onnxruntime/onnxruntime-win-x64-1.22.0'
$pdfiumNotices = Join-Path $projectRoot '.tools/pdfium/licenses'
if (Test-Path -LiteralPath $pdfiumNotices) { Copy-Item -LiteralPath $pdfiumNotices -Destination (Join-Path $package 'PDFium-licenses') -Recurse }
$pdfiumLicense = Join-Path $projectRoot '.tools/pdfium/LICENSE'
if (Test-Path -LiteralPath $pdfiumLicense) { Copy-Item -LiteralPath $pdfiumLicense -Destination (Join-Path $package 'PDFium-LICENSE') }
foreach ($name in @('LICENSE', 'ThirdPartyNotices.txt')) {
    $notice = Join-Path $onnxDistribution $name
    if (Test-Path -LiteralPath $notice) { Copy-Item -LiteralPath $notice -Destination (Join-Path $package "ONNX-$name") }
}
$originalPath = $env:PATH
try {
    # This is a same-host probe, not proof of a clean-machine installation.
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    & (Join-Path $package 'kb.exe') smoke --data-dir (Join-Path $package 'runs') 2>&1 |
        Tee-Object -FilePath (Join-Path $package 'smoke.log')
    if ($LASTEXITCODE -ne 0) { throw "Packaged smoke failed: $package" }
} finally { $env:PATH = $originalPath }
Get-ChildItem -LiteralPath $package -File | Get-FileHash -Algorithm SHA256 |
    Select-Object Path, Hash | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $package 'hashes.json') -Encoding utf8
Write-Host "Packaged same-host probe passed: $package"
