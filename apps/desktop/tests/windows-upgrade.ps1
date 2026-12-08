param(
    [Parameter(Mandatory=$true)][string]$PreviousInstaller,
    [Parameter(Mandatory=$true)][string]$CurrentInstaller,
    [string]$OfflineInstaller
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../../..')).Path
$previous = (Resolve-Path -LiteralPath $PreviousInstaller).Path
$current = (Resolve-Path -LiteralPath $CurrentInstaller).Path
$offline = if ($OfflineInstaller) { (Resolve-Path -LiteralPath $OfflineInstaller).Path }
$version = (Get-Content -LiteralPath (Join-Path $repo 'apps/desktop/tauri.conf.json') -Raw | ConvertFrom-Json).version
$scratch = (New-Item -ItemType Directory -Path (Join-Path $repo ('.local/desktop-upgrade-' + [guid]::NewGuid().ToString('N')))).FullName
$install = Join-Path $scratch 'package'
[IO.File]::WriteAllText((Join-Path $scratch '.desktop-upgrade-test'), 'hetero-kb-upgrade')
$registered = Get-ItemProperty -Path @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
) -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq 'Hetero Knowledge Base' }
if ($registered) { throw 'An installation is already registered. Run this test under a separate test account.' }
$rememberedSubkey = 'Software\heterokb\Hetero Knowledge Base'
$priorLocation = (Get-Item -LiteralPath "HKCU:\$rememberedSubkey" -ErrorAction SilentlyContinue)?.GetValue('')

