param(
    [string]$VMName,
    [string]$GuestUser,
    [pscredential]$Credential,
    [switch]$Guest,
    [string]$PayloadDirectory = $PSScriptRoot
)

$ErrorActionPreference = 'Stop'
if (!$Guest) {
    if (!$VMName -or (!$GuestUser -and !$Credential)) {
        throw 'Pass -VMName and -GuestUser (or -Credential) for the test VM.'
    }
    $vm = Get-VM -Name $VMName
    if ($vm.State -ne 'Running') { throw "请启动虚拟机 $VMName，再运行验收。" }
    if (Get-VMNetworkAdapter -VMName $VMName | Where-Object SwitchName) {
        throw '请先在 Hyper-V 中断开这台测试虚拟机的虚拟交换机，确保安装过程离线。'
    }
    $repo = Split-Path -Parent $PSScriptRoot
    $releases = Join-Path $repo '.local/releases'
    $packages = @('heterokb-windows-x64-0.9.6-setup.exe', 'heterokb-windows-x64-0.9.8-offline-setup.exe', 'heterokb-windows-x64-0.9.8-online-setup.exe')
    $payload = @($PSCommandPath) + @($packages | ForEach-Object { (Resolve-Path -LiteralPath (Join-Path $releases $_)).Path })
    $expected = @{}
    foreach ($item in $payload) { $expected[(Split-Path -Leaf $item)] = (Get-FileHash -LiteralPath $item).Hash }
    if (!$Credential) { $Credential = Get-Credential -UserName $GuestUser -Message "输入虚拟机 $VMName 的测试账户凭据" }
    $session = New-PSSession -VMName $VMName -Credential $Credential
    try {
        $testFolder = Invoke-Command -Session $session -ScriptBlock {
            $root = Join-Path $env:USERPROFILE ('HeteroKB-CleanTest-' + [guid]::NewGuid().ToString('N'))
            (New-Item -ItemType Directory -Path $root).FullName
        }
        Copy-Item -ToSession $session -LiteralPath $payload -Destination $testFolder
        Invoke-Command -Session $session -ArgumentList $testFolder,$expected -ScriptBlock {
            param($folder,$checksums)
            foreach ($name in $checksums.Keys) {
                if ((Get-FileHash -LiteralPath (Join-Path $folder $name)).Hash -ne $checksums[$name]) {
                    throw "Copy checksum mismatch: $name"
                }
            }
            $run = [scriptblock]::Create((Get-Content -LiteralPath (Join-Path $folder 'verify-clean-windows.ps1') -Raw))
            & $run -Guest -PayloadDirectory $folder
        }
        $reports = Join-Path $repo '.local/reports'
        New-Item -ItemType Directory -Path $reports -Force | Out-Null
        Copy-Item -FromSession $session -LiteralPath (Join-Path $testFolder 'clean-windows-result.json') -Destination $reports
    } finally { Remove-PSSession $session }
    return
}

if (whoami.exe /groups /fo csv | Select-String 'S-1-5-32-544') { throw '验收应使用未加入 Administrators 组的普通测试用户。' }
$install = Join-Path $env:LOCALAPPDATA 'Hetero Knowledge Base'
$cli = Join-Path $install 'runtime/kb.exe'
$reg = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Hetero Knowledge Base'
if ((Test-Path -LiteralPath $reg) -or (Test-Path -LiteralPath $cli)) { throw '该账户已有 Hetero KB 安装，请从干净检查点开始。' }
$env:HETEROKB_E5_TEST_ORIGIN = 'http://127.0.0.1:9'
$source = (New-Item -ItemType Directory -Path (Join-Path $PayloadDirectory 'source')).FullName
$original = Join-Path $source 'decision.md'
[IO.File]::WriteAllText($original, 'CLEANWIN_RECEIPT: the receiver retries at most three times.', [Text.UTF8Encoding]::new($false))
$firstHash = (Get-FileHash -LiteralPath $original).Hash

function Install-Release([string]$File, [string]$Version) {
    $package = Join-Path $PayloadDirectory $File
    $completed = Start-Process -FilePath $package -ArgumentList '/S','/NS' -WindowStyle Hidden -Wait -PassThru
    if ($completed.ExitCode -ne 0 -or !(Test-Path -LiteralPath $cli -PathType Leaf)) { throw "安装失败（$File）" }
    if ((& $cli --version) -ne "kb $Version") { throw '安装后的 CLI 版本异常。' }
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
Install-Release 'heterokb-windows-x64-0.9.8-offline-setup.exe' '0.9.8'
Index-Fixture $fresh
Verify-Reference $fresh (Search-Fixture $fresh)
Uninstall-Release
if (!(Test-Path -LiteralPath (Join-Path $fresh 'catalog.db'))) { throw '卸载后工作区丢失。' }

$upgrade = Join-Path $PayloadDirectory 'upgrade-workspace'
Install-Release 'heterokb-windows-x64-0.9.6-setup.exe' '0.9.6'
Index-Fixture $upgrade
$before = Search-Fixture $upgrade
Install-Release 'heterokb-windows-x64-0.9.8-online-setup.exe' '0.9.8'
$after = Search-Fixture $upgrade
if ($after.generation -ne $before.generation -or $after.evidence[0].object_id -ne $before.evidence[0].object_id) { throw '升级后索引代际或引用 ID 发生变化。' }
Verify-Reference $upgrade $before
if ((Get-FileHash -LiteralPath $original).Hash -ne $firstHash) { throw '原件发生变化。' }
$version = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$outcome = [ordered]@{
    status = 'PASS'; build = $version.CurrentBuild; ubr = $version.UBR; standard_user = $true
    offline_fresh_install_and_e5 = $true; original_source_preserved = $true; uninstall_retained_workspace = $true
    offline_upgrade_from_096 = $true; generation = $after.generation; old_citation_verified = $true
}
$outcome | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PayloadDirectory 'clean-windows-result.json') -Encoding UTF8
$outcome
