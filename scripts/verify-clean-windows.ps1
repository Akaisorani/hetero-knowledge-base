param(
    [string]$VMName,
    [string]$GuestUser,
    [pscredential]$Credential,
    [switch]$Guest,
    [switch]$CheckPackages,
    [switch]$StageOnly,
    [switch]$VerifyRestart,
    [ValidatePattern('^\d+\.\d+\.\d+$')][string]$Candidate,
    [string]$PackageDirectory,
    [string[]]$UpgradeFrom = @('1.8.3'),
    [string]$PayloadDirectory = $PSScriptRoot
)

$ErrorActionPreference = 'Stop'
if ($VerifyRestart -and !$Guest) { throw 'Use -Guest -VerifyRestart in the interactive test VM desktop.' }
if (($Guest -and ($CheckPackages -or $StageOnly)) -or ($CheckPackages -and $StageOnly)) {
    throw 'Choose one of -Guest, -CheckPackages or -StageOnly.'
}
if (!$Candidate) {
    if ($Guest) { throw 'Specify -Candidate in the guest.' }
    $config = Join-Path (Split-Path -Parent $PSScriptRoot) 'apps/desktop/tauri.conf.json'
    $Candidate = (Get-Content -LiteralPath $config -Raw -Encoding UTF8 | ConvertFrom-Json).version
}
if (!$UpgradeFrom -or @($UpgradeFrom | Select-Object -Unique).Count -ne $UpgradeFrom.Count) {
    throw 'Pass at least one distinct upgrade source.'
}
$packages = @("heterokb-windows-x64-$Candidate-online-setup.exe", "heterokb-windows-x64-$Candidate-offline-setup.exe")
foreach ($previous in $UpgradeFrom) {
    if ($previous -notmatch '^\d+\.\d+\.\d+$' -or [version]$previous -ge [version]$Candidate) {
        throw 'Expected a lower upgrade source version.'
    }
    $suffix = if ($previous -eq '0.9.6') { '' } else { '-offline' }
    $packages += "heterokb-windows-x64-$previous$suffix-setup.exe"
}
if (!$Guest) {
    if (!$CheckPackages -and (!$VMName -or (!$GuestUser -and !$Credential))) {
        throw 'Pass -VMName and -GuestUser (or -Credential) for the test VM.'
    }
    $repo = Split-Path -Parent $PSScriptRoot
    $releases = Join-Path $repo '.local/releases'
    $payload = @($PSCommandPath)
    $expected = @{(Split-Path -Leaf $PSCommandPath) = (Get-FileHash -LiteralPath $PSCommandPath).Hash}
    foreach ($name in $packages) {
        $version = $name.Split('-')[3]
        $folder = Join-Path $repo ".local/github-release-v$version"
        if ($PackageDirectory -and ($version -eq $Candidate -or (Test-Path -LiteralPath (Join-Path $PackageDirectory $name)))) {
            $folder = $PackageDirectory
        } elseif (!(Test-Path -LiteralPath (Join-Path $folder $name))) { $folder = $releases }
        $file = (Resolve-Path -LiteralPath (Join-Path $folder $name)).Path
        $expected[$name] = (Get-FileHash -LiteralPath $file).Hash
        $manifest = Join-Path $folder 'SHA256SUMS.txt'
        if (Test-Path -LiteralPath $manifest) {
            $line = '^' + $expected[$name] + '\s+\*?' + [regex]::Escape($name) + '$'
            if (!(Select-String -LiteralPath $manifest -Pattern $line -Quiet)) { throw "Release checksum mismatch: $name" }
        } elseif ($CheckPackages) { throw "Missing release checksums: $manifest" }
        $payload += $file
    }
    if ($CheckPackages) { return $expected }
    $vm = Get-VM -Name $VMName
    if ($vm.State -ne 'Running') { throw "请启动虚拟机 $VMName，再运行验收。" }
    if (Get-VMNetworkAdapter -VMName $VMName | Where-Object SwitchName) {
        throw '请先在 Hyper-V 中断开这台测试虚拟机的虚拟交换机，确保安装过程离线。'
    }
    if (!$Credential) { $Credential = Get-Credential -UserName $GuestUser -Message "输入虚拟机 $VMName 的测试账户凭据" }
    $session = New-PSSession -VMName $VMName -Credential $Credential
    try {
        $testFolder = Invoke-Command -Session $session -ScriptBlock {
            $root = Join-Path $env:USERPROFILE ('HeteroKB-CleanTest-' + [guid]::NewGuid().ToString('N'))
            (New-Item -ItemType Directory -Path $root).FullName
        }
        Copy-Item -ToSession $session -LiteralPath $payload -Destination $testFolder
        Invoke-Command -Session $session -ArgumentList $testFolder,$expected,$Candidate,($UpgradeFrom -join ","),([bool]$StageOnly) -ScriptBlock {
            param($folder,$checksums,$candidateVersion,$prior,$stage)
            foreach ($name in $checksums.Keys) {
                if ((Get-FileHash -LiteralPath (Join-Path $folder $name)).Hash -ne $checksums[$name]) {
                    throw "Copy checksum mismatch: $name"
                }
            }
            if ($stage) {
                "In the guest desktop, run from $folder"
                ".\verify-clean-windows.ps1 -Guest -VerifyRestart -Candidate $candidateVersion -UpgradeFrom $prior"
                return
            }
            $run = [scriptblock]::Create((Get-Content -LiteralPath (Join-Path $folder 'verify-clean-windows.ps1') -Raw))
            & $run -Guest -PayloadDirectory $folder -Candidate $candidateVersion -UpgradeFrom ($prior -split ",")
        }
        if ($StageOnly) { return }
        $reports = Join-Path $repo '.local/reports'
        New-Item -ItemType Directory -Path $reports -Force | Out-Null
        Copy-Item -FromSession $session -LiteralPath (Join-Path $testFolder 'clean-windows-result.json') -Destination $reports
    } finally { Remove-PSSession $session }
    return
}