function Restore-RememberedInstallLocation {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($rememberedSubkey, $true)
    if (!$key) { return }
    try {
        $location = [string]$key.GetValue('')
        if (!$location.StartsWith($scratch + '\', [StringComparison]::OrdinalIgnoreCase)) { return }
        if ($null -eq $priorLocation) { $key.DeleteValue('', $false) }
        else { $key.SetValue('', $priorLocation, [Microsoft.Win32.RegistryValueKind]::String) }
    } finally { $key.Dispose() }
}

function Install-TestBuild([string]$file, [string]$mode = '/S') {
    $process = Start-Process -FilePath $file -ArgumentList @($mode, '/NS', "/D=$install") -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode) { throw "Installer returned $($process.ExitCode)" }
    $exe = (Resolve-Path -LiteralPath (Join-Path $install 'kb-desktop.exe')).Path
    if ((Split-Path -LiteralPath $exe) -ne $install) { throw 'Unexpected executable destination' }
    $env:KB_DESKTOP_EXE = $exe
}
function Run-WindowCheck([string]$mode) {
    & node (Join-Path $PSScriptRoot 'first-library.cjs') $mode
    if ($LASTEXITCODE) { throw "Window check failed ($mode)" }
}
function Remove-TestBuild {
    $uninstaller = Join-Path $install 'uninstall.exe'
    if (!(Test-Path -LiteralPath $uninstaller -PathType Leaf)) { return }
    $resolved = (Resolve-Path -LiteralPath $uninstaller).Path
    if ((Split-Path -LiteralPath $resolved) -ne $install -or (Split-Path -LiteralPath $install) -ne $scratch) {
        throw 'Refusing to uninstall outside this test directory'
    }
    $removed = Start-Process -FilePath $resolved -ArgumentList '/S' -WindowStyle Hidden -Wait -PassThru
    if ($removed.ExitCode) { throw "Uninstaller returned $($removed.ExitCode)" }
    if (Test-Path -LiteralPath (Join-Path $install 'kb-desktop.exe')) { throw 'Installed application remains after uninstall' }
}
$oldExe = $env:KB_DESKTOP_EXE
$oldScratch = $env:KB_GUI_UPGRADE_DIR
$oldVersion = $env:KB_GUI_EXPECT_VERSION
$oldAppData = $env:LOCALAPPDATA
$oldModelOrigin = $env:HETEROKB_E5_TEST_ORIGIN
Push-Location $repo
try {
    $env:KB_GUI_UPGRADE_DIR = $scratch
    if ($offline) {
        $env:LOCALAPPDATA = (New-Item -ItemType Directory -Path (Join-Path $scratch 'legacy-appdata')).FullName
        $env:HETEROKB_E5_TEST_ORIGIN = 'http://127.0.0.1:9'
    }
    Install-TestBuild $previous
    Run-WindowCheck '--upgrade-prepare'
    $source = Join-Path $scratch '项目 甲/upgrade.txt'
    $before = (Get-FileHash -LiteralPath $source).Hash
    if ($offline) { Install-TestBuild $current '/P' } else { Install-TestBuild $current }
    $env:KB_GUI_EXPECT_VERSION = "V$version"
    $installedWorker = Join-Path $install 'runtime/kb.exe'
    $workerVersion = (& $installedWorker --version).Trim()
    if ($LASTEXITCODE -or $workerVersion -ne "kb $version") { throw "Unexpected installed CLI version: $workerVersion" }
    $workerHash = (Get-FileHash -LiteralPath $installedWorker).Hash
    if ($workerHash -ne (Get-FileHash -LiteralPath (Join-Path $repo 'apps/desktop/runtime/kb.exe')).Hash) { throw 'Installed worker differs from the packaged runtime' }
    if ($offline) {
        if (Test-Path -LiteralPath (Join-Path $install 'runtime/model/model.onnx')) { throw 'Online install left the old model in the install directory' }
        $legacy = Join-Path $env:LOCALAPPDATA 'com.heterokb.desktop/models/legacy-e5-614241f6'
        $knownModel = Get-Content -LiteralPath (Join-Path $repo 'resources/models/multilingual-e5-small.json') -Raw | ConvertFrom-Json
        if ((Get-FileHash -LiteralPath (Join-Path $legacy 'model.onnx')).Hash -ne $knownModel.model_sha256 -or
            (Get-FileHash -LiteralPath (Join-Path $legacy 'tokenizer.json')).Hash -ne $knownModel.tokenizer_sha256) { throw 'Migrated E5 files differ from the original model' }
    }
    Run-WindowCheck '--upgrade-check'
    Remove-TestBuild
    if (!(Test-Path -LiteralPath (Join-Path $scratch 'workspace/catalog.db'))) { throw 'Uninstall removed the upgraded workspace' }
    if ((Get-FileHash -LiteralPath $source).Hash -ne $before) { throw 'Uninstall changed the source' }
    if ($offline) {
        $env:HETEROKB_E5_TEST_ORIGIN = $null
        $env:LOCALAPPDATA = (New-Item -ItemType Directory -Path (Join-Path $scratch 'fresh-online-appdata')).FullName
        $install = Join-Path $scratch 'online-first'
        Install-TestBuild $current
        Run-WindowCheck '--online-first'
        Remove-TestBuild
        $env:LOCALAPPDATA = (New-Item -ItemType Directory -Path (Join-Path $scratch 'fresh-offline-appdata')).FullName
    }
    $install = Join-Path $scratch 'standalone'
    if ($offline) { Install-TestBuild $offline } else { Install-TestBuild $current }
    Run-WindowCheck '--remote-only'
    Run-WindowCheck '--related-only'
    Run-WindowCheck '--plan-metrics'
    Run-WindowCheck ''
    if ((Get-FileHash -LiteralPath $source).Hash -ne $before) { throw 'Upgrade changed the source' }
} finally {
    try { Remove-TestBuild }
    finally {
        Restore-RememberedInstallLocation
        $env:KB_DESKTOP_EXE = $oldExe
        $env:KB_GUI_UPGRADE_DIR = $oldScratch
        $env:KB_GUI_EXPECT_VERSION = $oldVersion
        $env:LOCALAPPDATA = $oldAppData
        $env:HETEROKB_E5_TEST_ORIGIN = $oldModelOrigin
        Pop-Location
    }
}
if (Test-Path -LiteralPath (Join-Path $install 'kb-desktop.exe')) { throw 'Installed application remains after uninstall' }
if (!(Test-Path -LiteralPath (Join-Path $scratch 'workspace/catalog.db'))) { throw 'Uninstall removed the test workspace' }
if ((Get-FileHash -LiteralPath $source).Hash -ne $before) { throw 'Uninstall changed the source' }
$outcome = [ordered]@{
    status = 'PASS'; os = [Environment]::OSVersion.VersionString; environment = 'Windows development machine, temporary installation and WebView profile'
    previous = (Get-FileHash -LiteralPath $previous).Hash; current = (Get-FileHash -LiteralPath $current).Hash
    workspace = (Join-Path $scratch 'workspace'); source_sha256 = $before
    settings_preserved = $true; previous_citation_verified = $true; installed_cli = $workerVersion; installed_cli_sha256 = $workerHash
    model_dimensions = 384; installed_external_network_proxy_unavailable = $true
    verified_fresh_install = $true; verified_upgrade = $true; verified_uninstall_data_retention = $true
    verified_online_upgrade_without_model_network = [bool]$offline; verified_online_first_index_download = [bool]$offline
}
$versionTag = $version.Replace('.', '')
$outcome | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $repo ".local/reports/v$versionTag-windows-upgrade.json") -Encoding utf8
$outcome
