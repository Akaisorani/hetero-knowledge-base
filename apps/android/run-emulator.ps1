# Opens an interactive Android Virtual Device and installs the local debug APK.
param(
    [string]$Avd = "Hetero",
    [int]$Port = 5580,
    [switch]$Headless,
    [string]$Sdk = $env:ANDROID_HOME
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
if (!$Sdk -and (Test-Path "$root\.local\android\emulator\emulator.exe")) {
    $Sdk = "$root\.local\android"
    $env:ANDROID_AVD_HOME = "$Sdk\avd"
}
if (!$Sdk) { throw "Set ANDROID_HOME to the Android SDK folder." }
$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
$adb = "$Sdk\platform-tools\adb.exe"
$emulator = "$Sdk\emulator\emulator.exe"
$apk = "$root\target\android\HeteroKB-x86_64.apk"
if (!(Test-Path -LiteralPath $apk)) { throw "Run python apps/android/build.py --abi x86_64 first." }
if ($Avd -notmatch '^[a-zA-Z0-9_.-]+$' -or $Port % 2 -or $Port -lt 5554 -or $Port -gt 5682) {
    throw "Expected an AVD name and even port from 5554 to 5682."
}
$serial = "emulator-$Port"
if (!(& $adb devices | Select-String "^$serial\s")) {
    $options = "-avd $Avd -port $Port -no-snapshot"
    if ($Headless) {
        Start-Process -WindowStyle Hidden -FilePath $emulator -ArgumentList "$options -no-window -no-audio -no-boot-anim -gpu swiftshader_indirect"
    } else {
        # Interactive preview requested by the person running this script.
        Start-Process -FilePath $emulator -ArgumentList "$options -gpu auto"
    }
}
$deadline = (Get-Date).AddMinutes(3)
do {
    Start-Sleep -Seconds 2
    if ((Get-Date) -gt $deadline) { throw "Emulator launch timed out." }
    $online = & $adb devices | Select-String "^$serial\s+device"
} until ($online -and ((& $adb -s $serial shell getprop sys.boot_completed) -eq "1"))
if ((& $adb -s $serial emu avd name | Select-Object -First 1) -ne $Avd) {
    throw "Another AVD is using port $Port."
}
& $adb -s $serial install -r $apk
if ($LASTEXITCODE) { throw "APK install failed." }
& $adb -s $serial shell am start -W -n com.heterokb.mobile/.Main
