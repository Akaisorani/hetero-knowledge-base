use std::{path::Path, process::Command};

use serde_json::Value;

fn run(args: &[&str]) -> Value {
    run_with_pushdown(args, true)
}

fn run_with_pushdown(args: &[&str], enabled: bool) -> Value {
    let output = Command::new(env!("CARGO_BIN_EXE_kb"))
        .args(args)
        .env_remove("KB_ENGINE_MANIFEST")
        .env("KB_SQL_PUSHDOWN", if enabled { "on" } else { "off" })
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

#[test]
fn sqlite_pushdown_matches_fallback_and_preserves_residual_aggregation() {
    let scratch = tempfile::tempdir().unwrap();
    let path = scratch.path().join("fraud");
    let directory = path.to_str().unwrap();
    let query = "SELECT COUNT(*) AS user_count FROM fraud.user_behavior";
    let plan_args = [
        "sql",
        "--fraud-dir",
        directory,
        "--query",
        query,
        "--mode",
        "plan",
    ];
    let plan = run(&plan_args);
    let text = plan["physical_text"].as_str().unwrap();
    assert!(
        text.contains("SqliteQueryExec")
            && text.contains("COUNT(*)")
            && !text.contains("AggregateExec"),
        "{text}"
    );
    assert!(!path.exists());
    run(&["fraud-init", "--fraud-dir", directory, "--users", "256"]);
    assert!(
        run_with_pushdown(&plan_args, false)["physical_text"]
            .as_str()
            .unwrap()
            .contains("AggregateExec")
    );

    let sql = [
        query,
        "SELECT COUNT(*) AS n FROM fraud.user_behavior WHERE behavior_score > 1000",
        "SELECT foreign_spend, COUNT(behavior_score) AS n FROM fraud.user_behavior WHERE behavior_score >= $1 GROUP BY foreign_spend ORDER BY foreign_spend",
        "SELECT COUNT(*) AS n FROM fraud.user_behavior WHERE behavior_score % 5 = 0",
        "SELECT COUNT(*) AS n FROM fraud.user_behavior WHERE ABS(behavior_score)>80 AND foreign_spend=1",
        "SELECT COUNT(*) AS n FROM fraud.user_behavior AS a JOIN fraud.user_behavior AS b ON a.user_id=b.user_id WHERE a.behavior_score >= 70",
    ];
    for statement in sql {
        let mut args = vec!["sql", "--fraud-dir", directory, "--query", statement];
        if statement.contains("$1") {
            args.extend(["--params", "[70]"]);
        }
        let optimized = run(&args);
        let baseline = run_with_pushdown(&args, false);
        assert_eq!(optimized["rows"], baseline["rows"], "{statement}");
        if statement == query {
            assert_eq!(optimized["rows"][0]["user_count"], 255);
            assert_eq!(optimized["multimodal"]["relational"]["native_requests"], 1);
            assert_eq!(optimized["multimodal"]["relational"]["output_rows"], 1);
            assert_eq!(baseline["multimodal"]["relational"]["output_rows"], 255);
        }
        args.extend(["--mode", "plan"]);
        let plan = run(&args);
        let text = plan["physical_text"].as_str().unwrap();
        if statement.contains("ABS(") {
            assert!(
                text.contains("SqliteQueryExec") && text.contains("= ?1"),
                "{text}"
            );
            assert!(text.contains("AggregateExec"), "{text}");
        } else {
            assert!(
                text.contains("SqliteQueryExec") && !text.contains("AggregateExec"),
                "{text}"
            );
        }
        if statement.contains("$1") {
            assert!(text.contains("?1"), "{text}");
        }
        if statement.contains(" AS b ON") {
            assert!(text.contains("INNER JOIN"), "{text}");
        }
    }
}

#[test]
fn multimodal_left_apply_preserves_associations_and_uses_a_single_native_batch() {
    let scratch = tempfile::tempdir().unwrap();
    let fraud = scratch.path().join("社交图");
    let data = scratch.path().join("未发布的索引");
    let query = include_str!("../../../fixtures/fraud/shortest-path.sql");
    let args = [
        "sql",
        "--data-dir",
        data.to_str().unwrap(),
        "--fraud-dir",
        fraud.to_str().unwrap(),
        "--query",
        query,
    ];
    let plan = run(&[&args[..], &["--mode", "plan"]].concat());
    let plan = plan["physical_text"].as_str().unwrap();
    assert!(
        plan.contains("GraphApplyExec")
            && plan.contains("r.source_id")
            && plan.contains("r.target_id"),
        "{plan}"
    );
    assert!(plan.contains("SqliteApplyExec"), "{plan}");
    assert!(!data.exists() && !fraud.exists());
    run(&[
        "fraud-init",
        "--fraud-dir",
        fraud.to_str().unwrap(),
        "--users",
        "256",
    ]);
    let report = run(&args);
    let rows = report["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 4);
    assert_eq!(rows[0]["hops"], 2);
    assert_eq!(rows[1]["hops"], 2);
    assert_eq!(rows[2]["hops"], Value::Null);
    assert_eq!(rows[3]["hops"], Value::Null);
    assert_eq!(report["multimodal"]["graph"]["parameter_sets"], 2);
    assert_eq!(report["multimodal"]["graph"]["native_calls"], 1);
    assert_eq!(report["multimodal"]["lookup"]["parameter_sets"], 1);
    // DISTINCT rewrites change dependency metadata on the seed input.
    let distinct = "WITH seeds AS (SELECT DISTINCT user_id FROM fraud.user_behavior WHERE user_id BETWEEN 1 AND 50)
        SELECT s.user_id, COUNT(DISTINCT g.dst) AS n, SUM(g.hops) AS total
        FROM seeds s CROSS JOIN LATERAL GRAPH_TABLE (fraud.social
        MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,3}(n:Person)
        WHERE a.id=s.user_id COLUMNS (n.id AS dst, PATH_LENGTH(p) AS hops)) AS g
        WHERE s.user_id<>g.dst GROUP BY s.user_id ORDER BY s.user_id LIMIT 50";
    let planned = |query: &str| {
        run(&[
            "sql",
            "--fraud-dir",
            fraud.to_str().unwrap(),
            "--query",
            query,
            "--mode",
            "costed",
        ])
    };
    let a = planned(distinct);
    assert!(!a["rows"].as_array().unwrap().is_empty());
    assert_eq!(
        a["rows"],
        planned(&distinct.replace("SELECT DISTINCT user_id", "SELECT user_id"))["rows"]
    );
    assert_eq!(a["optimization"]["global"]["graph_steps"], 1);
}

#[test]
fn vector_apply_runs_per_parameter_and_exports_citations() {
    let scratch = tempfile::tempdir().unwrap();
    let source = scratch.path().join("source");
    std::fs::create_dir(&source).unwrap();
    std::fs::write(source.join("a.md"), "query optimizer hash join aggregation").unwrap();
    std::fs::write(source.join("b.md"), "sea ocean coral reef aquarium").unwrap();
    let data = scratch.path().join("workspace");
    let data = data.to_str().unwrap();
    run(&[
        "ingest",
        "--root",
        source.to_str().unwrap(),
        "--data-dir",
        data,
        "--embedding",
        "test",
    ]);
    let ddl = "WITH seeds(id, question) AS (VALUES (1, 'query optimizer hash join aggregation'), (2, 'sea ocean coral reef aquarium'), (3, 'query optimizer hash join aggregation'), (4, NULL)) SELECT q.id, v.rank, o.path, o.file_version FROM seeds AS q LEFT JOIN LATERAL VECTOR_TABLE (knowledge.chunks QUERY TEXT (q.question) TOP 1) AS v ON TRUE LEFT JOIN knowledge.objects AS o ON o.object_id=v.object_id ORDER BY q.id";
    let result = run(&["sql", "--data-dir", data, "--query", ddl]);
    assert_eq!(result["multimodal"]["vector"]["parameter_sets"], 2);
    assert_eq!(result["multimodal"]["vector"]["native_calls"], 1);
    let rows = result["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 4);
    assert_eq!(rows[0]["rank"], 1);
    assert!(rows[0]["path"].as_str().unwrap().ends_with("a.md"));
    assert!(rows[1]["path"].as_str().unwrap().ends_with("b.md"));
    assert_eq!(rows[2]["path"], rows[0]["path"]);
    assert_eq!(rows[3]["path"], Value::Null);
    let binding = run(&[
        "sql",
        "--data-dir",
        data,
        "--query",
        "SELECT v.rank FROM VECTOR_TABLE (knowledge.chunks QUERY TEXT ($1) TOP 1) AS v",
        "--params",
        "[\"海洋\"]",
    ]);
    assert_eq!(binding["rows"][0]["rank"], 1);
    assert_eq!(
        run(&["catalog", "--data-dir", data])["published_index"]["ready"],
        true
    );
}

#[test]
fn fraud_sql_preserves_shared_neighbors_and_bounds_handoffs() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("合成行为与社交图");
    let path = path.to_str().unwrap();
    let query = |sql| run(&["sql", "--fraud-dir", path, "--query", sql]);
    let explain = query("EXPLAIN SELECT * FROM fraud_neighbors(70, 2, 16)");
    let plan = explain["rows"][1]["plan"].as_str().unwrap();
    for stage in ["BatchApplyExec", "GraphExpandExec", "BatchLookupExec"] {
        assert!(plan.contains(stage), "{plan}");
    }
    assert_eq!(explain["fraud"]["graph_calls"], 0);
    assert!(!Path::new(path).exists());
    let structured = run(&[
        "sql",
        "--fraud-dir",
        path,
        "--mode",
        "plan",
        "--query",
        "SELECT * FROM fraud_neighbors(70, 2, 16)",
    ]);
    assert_eq!(structured["root"]["operator"], "BatchLookupExec");
    assert_eq!(structured["root"]["engines"], serde_json::json!(["SQLite"]));
    assert_eq!(structured["root"]["columns"][2]["name"], "neighbor_id");
    assert_eq!(structured["root"]["columns"][2]["nullable"], true);
    assert_eq!(
        structured["root"]["children"][0]["operator"],
        "BatchApplyExec"
    );
    assert_eq!(
        structured["root"]["children"][0]["engines"],
        serde_json::json!(["LadybugDB"])
    );
    assert!(
        structured["physical_text"]
            .as_str()
            .unwrap()
            .contains("16 roots")
    );
    assert!(!Path::new(path).exists());
    run(&["fraud-init", "--fraud-dir", path, "--users", "512"]);
    let rows = query(
        "SELECT root_id, COUNT(neighbor_id) AS linked, COUNT(neighbor_score) AS known, COUNT(*) FILTER (WHERE neighbor_id=73) AS shared FROM fraud_neighbors(70, 2, 16) WHERE root_id <= 3 GROUP BY root_id ORDER BY root_id",
    );
    assert_eq!(
        rows["rows"],
        serde_json::json!([
            {"root_id":1,"linked":0,"known":0,"shared":0},
            {"root_id":2,"linked":52,"known":51,"shared":1},
            {"root_id":3,"linked":53,"known":52,"shared":1}
        ])
    );
    let no_seeds = query("SELECT * FROM fraud_neighbors(100, 2, 16)");
    assert_eq!(no_seeds["rows"], serde_json::json!([]));
    assert_eq!(no_seeds["fraud"]["graph_calls"], 0);
    let early = query("SELECT * FROM fraud_neighbors(70, 2, 16) LIMIT 1");
    assert_eq!(early["fraud"]["candidate_batches"], 1);
    assert_eq!(early["rows"][0]["neighbor_id"], Value::Null);
    let benchmark = run(&[
        "fraud-bench",
        "--fraud-dir",
        path,
        "--repeats",
        "1",
        "--batch-size",
        "16",
    ]);
    assert_eq!(benchmark["matched_results"], true);
    let unified = &benchmark["unified"][0];
    let baseline = &benchmark["three_stage"][0];
    let metric = |result: &Value, field: &str| result["stats"][field].as_u64().unwrap();
    assert_eq!(unified["handoff_bytes"], 0);
    assert!(metric(unified, "max_pairs_per_batch") < metric(baseline, "max_pairs_per_batch"));
    assert!(metric(unified, "sqlite_lookup_ids") < metric(baseline, "sqlite_lookup_ids"));
}

#[test]
fn knowledge_sql_reuses_the_existing_evidence_contract() {
    let tmp = tempfile::tempdir().unwrap();
    let source = tmp.path().join("source");
    let data = tmp.path().join("knowledge");
    std::fs::create_dir(&source).unwrap();
    std::fs::write(source.join("design.md"), "join ordering and hash indexes").unwrap();
    let data = data.to_str().unwrap();
    run(&[
        "ingest",
        "--root",
        source.to_str().unwrap(),
        "--data-dir",
        data,
        "--embedding",
        "test",
    ]);
    let direct = run(&[
        "search",
        "join",
        "--data-dir",
        data,
        "--top-k",
        "2",
        "--limit",
        "25",
    ]);
    let sql = run(&[
        "sql",
        "--data-dir",
        data,
        "--query",
        "SELECT * FROM knowledge_evidence('join', 2, 2, 25) ORDER BY score DESC, root_id, object_id, relation",
    ]);
    let mut expected = direct["evidence"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| {
            (
                &r["root_id"],
                &r["object_id"],
                &r["relation"],
                &r["excerpt"],
            )
        })
        .collect::<Vec<_>>();
    let mut actual = sql["rows"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| {
            (
                &r["root_id"],
                &r["object_id"],
                &r["relation"],
                &r["excerpt"],
            )
        })
        .collect::<Vec<_>>();
    let order = |a: &(&Value, &Value, &Value, &Value), b: &(&Value, &Value, &Value, &Value)| {
        (a.0.as_str(), a.1.as_str(), a.2.as_str()).cmp(&(b.0.as_str(), b.1.as_str(), b.2.as_str()))
    };
    expected.sort_by(order);
    actual.sort_by(order);
    assert_eq!(actual, expected);
    assert!(!actual.is_empty());
}
