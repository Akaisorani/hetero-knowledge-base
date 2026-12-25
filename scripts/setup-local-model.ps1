param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    New-Item -ItemType Directory -Path .tools/downloads,.tools/onnxruntime,.local/reports -Force | Out-Null
    $archive = Join-Path $projectRoot '.tools/downloads/onnxruntime-1.32.0-cp313-cp313-win_amd64.whl'
    $expected = 'c7f9aa98036ba2a47aa041a4a8c6d0a1f7bfe1bde44c131dcd15ce334f2f148d'
    if (-not (Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive).Hash -ne $expected) {
        & curl.exe --silent --show-error --fail --location --retry 3 --output $archive 'https://files.pythonhosted.org/packages/6f/ee/a776ccc71ba54de3739c20c7c815d9695c55db1d08e2b3c621452676c23f/onnxruntime-1.32.0-cp313-cp313-win_amd64.whl'
        if ($LASTEXITCODE -ne 0) { throw 'Official ONNX Runtime download failed' }
    }
    if ((Get-FileHash -LiteralPath $archive).Hash -ne $expected) { throw 'ONNX Runtime archive SHA256 mismatch' }
    $distribution = Join-Path $projectRoot '.tools/onnxruntime/onnxruntime-win-x64-1.32.0'
    # Only the CPU libraries and notices are needed, never the Python binding.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    New-Item -ItemType Directory -Force -Path "$distribution/lib" | Out-Null
    $wheel = [IO.Compression.ZipFile]::OpenRead($archive)
    try {
        foreach ($name in 'LICENSE','ThirdPartyNotices.txt','onnxruntime.dll','onnxruntime_providers_shared.dll') {
            $lib = $name.EndsWith('.dll')
            $entry = if ($lib) { "onnxruntime/capi/$name" } else { "onnxruntime/$name" }
            $target = if ($lib) { "$distribution/lib/$name" } else { "$distribution/$name" }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($wheel.GetEntry($entry), $target, $true)
        }
    } finally { $wheel.Dispose() }
    & (Join-Path $PSScriptRoot "setup-directml.ps1")
    & $Python (Join-Path $PSScriptRoot 'download-e5.py')
    if ($LASTEXITCODE -ne 0) { throw 'Pinned E5 model download/verification failed' }
    $model = Join-Path $projectRoot '.local/models/multilingual-e5-small'
    Copy-Item -LiteralPath resources/models/multilingual-e5-small.json -Destination (Join-Path $model 'manifest.json') -Force
    $modelLicense = Join-Path $model 'LICENSE'
    & curl.exe --silent --show-error --fail --location --retry 3 --output $modelLicense 'https://raw.githubusercontent.com/microsoft/unilm/master/LICENSE'
    if ($LASTEXITCODE -ne 0) { throw 'Model upstream license download failed' }
    foreach ($profile in @('debug','release')) {
        foreach ($suffix in @('', 'deps')) {
            $destination = Join-Path $projectRoot "target/$profile/$suffix"
            if (Test-Path -LiteralPath $destination) {
                Copy-Item -Path '.tools/onnxruntime/dml/*.dll' -Destination $destination -Force
                foreach ($name in @('onnxruntime.dll', 'onnxruntime_providers_shared.dll')) {
                    Copy-Item -LiteralPath (Join-Path $distribution "lib/$name") -Destination $destination -Force
                }
            }
        }
    }
    Get-FileHash -LiteralPath @((Join-Path $model 'model.onnx'), (Join-Path $model 'tokenizer.json'), $archive,
      (Join-Path $distribution 'lib/onnxruntime.dll')) -Algorithm SHA256 |
        Select-Object Path,Hash | ConvertTo-Json | Set-Content .local/reports/local-model-provenance.json -Encoding utf8
    Write-Host 'PASS: pinned E5 model, CPU and DirectML runtimes verified. Python is used only by this development bootstrap; kb.exe performs inference in-process without Python.'
} finally { Pop-Location }