if (whoami.exe /groups /fo csv | Select-String 'S-1-5-32-544') { throw '验收应使用未加入 Administrators 组的普通测试用户。' }
if ($LASTEXITCODE) { throw 'Could not check guest user groups.' }
if ($VerifyRestart) {
    $sessionId = (Get-Process -Id $PID).SessionId
    if (!$sessionId -or !(Get-Process -Name explorer -ErrorAction SilentlyContinue | Where-Object SessionId -eq $sessionId)) {
        throw 'Run -VerifyRestart from an interactive guest desktop.'
    }
    if (Get-NetAdapter | Where-Object Status -eq 'Up') { throw 'Disconnect the test VM network first.' }
}
foreach ($name in $packages) {
    if (!(Test-Path -LiteralPath (Join-Path $PayloadDirectory $name) -PathType Leaf)) { throw "Missing package: $name" }
}
$install = Join-Path $env:LOCALAPPDATA 'Hetero Knowledge Base'
$cli = Join-Path $install 'runtime/kb.exe'
$reg = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Hetero Knowledge Base'
$legacy = Join-Path $env:LOCALAPPDATA 'com.heterokb.desktop/models/legacy-e5-614241f6'
$remembered = Get-Item -LiteralPath 'HKCU:\Software\heterokb\Hetero Knowledge Base' -ErrorAction SilentlyContinue
if ((Test-Path -LiteralPath $reg) -or (Test-Path -LiteralPath $install) -or (Test-Path -LiteralPath $legacy) -or
    ($remembered -and $remembered.GetValue(''))) { throw '该账户已有 Hetero KB 安装或模型缓存，请从干净检查点开始。' }
