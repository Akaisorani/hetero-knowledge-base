# Dot-source this file: . ./scripts/enter-dev.ps1
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$localCargo = Join-Path $projectRoot '.tools/cargo'
$localRustup = Join-Path $projectRoot '.tools/rustup'
if (Test-Path -LiteralPath (Join-Path $localCargo 'bin/rustup.exe')) {
    $env:CARGO_HOME = $localCargo
    $env:RUSTUP_HOME = $localRustup
    $env:PATH = "$(Join-Path $localCargo 'bin');$env:PATH"
}
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
if (Test-Path -LiteralPath $vswhere) {
    $vsPath = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($vsPath) {
        $devShell = Join-Path $vsPath 'Common7/Tools/Microsoft.VisualStudio.DevShell.dll'
        $sameVs = $env:VSINSTALLDIR -and $env:VSINSTALLDIR.TrimEnd('\','/') -eq $vsPath.TrimEnd('\','/')
        if (-not ($sameVs -and $env:VSCMD_ARG_TGT_ARCH -eq 'x64' -and $env:VSCMD_ARG_HOST_ARCH -eq 'x64')) {
            Import-Module $devShell
            Enter-VsDevShell -VsInstallPath $vsPath -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64'
        }
        $cmakePath = Join-Path $vsPath 'Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin'
        if (Test-Path -LiteralPath $cmakePath) { $env:PATH = "$cmakePath;$env:PATH" }
    }
}
$protocPath = Join-Path $projectRoot '.tools/protoc/bin'
if (Test-Path -LiteralPath $protocPath) { $env:PATH = "$protocPath;$env:PATH" }
$opensslRoot = Join-Path $projectRoot '.tools/openssl'
if (Test-Path -LiteralPath (Join-Path $opensslRoot 'lib/libssl.lib')) {
    $env:OPENSSL_DIR = $opensslRoot
    $env:OPENSSL_ROOT_DIR = $opensslRoot
    $env:PATH = "$(Join-Path $opensslRoot 'bin');$env:PATH"
}
# Calling this file from build/verify after the user has entered the shell must
# leave native compiler inputs stable; duplicate LIB/INCLUDE values invalidate
# every cc-rs dependency and previously caused minutes of unnecessary rebuilds.
$seenDevPaths = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
$preferredDevPaths = @(@((Join-Path $opensslRoot 'bin'), $protocPath, $cmakePath, (Join-Path $localCargo 'bin')) |
    Where-Object { $_ -and (Test-Path -LiteralPath $_) })
$env:PATH = (@(($preferredDevPaths + @($env:PATH -split ';')) | Where-Object { $_ -and $seenDevPaths.Add($_) }) -join ';')
