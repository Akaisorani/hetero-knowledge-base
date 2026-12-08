param([string]$ModelDirectory = '.local/models/multilingual-e5-small')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    $exe = Join-Path $projectRoot 'target/debug/kb.exe'
    $data = Join-Path $projectRoot ('.local/evaluations/quality-' + [guid]::NewGuid().ToString('N'))
    $queries = Get-Content -LiteralPath 'fixtures/retrieval-quality/queries.json' -Raw -Encoding utf8 | ConvertFrom-Json
    & $exe ingest --root fixtures/retrieval-quality --extensions txt --embedding test --data-dir $data |
        Set-Content -LiteralPath .local/reports/quality-test-ingest.json -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw 'Evaluation fixture import failed' }
    $results = @()
    foreach ($mode in @('test-hash', 'local-e5')) {
        if ($mode -eq 'local-e5') {
            & $exe reembed --model-dir $ModelDirectory --data-dir $data |
                Set-Content -LiteralPath .local/reports/quality-reembed.json -Encoding utf8
            if ($LASTEXITCODE -ne 0) { throw 'Local model generation rebuild failed' }
        }
        foreach ($query in $queries) {
            $raw = & $exe search $query.query --data-dir $data --top-k 3 --baseline
            if ($LASTEXITCODE -ne 0) { throw 'Evaluation query failed' }
            $answer = ($raw -join "`n") | ConvertFrom-Json
            $files = @($answer.evidence | ForEach-Object { Split-Path -Leaf $_.source.path })
            $results += [pscustomobject]@{
                mode=$mode; query=$query.query; expected=$query.expected_file; files=$files
                top1=($files[0] -eq $query.expected_file); top3=($files -contains $query.expected_file)
                model=$answer.embedding_model; test_embedding=$answer.test_embedding
            }
        }
    }
    $summary = @($results | Group-Object mode | ForEach-Object {
        [pscustomobject]@{mode=$_.Name; queries=$_.Count; top1=@($_.Group | Where-Object top1).Count; top3=@($_.Group | Where-Object top3).Count}
    })
    [pscustomobject]@{workspace=$data; summary=$summary; results=$results} | ConvertTo-Json -Depth 8 |
        Set-Content -LiteralPath .local/reports/retrieval-quality.json -Encoding utf8
    $summary | Format-Table
    if (@($results | Where-Object { $_.mode -eq 'local-e5' -and (-not $_.top1 -or $_.test_embedding) }).Count -gt 0) {
        throw 'The small labeled smoke benchmark did not meet its Top-1 acceptance target; inspect retrieval-quality.json'
    }
    Write-Host 'PASS: 12 labeled bilingual smoke queries; this is not a general retrieval-quality benchmark.'
} finally { Pop-Location }