$env:HETEROKB_E5_TEST_ORIGIN = 'http://127.0.0.1:9'
$source = (New-Item -ItemType Directory -Path (Join-Path $PayloadDirectory 'source')).FullName
$original = Join-Path $source 'decision.md'
[IO.File]::WriteAllText($original, 'CLEANWIN_RECEIPT: the receiver retries at most three times.', [Text.UTF8Encoding]::new($false))
$firstHash = (Get-FileHash -LiteralPath $original).Hash

function Close-RestartedDesktop([Diagnostics.Process]$App) {
    $handle = $App.MainWindowHandle
    if (!$App.CloseMainWindow()) { throw 'Restarted desktop rejected the close request.' }
    if ($App.WaitForExit(1000)) { return }
    # Fresh profiles now ask whether to exit or keep the desktop running in the tray.
    Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
    $condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty, 'close-exit')
    for ($i = 0; $i -lt 30; $i++) {
        if ($App.WaitForExit(250)) { return }
        $window = [Windows.Automation.AutomationElement]::FromHandle($handle)
        $exit = $window.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
        if ($exit) {
            $exit.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
            break
        }
    }
    if (!$App.WaitForExit(20000)) { throw 'Restarted desktop failed to close.' }
}

function Wait-RestartedDesktop([datetime]$Started, [string]$Version) {
    $desktop = Join-Path $install 'kb-desktop.exe'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        $windows = @(Get-Process -Name kb-desktop -ErrorAction SilentlyContinue | Where-Object {
            $_.SessionId -eq $sessionId -and $_.Path -eq $desktop -and $_.StartTime -ge $Started -and
            $_.MainWindowHandle -ne 0 -and $_.Responding
        })
        if ($windows.Count -gt 1) { throw 'Multiple restarted desktop windows.' }
        if ($windows.Count -eq 1) {
            $app = $windows[0]
            Start-Sleep -Seconds 3
            $app.Refresh()
            if ($app.HasExited -or $app.MainWindowHandle -eq [IntPtr]::Zero -or !$app.Responding -or
                (Get-Item -LiteralPath $desktop).VersionInfo.ProductVersion -ne $Version) {
                throw 'Restarted desktop is unstable or has the wrong version.'
            }
            Close-RestartedDesktop $app
            return $app.Id
        }
        Start-Sleep -Milliseconds 500
    } while ($timer.Elapsed.TotalSeconds -lt 90)
    throw 'Installer did not restart the installed desktop in the test session.'
}

function Install-Release([string]$File, [string]$Version, [switch]$Restart) {
    $package = Join-Path $PayloadDirectory $File
    if ($Restart) {
        # Same switches as updates.rs. -Wait also waits for the restarted app.
        $started = Get-Date
        $completed = Start-Process -FilePath $package -ArgumentList '/P','/UPDATE','/R' -WindowStyle Hidden -PassThru
        if (!$completed.WaitForExit(600000)) { throw 'Installer timeout.' }
    } else {
        $completed = Start-Process -FilePath $package -ArgumentList '/S','/NS' -WindowStyle Hidden -Wait -PassThru
    }
    if ($completed.ExitCode -ne 0 -or !(Test-Path -LiteralPath $cli -PathType Leaf)) { throw "安装失败（$File）" }
    if ((& $cli --version) -ne "kb $Version") { throw '安装后的 CLI 版本异常。' }
    if ($Restart) { Wait-RestartedDesktop $started $Version }
}

function Uninstall-Release {
    $file = Join-Path $install 'uninstall.exe'
    $completed = Start-Process -FilePath $file -ArgumentList '/S' -WindowStyle Hidden -Wait -PassThru
    if ($completed.ExitCode -ne 0 -or (Test-Path -LiteralPath $cli)) { throw '卸载失败。' }
}

function Run-Kb([string[]]$Arguments) {
    $result = & $cli @Arguments
    if ($LASTEXITCODE -ne 0) { throw "CLI 测试失败（$($Arguments[0])）" }
    $result | Out-String | ConvertFrom-Json
}

function Index-Fixture([string]$Workspace) {
    Run-Kb @('ingest','--root',$source,'--data-dir',$Workspace,'--model-dir',(Join-Path $install 'runtime/model')) | Out-Null
}

