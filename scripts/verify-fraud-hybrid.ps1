param(
    [string]$FraudDirectory = '.local/fraud-v02',
    [string]$KnowledgeDirectory = '.local/fraud-hybrid-knowledge',
    [string]$ModelDirectory = '.local/models/multilingual-e5-small'
)

$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $kb = (Resolve-Path -LiteralPath 'target/debug/kb.exe').Path
    $report = '.local/reports'
    New-Item -ItemType Directory -Path $report -Force | Out-Null

    function Invoke-KbJson([string[]]$Arguments, [string]$ReportName) {
        $output = & $kb @Arguments
        if ($LASTEXITCODE -ne 0) { throw "kb failed for $ReportName (exit $LASTEXITCODE)" }
        $json = $output -join "`n"
        Set-Content -LiteralPath (Join-Path $report $ReportName) -Value $json -Encoding utf8
        return ConvertFrom-Json -InputObject $json
    }

    if (-not (Test-Path -LiteralPath $FraudDirectory)) {
        $null = Invoke-KbJson @('fraud-init', '--fraud-dir', $FraudDirectory, '--users', '8192') 'v02-hybrid-fixture.json'
    }
    $ingest = Invoke-KbJson @('ingest', '--root', 'fixtures/fraud/support-cases',
        '--data-dir', $KnowledgeDirectory, '--model-dir', $ModelDirectory) 'v02-hybrid-ingest.json'
    if ($ingest.model -notlike 'multilingual-e5-small@*') { throw 'Expected real local E5 embeddings' }

    $sql = Get-Content -LiteralPath 'fixtures/fraud/fraud-hybrid.sql' -Raw -Encoding utf8
    $common = @('sql', '--data-dir', $KnowledgeDirectory, '--fraud-dir', $FraudDirectory, '--timeout-ms', '90000')
    $explain = Invoke-KbJson ($common + @('--query', ('EXPLAIN ' + $sql))) 'v02-hybrid-plan.json'
    $physicalPlan = ($explain.rows | Where-Object plan_type -eq 'physical_plan').plan
    foreach ($operator in @('VectorSearchExec', 'LanceDB', 'KnowledgeEvidenceExec', 'SqliteCandidateScanExec', 'BatchLookupExec', 'GraphExpandExec', 'LadybugDB', 'JoinExec')) {
        if ($physicalPlan -notlike "*$operator*") { throw "Plan is missing $operator" }
    }
    if ($explain.fraud.graph_calls -ne 0) { throw 'Plain EXPLAIN unexpectedly opened the graph' }

    $answer = Invoke-KbJson ($common + @('--file', 'fixtures/fraud/fraud-hybrid.sql')) 'v02-hybrid-result.json'
    $byId = @{}
    foreach ($row in $answer.rows) { $byId[[int]$row.user_id] = $row }
    if ($answer.rows.Count -ne 3 -or (($byId.Keys | Sort-Object) -join ',') -ne '121,1281,1284') {
        throw 'Semantic Top-3 did not return the expected cases'
    }

    $dropped = $byId[121]
    $isolated = $byId[1281]
    $clustered = $byId[1284]
    if ($dropped.behavior_gate_passed -or $null -ne $dropped.needs_review) {
        throw 'The semantically relevant low-score case should stop at the behavior gate'
    }
    if (-not $isolated.behavior_gate_passed -or $isolated.own_score -ne 80 -or $isolated.neighbor_count -ne 0 -or $isolated.needs_review) {
        throw 'The isolated candidate should remain below the review cutoff'
    }
    if ($clustered.own_score -ne 80 -or $clustered.neighbor_count -ne 53 -or $clustered.known_neighbors -ne 52 -or
        $clustered.high_risk_neighbors -ne 36 -or -not $clustered.needs_review) {
        throw 'The linked candidate should reach review with the expected deduplicated counts'
    }
    if (@($answer.rows | Where-Object needs_review).Count -ne 1 -or $answer.fraud.graph_calls -le 0 -or $answer.fraud.sqlite_lookup_ids -le 0) {
        throw 'Expected one review case and real graph and SQLite activity'
    }

    $controlSql = @'
SELECT root_id, own_score, COUNT(neighbor_score) AS known_neighbors,
       COUNT(*) FILTER (WHERE neighbor_score >= 80) AS high_risk_neighbors
FROM fraud_neighbors(0, 2, 256)
WHERE root_id IN (121, 1287)
GROUP BY root_id, own_score
ORDER BY root_id
'@
    $control = Invoke-KbJson ($common + @('--query', $controlSql)) 'v02-hybrid-control.json'
    if ($control.rows.Count -ne 2 -or $control.rows[0].root_id -ne 121 -or $control.rows[0].own_score -ge 70 -or
        $control.rows[1].root_id -ne 1287 -or $control.rows[1].own_score -ne $clustered.own_score -or
        $control.rows[1].known_neighbors -ne $clustered.known_neighbors -or $control.rows[1].high_risk_neighbors -ne $clustered.high_risk_neighbors) {
        throw 'Relational and graph controls did not match the expected fixture'
    }

    $oneHopSql = @'
SELECT own_score, COUNT(neighbor_id) AS neighbor_count,
       COUNT(*) FILTER (WHERE neighbor_score >= 80) AS high_risk_neighbors
FROM fraud_neighbors(70, 1, 256)
WHERE root_id = 1284
GROUP BY own_score
'@
    $oneHop = Invoke-KbJson ($common + @('--query', $oneHopSql)) 'v02-hybrid-one-hop.json'
    if ($oneHop.rows.Count -ne 1 -or $oneHop.rows[0].own_score -ne 80 -or
        $oneHop.rows[0].neighbor_count -ne 3 -or $oneHop.rows[0].high_risk_neighbors -ne 0) {
        throw 'Expected the review signal to appear only after the second hop'
    }

    $answer.rows | Format-Table user_id, semantic_score, own_score,
        @{ Label = 'high/known'; Expression = { if ($_.behavior_gate_passed) { "$($_.high_risk_neighbors)/$($_.known_neighbors)" } } },
        review_score, needs_review
    Write-Host ("PASS: local E5, SQLite and LadybugDB in one SQL plan ({0:N0} ms)." -f $answer.elapsed_ms)
} finally {
    Pop-Location
}
