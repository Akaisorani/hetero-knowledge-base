param([switch]$Preview,[switch]$Bundle, [switch]$Online, [switch]$Launch, [switch]$SkipEngineBuild, [switch]$Offline, [string]$DesktopTargetDirectory = 'target/desktop', [switch]$Release)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'enter-dev.ps1')
if ($Online -and !$Bundle) { throw '-Online selects a bundle. Also pass -Bundle.' }
Push-Location $root
$buildLock = $null
try {
    $engineTarget = Join-Path $root 'target'
    # Tauri temporarily patches and then restores the executable. Overlapping
    # bundles can silently restore an older frontend over a successful build.
    New-Item -ItemType Directory -Path $engineTarget -Force | Out-Null
    try {
        $buildLock = [IO.File]::Open((Join-Path $engineTarget 'desktop-build.lock'),
            [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch [IO.IOException] {
        throw 'Cannot lock desktop build. Wait for any running desktop build to finish before starting another.'
    }
    if (!(Test-Path -LiteralPath '.tools/onnxruntime/dml/DirectML.dll') -or
        !(Test-Path -LiteralPath '.tools/onnxruntime/dml/onnxruntime-dml.dll')) {
        & (Join-Path $PSScriptRoot 'setup-directml.ps1') -Offline:$Offline
    }
    if (-not $SkipEngineBuild) {
        & (Join-Path $PSScriptRoot 'build.ps1') -TargetDirectory $engineTarget -Offline:$Offline -Release:$Release -ExecutablesOnly:$Release
    }
    $profile = if ($Release) { 'release' } else { 'debug' }
    $engineRuntime = Join-Path $engineTarget $profile
    $desktop = Join-Path $root 'apps/desktop'
    if (-not [IO.Path]::IsPathRooted($DesktopTargetDirectory)) { $DesktopTargetDirectory = Join-Path $root $DesktopTargetDirectory }
    $target = [IO.Path]::GetFullPath($DesktopTargetDirectory)
    $developmentRuntime = Join-Path $target "$profile/runtime"
    $bundleRuntime = Join-Path $desktop 'runtime'
    New-Item -ItemType Directory -Path $developmentRuntime,$bundleRuntime -Force | Out-Null
    $runtimeFiles = @('kb.exe', 'kb-agent-bridge.exe', 'kb-center.exe', 'lbug_shared.dll', 'libssl-3-x64.dll', 'libcrypto-3-x64.dll',
        'onnxruntime.dll', 'onnxruntime-dml.dll', 'DirectML.dll', 'onnxruntime_providers_shared.dll', 'pdfium.dll')
    $runtimeSources = @{}
    foreach ($name in $runtimeFiles) {
        $path = Join-Path $engineRuntime $name
        if ($name -in 'onnxruntime-dml.dll','DirectML.dll') {
            $path = Join-Path '.tools/onnxruntime/dml' $name
        }
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing engine runtime file: $path" }
        $runtimeSources[$name] = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $path).Path)
        # A later cargo test/build stages runtime/ again, even outside a bundle.
        # Keep its release inputs aligned with the tested development binary.
        if ($Bundle -or $Release) { Copy-Item -LiteralPath $path -Destination $bundleRuntime -Force }
    }
    # Optional local OCR assets. Only stage three checksum-verified files.
    # Ordinary builds never download weights.
    $formulaSource = Join-Path $engineRuntime 'formula'
    function Copy-FormulaAssets([string]$runtime) {
        if (!$Online -and (Test-Path -LiteralPath $formulaSource -PathType Container)) {
            & python (Join-Path $PSScriptRoot 'setup-formula-model.py') (Join-Path $runtime 'formula') --source $formulaSource
            if ($LASTEXITCODE -ne 0) { throw 'Failed to verify formula recognition assets.' }
        }
    }
    if ($Bundle) { Copy-FormulaAssets $bundleRuntime }
    $cloud = Join-Path $root 'target/cloud-helper/kb-storage'
    function Copy-KnowledgeStorageRuntime([string]$runtime) {
        $cloudDest = Join-Path $runtime 'cloud'
        New-Item -ItemType Directory -Force -Path $cloudDest | Out-Null
        Get-ChildItem -LiteralPath $cloud | Copy-Item -Destination $cloudDest -Recurse -Force
        Copy-Item -LiteralPath (Join-Path $root 'target/cloud-helper/notices') -Destination $cloudDest -Recurse -Force
    }
    $hasCloud = Test-Path -LiteralPath (Join-Path $cloud 'kb-storage.exe')
    if ($Bundle -and !$hasCloud) { throw 'Build the storage helper first using scripts/pack-cloud-helper.py (see docs/object-storage.md).' }
    if ($hasCloud -and ($Bundle -or $Release)) { Copy-KnowledgeStorageRuntime $bundleRuntime }
    # Both variants and standalone Agents share the connection helper.
    $link = Join-Path $root 'target/link-helper/kb-link'
    $linkReady = (Test-Path -LiteralPath (Join-Path $link 'kb-link.exe')) -and
        (Test-Path -LiteralPath (Join-Path $link 'kb-transport.exe'))
    if ($Bundle -and !$linkReady) { throw 'Run scripts/pack-link-helper.py before bundling.' }
    function Copy-KnowledgeLinkRuntime([string]$runtime) {
        $linkDest = Join-Path $runtime 'link'
        New-Item -ItemType Directory -Force -Path $linkDest | Out-Null
        Get-ChildItem -LiteralPath $link | Copy-Item -Destination $linkDest -Recurse -Force
    }
    if ($linkReady -and ($Bundle -or $Release)) { Copy-KnowledgeLinkRuntime $bundleRuntime }
    # Keep the DSH plugin archive beside the runtime so the GUI can reveal it.
    $dshArchive = Join-Path $root '.local/releases/dsh-heterokb-1.3.3.tgz'
    $pluginInput = Get-ChildItem -LiteralPath "$root/integrations/dsh" -File
    if (!(Test-Path -LiteralPath $dshArchive -PathType Leaf) -or
        ($pluginInput | Where-Object { $_.LastWriteTimeUtc -gt (Get-Item -LiteralPath $dshArchive).LastWriteTimeUtc })) {
        $dshDist = Split-Path -Parent $dshArchive
        New-Item -ItemType Directory -Path $dshDist -Force | Out-Null
        if (Get-Command npm -ErrorAction SilentlyContinue) {
            & npm pack "$root/integrations/dsh" --ignore-scripts --pack-destination $dshDist
        } else {
            # This package has no generated files or install scripts. Keep the npm package/ layout.
            & python -B -c @'
import json, pathlib, sys, tarfile
src, dest = map(pathlib.Path, sys.argv[1:])
manifest = json.loads((src / 'package.json').read_text(encoding='utf8'))
if dest.name != manifest['name'] + '-' + manifest['version'] + '.tgz' or manifest.get('scripts'):
    raise ValueError('Check DSH package version and build scripts')
tmp = dest.with_suffix('.tgz.tmp')
with tarfile.open(tmp, 'w:gz') as archive:
    for name in ['package.json', *manifest['files']]:
        path = src / name
        if path.name != name or not path.is_file() or path.is_symlink():
            raise ValueError('Expected a regular plugin file')
        archive.add(path, arcname='package/' + name)
tmp.replace(dest)
'@ "$root/integrations/dsh" $dshArchive
        }
        if ($LASTEXITCODE -ne 0) { throw 'Unable to package the bundled DSH plugin' }
    }
    # Only ship the current plugin. Keep earlier generated archives outside all runtime folders.
    function Move-PreviousDshPackages([string]$runtime) {
        $current = Split-Path -Leaf $dshArchive
        $old = Get-ChildItem -LiteralPath $runtime -File -Filter 'dsh-heterokb-*.tgz' |
            Where-Object { $_.Name -ne $current -and $_.Name -match '^dsh-heterokb-\d+\.\d+\.\d+\.tgz$' }
        foreach ($package in $old) {
            $staging = Join-Path $target 'previous-plugin-builds'
            New-Item -ItemType Directory -Path $staging -Force | Out-Null
            $file = (Get-FileHash -LiteralPath $package.FullName).Hash + '-' + $package.Name
            Move-Item -LiteralPath $package.FullName -Destination (Join-Path $staging $file) -Force
        }
    }
    Move-PreviousDshPackages $developmentRuntime
    Move-PreviousDshPackages $bundleRuntime
    if ($Bundle) { Copy-Item -LiteralPath $dshArchive -Destination $bundleRuntime -Force }
    # The Rust CLI and the native engine DLLs use the release CRT.
    $crt = Join-Path $env:VCToolsRedistDir 'x64/Microsoft.VC143.CRT'
    foreach ($name in 'msvcp140.dll','msvcp140_1.dll','vcruntime140.dll','vcruntime140_1.dll') {
        $path = Join-Path $crt $name
        if ($Bundle) { Copy-Item -LiteralPath $path -Destination $bundleRuntime -Force }
    }
    if ($Bundle -or $Release) {
        $noticesRuntime = if ($Bundle) { $bundleRuntime } else { $developmentRuntime }
        $notices = Join-Path $noticesRuntime 'notices'
        New-Item -ItemType Directory -Path $notices -Force | Out-Null
        Copy-Item -LiteralPath 'resources/models/multilingual-e5-small.LICENSE' -Destination (Join-Path $notices 'E5-LICENSE.txt') -Force
        if ($Bundle -and !$Online) {
            $modelDest = Join-Path $bundleRuntime 'model'
            New-Item -ItemType Directory -Path $modelDest -Force | Out-Null
            $modelDirectory = Join-Path $root '.local/models/multilingual-e5-small'
            $modelMetadata = Get-Content -LiteralPath 'resources/models/multilingual-e5-small.json' -Raw | ConvertFrom-Json
            foreach ($asset in @(
                @{ name = 'model.onnx'; hash = $modelMetadata.model_sha256 },
                @{ name = 'tokenizer.json'; hash = $modelMetadata.tokenizer_sha256 }
            )) {
                $path = Join-Path $modelDirectory $asset.name
                if ((Get-FileHash -LiteralPath $path).Hash -ne $asset.hash) { throw "Model checksum mismatch: $path" }
            }
            foreach ($name in 'model.onnx','tokenizer.json','LICENSE','manifest.json') {
                Copy-Item -LiteralPath (Join-Path $modelDirectory $name) -Destination $modelDest -Force
            }
        }
        Copy-Item -LiteralPath '.tools/openssl/licenses/LICENSE.txt' -Destination (Join-Path $notices 'OpenSSL-LICENSE.txt') -Force
        Copy-Item -LiteralPath '.tools/pdfium/LICENSE' -Destination (Join-Path $notices 'PDFium-LICENSE.txt') -Force
        $pdfiumNotices = Join-Path $notices 'PDFium'
        New-Item -ItemType Directory -Path $pdfiumNotices -Force | Out-Null
        Get-ChildItem -LiteralPath '.tools/pdfium/licenses' -File |
            ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $pdfiumNotices -Force }
        Copy-Item -Path '.tools/onnxruntime/dml/*.txt' -Destination $notices -Force
        foreach ($name in 'LICENSE','ThirdPartyNotices.txt') {
            Copy-Item -LiteralPath ".tools/onnxruntime/onnxruntime-win-x64-1.32.0/$name" -Destination (Join-Path $notices "ONNX-$name") -Force
        }
        Copy-Item -LiteralPath 'resources/licenses/ladybug-0.21.2.LICENSE' -Destination (Join-Path $notices 'Ladybug-LICENSE.txt') -Force
        $cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $env:USERPROFILE '.cargo' }
        $ladybugVendor = Get-ChildItem -Path (Join-Path $cargoHome 'registry/src/*/lbug-0.21.2/lbug-src/third_party') -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($ladybugVendor) {
            $ladybugNotices = Join-Path $notices 'Ladybug'
            Get-ChildItem -LiteralPath $ladybugVendor.FullName -File -Recurse |
                Where-Object { $_.Name -match '(?i)(^LICENSE|\.license\.|^COPYING|^NOTICE)' } |
                ForEach-Object {
                    $relative = $_.FullName.Substring($ladybugVendor.FullName.Length + 1)
                    $noticePath = Join-Path $ladybugNotices $relative
                    New-Item -ItemType Directory -Path (Split-Path -Parent $noticePath) -Force | Out-Null
                    Copy-Item -LiteralPath $_.FullName -Destination $noticePath -Force
                }
        }
    }
    Push-Location $desktop
    $savedTarget = $env:CARGO_TARGET_DIR
    try {
        $env:CARGO_TARGET_DIR = $target
        $buildArgs = @('build', '--locked')
        if ($Offline) { $buildArgs += '--offline' }
        if ($Release) { $buildArgs += '--release' }
        & cargo @buildArgs
        if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
        Copy-Item -LiteralPath $dshArchive -Destination $developmentRuntime -Force
        # tauri-build copies its declared resources while building. Stage the current
        # CLI afterwards so a retained bundle cannot replace the development worker.
        Copy-FormulaAssets $developmentRuntime
        if ($hasCloud) { Copy-KnowledgeStorageRuntime $developmentRuntime }
        if ($linkReady) { Copy-KnowledgeLinkRuntime $developmentRuntime }
        foreach ($name in $runtimeFiles) {
            Copy-Item -LiteralPath $runtimeSources[$name] -Destination $developmentRuntime -Force
        }
        foreach ($name in 'msvcp140.dll','msvcp140_1.dll','vcruntime140.dll','vcruntime140_1.dll') {
            Copy-Item -LiteralPath (Join-Path $crt $name) -Destination $developmentRuntime -Force
        }
        if ($Bundle) {
            $version = '2.12.6'
            $cliRoot = Join-Path $root '.tools/tauri-cli'
            $packages = [ordered]@{
                'cli' = 'FDC39E420AAAF0F0433CE0CE8E34F4607B38AB12821DC40C58C8819B8ACB33724DAFD99913E3C734A38AE3302484852D60C34BFF47F0796E3C54DBF30F501BA8'
                'cli-win32-x64-msvc' = '8A89FB0A16E3DB544EC4C4698D0EC6F2BCF9B0839A23B228050BA6D68AB9B25D55E73196C9CFE86270AB42156A3B64F12BF9410D6C6DEB8F01CCB8B4D926375E'
            }
            foreach ($name in $packages.Keys) {
                $dir = Join-Path $cliRoot "node_modules/@tauri-apps/$name"
                $archive = Join-Path $cliRoot "$name.tgz"
                New-Item -ItemType Directory -Path $dir -Force | Out-Null
                if (-not (Test-Path -LiteralPath $archive)) {
                    if ($Offline) { throw "Bundle tool archive is missing: $archive" }
                    & curl.exe -fsSL --retry 2 -o $archive "https://registry.npmjs.org/@tauri-apps/$name/-/$name-$version.tgz"
                    if ($LASTEXITCODE -ne 0) { throw "Download failed: $name" }
                }
                if ((Get-FileHash -LiteralPath $archive -Algorithm SHA512).Hash -ne $packages[$name]) {
                    throw "Bundle tool checksum mismatch: $archive"
                }
                & tar.exe -xzf $archive --strip-components 1 -C $dir
                if ($LASTEXITCODE -ne 0) { throw "Could not extract $archive" }
            }
            $bundleArgs = @('bundle', '--bundles', 'nsis')
            if (!$Release) { $bundleArgs += '--debug' }
            # Both installers use a clean copy of the full federation helper. The
            # development runtime may contain obsolete files from previous builds.
            $stage = Join-Path $target ("runtime-bundle-" + [guid]::NewGuid().ToString('N'))
            New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null
            try {
                $exclude = @('link', 'cloud')
                if ($Online) { $exclude += 'model','formula' }
                Get-ChildItem -LiteralPath $bundleRuntime | Where-Object Name -NotIn $exclude | Copy-Item -Destination $stage -Recurse -Force
                Copy-KnowledgeLinkRuntime $stage
                Copy-KnowledgeStorageRuntime $stage
                $resource = $stage.Replace('\', '/') + '/'
                $settings = @{resources = @{'runtime/' = $null; $resource = 'runtime/'}}
                if ($Online) {
                    $settings.windows = @{webviewInstallMode = @{type = 'downloadBootstrapper'}; nsis = @{installerHooks = 'online-model.nsh'}}
                }
                $config = Join-Path $target 'bundle-runtime.json'
                @{bundle = $settings} | ConvertTo-Json -Depth 8 -Compress | Set-Content -LiteralPath $config -Encoding utf8
                $bundleArgs += @('--config', $config)
                & node (Join-Path $cliRoot 'node_modules/@tauri-apps/cli/tauri.js') @bundleArgs
                if ($LASTEXITCODE -ne 0) { throw 'NSIS packaging failed' }
            } finally {
                if ((Split-Path -Parent (Resolve-Path -LiteralPath $stage).Path) -eq $target.TrimEnd('\','/')) {
                    Remove-Item -LiteralPath $stage -Recurse -Force
                }
            }
            $packageVersion = (Get-Content -LiteralPath 'tauri.conf.json' -Raw | ConvertFrom-Json).version
            $nsis = Join-Path $target "$profile/bundle/nsis"
            $variant = if ($Online) { 'online' } else { 'offline' }
            if ($Preview) { $variant = "links-preview-$variant" }
            Move-Item -LiteralPath (Join-Path $nsis "Hetero Knowledge Base_${packageVersion}_x64-setup.exe") `
                -Destination (Join-Path $nsis "heterokb-windows-x64-${packageVersion}-${variant}-setup.exe") -Force
        }
    } finally {
        $env:CARGO_TARGET_DIR = $savedTarget
        Pop-Location
    }
    $exe = Join-Path $target "$profile/kb-desktop.exe"
    Write-Host "Desktop: $exe"
    if ($Launch) {
        $savedProject = $env:KB_DESKTOP_PROJECT
        try {
            $env:KB_DESKTOP_PROJECT = $root
            Start-Process -FilePath $exe -WorkingDirectory $root
        } finally { $env:KB_DESKTOP_PROJECT = $savedProject }
    }
} finally {
    if ($null -ne $buildLock) { $buildLock.Dispose() }
    Pop-Location
}
