$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    New-Item -ItemType Directory -Path .tools/downloads,.tools/pdfium,.local/reports -Force | Out-Null
    $archive = Join-Path $projectRoot '.tools/downloads/pdfium-win-x64-7881.tgz'
    $expected = '73cc0de638ac2095e7445bf56a38200a5b7c7ca0e9f4ba144598f2457377ac08'
    if (-not (Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive).Hash -ne $expected) {
        & curl.exe --silent --show-error --fail --location --retry 3 --output $archive 'https://github.com/bblanchon/pdfium-binaries/releases/download/chromium/7881/pdfium-win-x64.tgz'
        if ($LASTEXITCODE -ne 0) { throw 'PDFium download failed' }
    }
    if ((Get-FileHash -LiteralPath $archive).Hash -ne $expected) { throw 'PDFium archive SHA256 mismatch' }
    & tar.exe -xzf $archive -C .tools/pdfium
    if ($LASTEXITCODE -ne 0) { throw 'PDFium extraction failed' }
    # Distribution args.gn fixes standalone CPU parsing with V8/XFA disabled.
    foreach ($profile in @('debug','release')) {
        foreach ($suffix in @('', 'deps')) {
            $destination = Join-Path $projectRoot "target/$profile/$suffix"
            if (Test-Path -LiteralPath $destination) {
                Copy-Item -LiteralPath .tools/pdfium/bin/pdfium.dll -Destination $destination -Force
            }
        }
    }
    @($archive, (Join-Path $projectRoot '.tools/pdfium/bin/pdfium.dll')) | Get-FileHash -Algorithm SHA256 |
        Select-Object Path,Hash | ConvertTo-Json | Set-Content .local/reports/pdfium-provenance.json -Encoding utf8
    Write-Host 'PASS: PDFium chromium/7881 verified and staged. Notices are in .tools/pdfium/licenses.'
} finally { Pop-Location }
