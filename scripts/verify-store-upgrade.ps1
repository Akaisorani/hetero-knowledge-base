param(
    [Parameter(Mandatory)][ValidateSet('Prepare', 'Record', 'Verify')][string]$Phase,
    [Parameter(Mandatory)][string]$Root,
    [string]$Cli,
    [string]$ModelDirectory,
    [switch]$RequireStoreUpgrade
)

$ErrorActionPreference = 'Stop'
$fixture = Join-Path (Split-Path -Parent $PSScriptRoot) 'fixtures/dev-workflow/source'
$source = Join-Path $Root 'source'
$workspace = Join-Path $Root 'workspace'
$snapshot = Join-Path $Root 'before.json'
$installed = Get-AppxPackage -Name 'HanYue.HeteroKnowledgeBase' | Select-Object -First 1
if (!$Cli) {
    if (!$installed) { throw 'Install Hetero KB from the Store, or pass a test CLI path.' }
    $Cli = Join-Path $installed.InstallLocation 'runtime/kb.exe'
}
$Cli = (Resolve-Path -LiteralPath $Cli).Path

function Invoke-Kb([string[]]$Arguments) {
    $output = & $Cli @Arguments
    if ($LASTEXITCODE) { throw "kb failed: $($Arguments[0])" }
    ($output -join "`n") | ConvertFrom-Json
}

function Read-Snapshot {
    $status = Invoke-Kb @('status','--data-dir',$workspace)
    $result = Invoke-Kb @('search','demo-R81 EXP-81','--data-dir',$workspace,'--hops','0','--top-k','10','--limit','10')
    if ($result.test_embedding -or $result.embedding_dimensions -ne 384) { throw 'Expected a real E5 index.' }
    $hit = $result.evidence | Where-Object { $_.excerpt -match 'demo-R81' } | Select-Object -First 1
    if (!$hit) { throw 'Synthetic incident record not found.' }
    $model = (Invoke-Kb @('model-prepare','--data-dir',$workspace)).directory
    $assets = @('model.onnx','tokenizer.json') | ForEach-Object {
        $item = Get-Item -LiteralPath (Join-Path $model $_)
        [ordered]@{name=$_; hash=(Get-FileHash -LiteralPath $item.FullName).Hash; modified=$item.LastWriteTimeUtc.Ticks}
    }
    $originals = Get-ChildItem -LiteralPath $source -File | Sort-Object Name | ForEach-Object {
        [ordered]@{name=$_.Name;hash=(Get-FileHash -LiteralPath $_.FullName).Hash}
    }
    $profilePath = Join-Path $env:LOCALAPPDATA 'com.heterokb.desktop/agent-connection.json'
    $pausedPath = Join-Path $env:LOCALAPPDATA 'com.heterokb.desktop/host-access-paused'
    $profile = if (Test-Path -LiteralPath $profilePath) { Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json }
    $package = if ($installed) {
        [ordered]@{ version=[string]$installed.Version; family=$installed.PackageFamilyName; signature=[string]$installed.SignatureKind }
    }
    $record = [ordered]@{
        package = $package
        cli_version = [string](& $Cli --version)
        generation = $status.active_generation
        model = $status.model
        model_directory = (Resolve-Path -LiteralPath $model).Path
        assets = @($assets)
        sources = @($originals)
        reference = [ordered]@{id=$hit.object_id; version=$hit.source.version; hash=$hit.source.file_hash}
        connection = [ordered]@{paused=(Test-Path -LiteralPath $pausedPath); workspace=$profile.data_dir; allow_write=$profile.allow_write; kb_path=$profile.kb_path}
    }
    $record
}

if ($Phase -eq 'Prepare') {
    if (Test-Path -LiteralPath $Root) { throw 'Choose a new acceptance folder for Prepare.' }
    New-Item -ItemType Directory -Path $source -Force | Out-Null
    Get-ChildItem -LiteralPath $fixture -File | Copy-Item -Destination $source
    $modelArgs = @('model-prepare','--data-dir',$workspace,'--for-index')
    if ($ModelDirectory) { $modelArgs += @('--model-dir',$ModelDirectory) }
    $model = (Invoke-Kb $modelArgs).directory
    $null = Invoke-Kb @('ingest','--root',$source,'--data-dir',$workspace,'--model-dir',$model)
}
if ($Phase -in @('Prepare', 'Record')) {
    if ($Phase -eq 'Record' -and !(Test-Path -LiteralPath $snapshot -PathType Leaf)) {
        throw 'Run Prepare for this folder before recording its plugin baseline.'
    }
    Read-Snapshot | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $snapshot -Encoding UTF8
    Get-Item -LiteralPath $snapshot
    return
}

$before = Get-Content -LiteralPath $snapshot -Raw | ConvertFrom-Json
$oldOrigin = $env:HETEROKB_E5_TEST_ORIGIN
try {
    # A broken replacement download must fail rather than mask lost cache reuse.
    $env:HETEROKB_E5_TEST_ORIGIN = 'http://127.0.0.1:9'
    $after = Read-Snapshot
    $reference = $before.reference
    $original = Invoke-Kb @('evidence','--data-dir',$workspace,'--object-id',$reference.id,'--file-version',[string]$reference.version)
    if ($original.status -ne 'current' -or $original.source.file_hash -ne $reference.hash -or $original.text -notmatch 'demo-R81') {
        throw 'The pre-upgrade citation could not be verified.'
    }
    foreach ($field in @('generation','model','model_directory','assets','sources')) {
        if ((ConvertTo-Json -InputObject $before.$field -Depth 8 -Compress) -cne
            (ConvertTo-Json -InputObject $after[$field] -Depth 8 -Compress)) { throw "Upgrade changed $field." }
    }
    foreach ($field in @('paused','workspace','allow_write')) {
        if ($before.connection.$field -ne $after.connection[$field]) { throw "Upgrade changed plugin $field." }
    }
    if ($RequireStoreUpgrade) {
        if ($before.package.signature -ne 'Store' -or $after.package.signature -ne 'Store' -or
            $before.package.family -ne $after.package.family -or [version]$after.package.version -le [version]$before.package.version) {
            throw 'Expected a higher Store-signed version with the same package family.'
        }
        $alias = Join-Path $env:LOCALAPPDATA 'Microsoft/WindowsApps/heterokb-kb.exe'
        if ((& $alias --version) -ne $after.cli_version) { throw 'Store worker alias did not resolve to the installed CLI.' }
        if ($after.connection.workspace -and !$after.connection.paused -and $after.connection.kb_path -ne $alias) {
            throw 'The enabled desktop connection is not using the Store worker alias.'
        }
    }
    [ordered]@{status='PASS'; old_reference_verified=$true; model_reused=$true; before=$before.package; after=$after} |
        ConvertTo-Json -Depth 10 | Tee-Object -FilePath (Join-Path $Root 'after.json')
} finally {
    $env:HETEROKB_E5_TEST_ORIGIN = $oldOrigin
}