function Search-Fixture([string]$Workspace) {
    $found = Run-Kb @('search','CLEANWIN_RECEIPT','--data-dir',$Workspace,'--baseline','--top-k','1','--limit','1')
    if ($found.test_embedding -or $found.embedding_dimensions -ne 384 -or !$found.evidence[0].object_id) { throw '真实 E5 检索未返回测试资料。' }
    $found
}

function Verify-Reference($Workspace, $Search) {
    $hit = $Search.evidence[0]
    $read = Run-Kb @('evidence','--data-dir',$Workspace,'--object-id',$hit.object_id,'--file-version',[string]$hit.source.version)
    if ($read.status -ne 'current' -or $read.source.file_hash -ne $hit.source.file_hash -or $read.text -notmatch 'three times') { throw '旧引用未正确回读。' }
}

$fresh = Join-Path $PayloadDirectory 'fresh-workspace'
Install-Release "heterokb-windows-x64-$Candidate-offline-setup.exe" $Candidate
Index-Fixture $fresh
Verify-Reference $fresh (Search-Fixture $fresh)
Uninstall-Release
if (!(Test-Path -LiteralPath (Join-Path $fresh 'catalog.db'))) { throw '卸载后工作区丢失。' }
if ((Get-FileHash -LiteralPath $original).Hash -ne $firstHash) { throw 'Uninstall changed the source.' }

$upgrades = @()
foreach ($previous in $UpgradeFrom) {
    $upgrade = Join-Path $PayloadDirectory "upgrade-$previous"
    $suffix = if ($previous -eq '0.9.6') { '' } else { '-offline' }
    Install-Release "heterokb-windows-x64-$previous$suffix-setup.exe" $previous
    Index-Fixture $upgrade
    $before = Search-Fixture $upgrade
    $restarted = Install-Release "heterokb-windows-x64-$Candidate-online-setup.exe" $Candidate -Restart:$VerifyRestart
    if (Test-Path -LiteralPath (Join-Path $install 'runtime/model/model.onnx')) { throw 'Online upgrade left the bundled model in place.' }
    $model = Run-Kb @('model-prepare','--data-dir',$upgrade)
    if (!$model.directory -or (Resolve-Path -LiteralPath $model.directory).Path -ne $legacy) {
        throw "Expected the migrated E5 model, found $($model.directory)."
    }
    $after = Search-Fixture $upgrade
    if ($after.generation -ne $before.generation -or $after.evidence[0].object_id -ne $before.evidence[0].object_id) { throw '升级后索引代际或引用 ID 发生变化。' }
    Verify-Reference $upgrade $before
    if ((Get-FileHash -LiteralPath $original).Hash -ne $firstHash) { throw '原件发生变化。' }
    $upgrades += [ordered]@{
        previous=$previous; generation=$after.generation; reference=$before.evidence[0].object_id
        migrated_e5=$true; restarted_pid=if ($VerifyRestart) { [int]$restarted } else { $null }
    }
    if ($previous -ne $UpgradeFrom[-1]) {
        Uninstall-Release
        # Do not let a previous successful migration mask a later failure.
        Move-Item -LiteralPath $legacy -Destination (Join-Path $PayloadDirectory "migrated-$previous")
    }
}
$version = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$outcome = [ordered]@{
    status = 'PASS'; build = $version.CurrentBuild; ubr = $version.UBR; standard_user = $true
    offline_fresh_install_and_e5 = $true; original_source_preserved = $true; uninstall_retained_workspace = $true
    candidate = $Candidate; upgraded_from = $UpgradeFrom; offline_upgrade_from_096 = ($UpgradeFrom -contains "0.9.6"); generation = $after.generation; old_citation_verified = $true
    upgrades = $upgrades; installer_restart_verified = [bool]$VerifyRestart
}
$outcome | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PayloadDirectory 'clean-windows-result.json') -Encoding UTF8
$outcome
