param([switch]$Offline)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $root '.tools/onnxruntime/dml'
New-Item -ItemType Directory -Path $dest,(Join-Path $root '.tools/downloads') -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
function Install-PinnedRuntimeFiles($id,$version,$file,$hash,$entries) {
    $archive = Join-Path $root ".tools/downloads/$file.nupkg"
    if (!(Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive).Hash -ne $hash) {
        if ($Offline) { throw "Missing or invalid $file. Run scripts/setup-directml.ps1 online." }
        & curl.exe --silent --show-error --fail --location --retry 3 --output $archive "https://api.nuget.org/v3-flatcontainer/$id/$version/$id.$version.nupkg"
        if ($LASTEXITCODE) { throw "Could not fetch $id" }
    }
    if ((Get-FileHash -LiteralPath $archive).Hash -ne $hash) { throw "Invalid SHA256 for $id" }
    $zip = [IO.Compression.ZipFile]::OpenRead($archive)
    try {
        foreach ($entry in $entries.GetEnumerator()) {
            [IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry($entry.Key),(Join-Path $dest $entry.Value),$true)
        }
    } finally { $zip.Dispose() }
}
Install-PinnedRuntimeFiles 'microsoft.ml.onnxruntime.directml' '1.22.0' 'ort-dml-1.22.0' '29F9872D786236B79AA83F94482F3A17C14297E4833768D6D0ED4883EE732E60' @{
    'runtimes/win-x64/native/onnxruntime.dll'='onnxruntime-dml.dll'
    'LICENSE'='ORT-DML-LICENSE.txt'
    'ThirdPartyNotices.txt'='ORT-DML-ThirdPartyNotices.txt'
}
Install-PinnedRuntimeFiles 'microsoft.ai.directml' '1.15.4' 'directml-1.15.4' '4E7CB7DDCE8CF837A7A75DC029209B520CA0101470FCDF275C1F49736A3615B9' @{
    'bin/x64-win/DirectML.dll'='DirectML.dll'
    'LICENSE.txt'='DirectML-LICENSE.txt'
    'LICENSE-CODE.txt'='DirectML-LICENSE-CODE.txt'
    'ThirdPartyNotices.txt'='DirectML-ThirdPartyNotices.txt'
}
