use std::{
    path::{Path, PathBuf},
    process::Command,
};

use serde_json::Value;

fn manifest() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../fixtures/federation/postgres.json")
}

fn command(manifest: &Path, pushdown: bool) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_kb"));
    command
        .env("KB_ENGINE_MANIFEST", manifest)
        .env("KB_SQL_PUSHDOWN", if pushdown { "on" } else { "off" });
    command
}

fn json(command: &mut Command) -> Value {
    let output = command.output().unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

const SAME_SOURCE: &str = "SELECT a.category, COUNT(e.amount) AS n FROM remote.accounts AS a
    JOIN remote.events AS e ON a.id=e.owner_id WHERE a.id >= $1 GROUP BY a.category ORDER BY a.category";

#[test]
fn postgres_catalog_and_same_source_plan_do_not_connect() {
    let catalog = json(
        command(&manifest(), true)
            .env_remove("KB_TEST_POSTGRES_DSN")
            .arg("catalog"),
    );
    assert!(
        catalog["tables"]
            .as_array()
            .unwrap()
            .iter()
            .any(|table| table["name"] == "remote.accounts")
    );
    assert!(!catalog.to_string().contains("KB_TEST_POSTGRES_DSN"));
    let plan = json(
        command(&manifest(), true)
            .env_remove("KB_TEST_POSTGRES_DSN")
            .args([
                "sql",
                "--mode",
                "plan",
                "--query",
                SAME_SOURCE,
                "--params",
                "[7]",
            ]),
    );
    let text = plan["physical_text"].as_str().unwrap();
    for required in [
        "PostgresQueryExec",
        "INNER JOIN",
        "COUNT(",
        "GROUP BY",
        "$1",
    ] {
        assert!(text.contains(required), "{text}");
    }
    assert!(!text.contains("AggregateExec"), "{text}");

    let scratch = tempfile::tempdir().unwrap();
    let disabled = scratch.path().join("disabled.json");
    let mut content: Value = serde_json::from_slice(&std::fs::read(manifest()).unwrap()).unwrap();
    content["connections"][0]["enabled"] = Value::Bool(false);
    std::fs::write(&disabled, content.to_string()).unwrap();
    let catalog = json(command(&disabled, true).arg("catalog"));
    assert!(!catalog.to_string().contains("remote.accounts"));
}

#[test]
#[ignore = "requires KB_TEST_POSTGRES_DSN and fixtures/federation/postgres.sql loaded in a PostgreSQL database"]
fn real_postgres_matches_fallback_for_aggregation_and_federation() {
    assert!(std::env::var_os("KB_TEST_POSTGRES_DSN").is_some());
    let directory = tempfile::tempdir().unwrap();
    let fraud = directory.path().join("fraud");
    let fraud = fraud.to_str().unwrap();
    json(command(&manifest(), true).args(["fraud-init", "--fraud-dir", fraud, "--users", "256"]));
    let queries = [
        "SELECT COUNT(*) AS n FROM remote.accounts",
        "SELECT COUNT(amount) AS n FROM remote.events",
        "SELECT COUNT(amount) AS n FROM remote.events WHERE owner_id > 9000",
        SAME_SOURCE,
        "SELECT l.foreign_spend, l.n AS local_n, r.n AS remote_n FROM
             (SELECT foreign_spend, COUNT(*) AS n FROM fraud.user_behavior GROUP BY foreign_spend) AS l
         JOIN (SELECT category, COUNT(*) AS n FROM remote.accounts GROUP BY category) AS r
             ON l.foreign_spend=r.category ORDER BY l.foreign_spend",
    ];
    for (i, sql) in queries.into_iter().enumerate() {
        let mut args = vec!["sql", "--fraud-dir", fraud, "--query", sql];
        if sql == SAME_SOURCE {
            args.extend(["--params", "[7]"]);
        }
        let optimized = json(command(&manifest(), true).args(&args));
        let reference = json(command(&manifest(), false).args(&args));
        assert_eq!(optimized["rows"], reference["rows"], "{sql}");
        if i < 3 {
            assert_eq!(optimized["rows"][0]["n"], [8192, 6554, 0][i]);
            assert_eq!(optimized["multimodal"]["relational"]["output_rows"], 1);
        }
        if i == 4 {
            let plan = json(
                command(&manifest(), true)
                    .args(&args)
                    .args(["--mode", "plan"]),
            );
            let text = plan["physical_text"].as_str().unwrap();
            for required in ["PostgresQueryExec", "SqliteQueryExec", "JoinExec"] {
                assert!(text.contains(required), "{text}");
            }
        }
    }
}

#[test]
fn optimizer_selects_remote_island_and_preserves_column_permissions() {
    let campaign = manifest().with_file_name("campaign.json");
    let cases: Value =
        serde_json::from_slice(&std::fs::read(manifest().with_file_name("cases.json")).unwrap())
            .unwrap();
    let plan = |sql: &str| {
        json(
            command(&campaign, true)
                .env_remove("KB_TEST_POSTGRES_DSN")
                .env("KB_SQL_ADAPTIVE", "on")
                .args(["sql", "--mode", "plan", "--query", sql]),
        )["physical_text"]
            .as_str()
            .unwrap()
            .to_owned()
    };
    let islands = plan(cases["islands"].as_str().unwrap());
    assert_eq!(islands.matches("PostgresQueryExec").count(), 2, "{islands}");
    assert!(islands.contains("INNER JOIN"), "{islands}");
    let distinct = plan(cases["distinct"].as_str().unwrap());
    assert!(
        !distinct.contains("AggregateExec") && distinct.contains("SUM("),
        "{distinct}"
    );
    let pivot = plan(cases["months"].as_str().unwrap());
    assert!(pivot.contains("SUM(CASE WHEN"), "{pivot}");
    let top = plan(cases["topk"].as_str().unwrap());
    for expected in ["ORDER BY", "LIMIT 5", "SUM(", "MIN(", "MAX("] {
        assert!(top.contains(expected), "{top}");
    }
    assert!(plan(cases["dup"].as_str().unwrap()).contains("AdaptiveKeyJoinExec"));
    for sql in [
        "SELECT COUNT(*) AS n FROM (VALUES (1),(2)) AS d(id) LEFT JOIN remote.sales s ON d.id=s.owner_id",
        "SELECT COUNT(*) AS n FROM (VALUES (1),(2)) AS d(id) JOIN (SELECT region_id AS owner_id FROM remote.sales) s ON d.id=s.owner_id",
        "SELECT COUNT(*) AS n FROM (VALUES (1),(2)) AS d(id) JOIN (SELECT owner_id FROM remote.sales LIMIT 2) s ON d.id=s.owner_id",
    ] {
        assert!(!plan(sql).contains("AdaptiveKeyJoinExec"), "{sql}");
    }
    let tmp = tempfile::tempdir().unwrap();
    let bad = tmp.path().join("bad.json");
    let mut manifest: Value = serde_json::from_slice(&std::fs::read(campaign).unwrap()).unwrap();
    manifest["connections"][0]["tables"][0]["optimizer"]["max_bind_keys"] = serde_json::json!(0);
    std::fs::write(&bad, manifest.to_string()).unwrap();
    assert!(
        !command(&bad, true)
            .arg("catalog")
            .output()
            .unwrap()
            .status
            .success()
    );
}

#[test]
#[ignore = "requires KB_TEST_POSTGRES_DSN and fixtures/federation/postgres.sql"]
fn changing_estimates_only_changes_the_strategy() {
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("profile.json");
    let mut config: Value = serde_json::from_slice(&std::fs::read(manifest()).unwrap()).unwrap();
    let mut seed = 113u32;
    let mut strategies = std::collections::BTreeSet::new();
    for iteration in 0..42 {
        let case = iteration % 7;
        let ndv = [8192, 1, 8192, 100, 5, 8192, 8192][case];
        let max = if case == 2 { 4 } else { 400 };
        config["connections"][0]["tables"][1]["optimizer"] = serde_json::json!({
            "rows":8192,"scan_us":850,"bandwidth_mib_s":80,"rtt_us":15000,"max_bind_keys":max,
            "keys":{"owner_id":{"distinct":ndv,"allow_bind":true}}
        });
        std::fs::write(&path, config.to_string()).unwrap();
        let mut ids = vec!["(NULL::BIGINT)".to_owned()];
        let mut samples = 0;
        let mut valid = 0;
        let mut total = 0;
        if case != 6 {
            for _ in 0..50 {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                let id = [0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 11, 9000, -1, 8192][seed as usize % 15];
                ids.push(format!("({id})"));
                if (2..=8192).contains(&id) {
                    samples += 1;
                    if id % 5 != 0 {
                        valid += 1;
                        total += id % 100;
                    }
                }
            }
        }
        let values = format!("(VALUES {}) AS d(id)", ids.join(","));
        let events = "remote.events e".to_owned();
        let (a, b) = if iteration % 2 == 0 {
            (values, events)
        } else {
            (events, values)
        };
        let sql = format!(
            "SELECT count(*) AS n,count(e.amount) AS nval,sum(e.amount) AS total FROM {a} JOIN {b} ON d.id=e.owner_id WHERE e.owner_id>1"
        );
        let report = json(
            command(&path, true)
                .env("KB_SQL_ADAPTIVE", "on")
                .args(["sql", "--query", &sql]),
        );
        assert_eq!(
            report["rows"],
            serde_json::json!([{"n":samples,"nval":valid,"total":(valid>0).then_some(total)}])
        );
        let strategy = report["multimodal"]["relational"]["decisions"][0]["strategy"]
            .as_str()
            .unwrap();
        strategies.insert(strategy.to_owned());
    }
    for mode in ["budget_scan", "cost_scan", "bind", "empty"] {
        assert!(strategies.contains(mode));
    }
}

#[test]
#[ignore = "requires isolated campaign.sql fixture and KB_TEST_POSTGRES_DSN"]
fn costed_partial_preserves_duplicate_keys_and_nulls() {
    let path = manifest().with_file_name("campaign.json");
    for op in ["SUM", "MIN", "MAX"] {
        let sql = format!(
            "SELECT d.id, {op}(s.amount) AS total FROM (VALUES (7),(7),(8),(NULL::BIGINT)) AS d(id) JOIN remote.sales s ON d.id=s.region_id WHERE s.month_id IN (11,12) GROUP BY d.id ORDER BY d.id"
        );
        let run = |mode: &str| {
            json(command(&path, true).args([
                "sql",
                "--query",
                &sql,
                "--mode",
                mode,
                "--timeout-ms",
                "60000",
            ]))
        };
        let actual = run("costed");
        let reference=json(command(&path,true).args(["sql","--query",&format!("SELECT region_id AS id, {op}(amount) {} AS total FROM remote.sales WHERE region_id IN (7,8) AND month_id IN (11,12) GROUP BY region_id ORDER BY region_id", if op=="SUM" {"* CASE WHEN region_id=7 THEN 2 ELSE 1 END"}else{""}),"--timeout-ms","60000"]));
        assert_eq!(actual["rows"], reference["rows"]);
        assert_eq!(actual["optimization"]["selected"], "global");
        assert!(
            actual["multimodal"]["relational"]["output_rows"]
                .as_u64()
                .unwrap()
                <= 40
        );
    }
    let keyed = "SELECT s.region_id,s.month_id,SUM(s.amount) AS total FROM (VALUES ('r7'),('r7')) d(f) JOIN remote.sales s ON d.f=concat('r',CAST(s.region_id AS VARCHAR)) WHERE s.month_id IN (11,12) GROUP BY s.region_id,s.month_id ORDER BY s.month_id";
    let report = json(command(&path, true).args([
        "sql",
        "--query",
        keyed,
        "--mode",
        "costed",
        "--timeout-ms",
        "60000",
    ]));
    assert_eq!(report["rows"][1]["total"], 425760000);
    assert!(
        report["multimodal"]["relational"]["output_rows"]
            .as_u64()
            .unwrap()
            <= 65
    );
    let sql = "SELECT region_id, SUM(CASE WHEN month_id=12 THEN amount ELSE 0 END) AS sales FROM remote.sales WHERE month_id BETWEEN 11 AND 12 GROUP BY region_id ORDER BY sales DESC LIMIT 1";
    let actual = json(command(&path, true).args([
        "sql",
        "--query",
        sql,
        "--mode",
        "costed",
        "--timeout-ms",
        "60000",
    ]));
    assert_eq!(actual["rows"][0]["sales"], 212880000);
    assert!(
        actual["multimodal"]["relational"]["output_rows"]
            .as_u64()
            .unwrap()
            <= 31
    );
}
