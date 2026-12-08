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
