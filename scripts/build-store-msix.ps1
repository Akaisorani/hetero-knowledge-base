[CmdletBinding(DefaultParameterSetName = 'Inline')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Inline')][string]$IdentityName,
    [Parameter(Mandatory, ParameterSetName = 'Inline')][string]$Publisher,
    [Parameter(Mandatory, ParameterSetName = 'Inline')][string]$PublisherDisplayName,
    [Parameter(Mandatory, ParameterSetName = 'File')][string]$IdentityFile,
    [Parameter(Mandatory)][string]$Output,
    [string]$DesktopDirectory = 'target/desktop/debug'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
function Resolve-ProjectPath([string]$Path) {
    if (-not [IO.Path]::IsPathRooted($Path)) { $Path = Join-Path $root $Path }
    [IO.Path]::GetFullPath($Path)
}
if ($PSCmdlet.ParameterSetName -eq 'File') {
    $config = Get-Content -LiteralPath (Resolve-ProjectPath $IdentityFile) -Raw -Encoding UTF8 | ConvertFrom-Json
    $IdentityName = $config.identityName
    $Publisher = $config.publisher
    $PublisherDisplayName = $config.publisherDisplayName
}
if ($IdentityName -notmatch '^[A-Za-z0-9.-]{3,50}$' -or [string]::IsNullOrWhiteSpace($Publisher) -or [string]::IsNullOrWhiteSpace($PublisherDisplayName)) {
    throw 'Provide the package name, publisher DN and publisher display name from Partner Center.'
}
$desktop = Resolve-ProjectPath $DesktopDirectory
$destination = Resolve-ProjectPath $Output
if ([IO.Path]::GetExtension($destination) -ne '.msix' -or (Test-Path -LiteralPath $destination)) {
    throw 'Choose a new .msix output file.'
}
$workerFiles = @('kb.exe', 'kb-agent-bridge.exe', 'dsh-heterokb-1.3.0.tgz', 'lbug_shared.dll',
    'onnxruntime.dll', 'onnxruntime-dml.dll', 'DirectML.dll', 'onnxruntime_providers_shared.dll', 'pdfium.dll', 'libssl-3-x64.dll',
    'libcrypto-3-x64.dll', 'msvcp140.dll', 'msvcp140_1.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')
$tools = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits/10/bin'
$makeAppx = Get-ChildItem -Path (Join-Path $tools '*/x64/makeappx.exe') -File |
    Sort-Object { [version]$_.Directory.Parent.Name } -Descending | Select-Object -First 1
if (!$makeAppx) { throw 'Install the Windows SDK to obtain MakeAppx.' }
$version = (Get-Content -LiteralPath (Join-Path $root 'apps/desktop/tauri.conf.json') -Raw | ConvertFrom-Json).version
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'A stable three-part app version is required.' }

$stage = Join-Path (Split-Path -Parent $destination) ([IO.Path]::GetFileNameWithoutExtension($destination) + '-msix-stage')
if (Test-Path -LiteralPath $stage) { throw 'Choose an output name with an unused staging directory.' }
$runtime = New-Item -Path (Join-Path $stage 'runtime') -ItemType Directory -Force
$assets = New-Item -Path (Join-Path $stage 'Assets') -ItemType Directory
Copy-Item -LiteralPath (Join-Path $desktop 'kb-desktop.exe') -Destination $stage
foreach ($name in $workerFiles) {
    Copy-Item -LiteralPath (Join-Path $desktop "runtime/$name") -Destination $runtime.FullName
}
Copy-Item -LiteralPath (Join-Path $desktop 'runtime/link') -Destination $runtime.FullName -Recurse
$notices = Join-Path $desktop 'runtime/notices'
if (Test-Path -LiteralPath $notices) {
    Copy-Item -LiteralPath $notices -Destination $runtime.FullName -Recurse
}
Add-Type -AssemblyName System.Drawing
$image = [Drawing.Image]::FromFile((Join-Path $root 'apps/desktop/icons/icon.png'))
try {
    foreach ($size in @(44, 50, 150)) {
        $bitmap = [Drawing.Bitmap]::new($image, $size, $size)
        try { $bitmap.Save((Join-Path $assets.FullName "Logo$size.png"), [Drawing.Imaging.ImageFormat]::Png) }
        finally { $bitmap.Dispose() }
    }
} finally { $image.Dispose() }

$safePublisher = [Security.SecurityElement]::Escape($Publisher)
$safeDisplay = [Security.SecurityElement]::Escape($PublisherDisplayName)
@"
<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
    xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
    xmlns:uap5="http://schemas.microsoft.com/appx/manifest/uap/windows10/5"
    xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10"
    xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
    IgnorableNamespaces="uap uap5 uap10 rescap">
  <Identity Name="$IdentityName" Publisher="$safePublisher" Version="$version.0" ProcessorArchitecture="x64"/>
  <Properties>
    <DisplayName>Hetero Knowledge Base</DisplayName>
    <PublisherDisplayName>$safeDisplay</PublisherDisplayName>
    <Logo>Assets\Logo50.png</Logo>
  </Properties>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0" MaxVersionTested="10.0.26100.0"/>
  </Dependencies>
  <Resources><Resource Language="zh-CN"/></Resources>
  <Applications>
    <Application Id="HeteroKB" Executable="kb-desktop.exe" uap10:RuntimeBehavior="win32App" uap10:TrustLevel="mediumIL" uap10:SupportsMultipleInstances="true">
      <uap:VisualElements DisplayName="Hetero Knowledge Base" Description="Heterogeneous personal knowledge base"
          Square150x150Logo="Assets\Logo150.png" Square44x44Logo="Assets\Logo44.png" BackgroundColor="transparent"/>
      <Extensions>
        <uap5:Extension Category="windows.appExecutionAlias" Executable="runtime\kb-agent-bridge.exe" EntryPoint="Windows.FullTrustApplication">
          <uap5:AppExecutionAlias uap10:Subsystem="console"><uap5:ExecutionAlias Alias="kb-agent-bridge.exe"/></uap5:AppExecutionAlias>
        </uap5:Extension>
      </Extensions>
    </Application>
    <Application Id="HeteroKBWorker" Executable="runtime\kb.exe" uap10:RuntimeBehavior="win32App" uap10:TrustLevel="mediumIL" uap10:SupportsMultipleInstances="true">
      <uap:VisualElements DisplayName="Hetero KB Engine" Description="Hetero KB local query worker" AppListEntry="none"
          Square150x150Logo="Assets\Logo150.png" Square44x44Logo="Assets\Logo44.png" BackgroundColor="transparent"/>
      <Extensions>
        <uap5:Extension Category="windows.appExecutionAlias" Executable="runtime\kb.exe" EntryPoint="Windows.FullTrustApplication">
          <uap5:AppExecutionAlias uap10:Subsystem="console"><uap5:ExecutionAlias Alias="heterokb-kb.exe"/></uap5:AppExecutionAlias>
        </uap5:Extension>
      </Extensions>
    </Application>
  </Applications>
  <Capabilities><rescap:Capability Name="runFullTrust"/></Capabilities>
</Package>
"@ | Set-Content -LiteralPath (Join-Path $stage 'AppxManifest.xml') -Encoding utf8
& $makeAppx.FullName pack /d $stage /p $destination
if ($LASTEXITCODE -ne 0) { throw 'MakeAppx packaging failed.' }
Get-Item -LiteralPath $destination
