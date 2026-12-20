use std::{fs, path::Path, process::Command};

use serde_json::{Value, json};
use sha2::{Digest, Sha256};

fn cli(exe: &Path, manifest: &Path, pushdown: bool) -> Command {
    let mut command = Command::new(exe);
    command
        .env("KB_ENGINE_MANIFEST", manifest)
        .env("KB_SQL_PUSHDOWN", if pushdown { "on" } else { "off" });
    command
}

fn report(command: &mut Command) -> Value {
    let output = command.output().unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

#[test]
#[ignore = "requires KB_TEST_CLI pointing to a built kb binary with its native libraries"]
fn independent_plugin_pushes_supported_operations_and_federates() {
    let exe = std::env::var_os("KB_TEST_CLI").expect("set KB_TEST_CLI to the staged CLI");
    let exe = Path::new(&exe).canonicalize().unwrap();
    let dir = tempfile::Builder::new()
        .prefix("外部 SQLite ")
        .tempdir()
        .unwrap();
    let adapter = format!("adapter{}", std::env::consts::EXE_SUFFIX);
    let sha = format!(
        "{:x}",
        Sha256::digest(fs::read(env!("CARGO_BIN_EXE_kb-sqlite-plugin")).unwrap())
    );
    let db = rusqlite::Connection::open(dir.path().join("data.db")).unwrap();
    db.execute_batch(
        "CREATE TABLE items(id INTEGER, points INTEGER);
        INSERT INTO items VALUES (1,12),(2,NULL),(3,40),(4,30),(5,NULL);
        CREATE TABLE labels(id INTEGER, category INTEGER);
        INSERT INTO labels VALUES (1, 30), (3, 70), (4, 70), (5, 70);",
    )
    .unwrap();
    drop(db);
    let path = dir.path().join("manifest.json");
    let mut manifest = json!({"version": 1, "connections": [{
        "name": "sample", "driver": "process", "plugin": {
            "protocol": 1, "executable": adapter, "sha256": sha, "dialect": "sqlite",
            "args": ["data.db"], "capabilities": ["projection", "integer_filter", "count", "integer_group_by", "same_connection_inner_equi_join"],
        }, "tables": [
            {"name": "items", "schema": "main", "table": "items", "columns": ["id", "points"]},
            {"name": "labels", "schema": "main", "table": "labels", "columns": ["id", "category"]},
        ],
    }]});
    fs::write(&path, manifest.to_string()).unwrap();

    let catalog = report(cli(&exe, &path, true).arg("catalog"));
    let catalog = catalog.to_string();
    assert!(catalog.contains("sample.items") && catalog.contains("External Plugin"));
    assert!(!catalog.contains(&adapter) && !catalog.contains("data.db"));
    let query = [
        "sql",
        "--query",
        "SELECT COUNT(points) AS n FROM sample.items WHERE id >= $1",
        "--params",
        "[2]",
    ];
    let plan = report(cli(&exe, &path, true).args(query).args(["--mode", "plan"]));
    let physical = plan["physical_text"].as_str().unwrap();
    for text in ["ExternalQueryExec", "COUNT(", "WHERE", "?1"] {
        assert!(physical.contains(text), "{physical}");
    }

    fs::copy(
        env!("CARGO_BIN_EXE_kb-sqlite-plugin"),
        dir.path().join(&adapter),
    )
    .unwrap();
    let pushed = report(cli(&exe, &path, true).args(query));
    let fallback = report(cli(&exe, &path, false).args(query));
    assert_eq!(pushed["rows"], json!([{"n": 2}]));
    assert_eq!(pushed["rows"], fallback["rows"]);
    assert_eq!(pushed["multimodal"]["relational"]["output_rows"], 1);
    assert_eq!(fallback["multimodal"]["relational"]["output_rows"], 5);
    let bare_count = ["sql", "--query", "SELECT COUNT(*) AS n FROM sample.items"];
    let baseline = report(cli(&exe, &path, false).args(bare_count));
    assert_eq!(baseline["rows"], json!([{"n": 5}]));
    assert_eq!(baseline["multimodal"]["relational"]["output_rows"], 5);

    let join = [
        "sql",
        "--query",
        "SELECT l.category, COUNT(i.points) AS n FROM sample.items i JOIN sample.labels l ON i.id=l.id WHERE i.id >= 2 GROUP BY l.category",
    ];
    let pushed = report(cli(&exe, &path, true).args(join));
    assert_eq!(pushed["rows"], json!([{"category": 70, "n": 2}]));
    assert_eq!(
        pushed["rows"],
        report(cli(&exe, &path, false).args(join))["rows"]
    );
    assert_eq!(pushed["multimodal"]["relational"]["native_requests"], 1);

    // No plugin-specific code in the host. Both advertised execution support
    // and a column opt-in are required to exchange a list of join keys.
    let keyed = [
        "sql",
        "--query",
        "SELECT COUNT(*) AS n FROM (VALUES (1),(1),(NULL)) AS d(id) JOIN sample.items i ON i.id=d.id",
    ];
    manifest["connections"][0]["tables"][0]["optimizer"] = json!({
        "rows":5,"scan_us":1000,"bandwidth_mib_s":10,"rtt_us":500,"max_bind_keys":8,
        "keys":{"id":{"distinct":5,"lookup_us":20,"allow_bind":true}}
    });
    fs::write(&path, manifest.to_string()).unwrap();
    let unadvertised = report(cli(&exe, &path, true).args(keyed));
    assert_eq!(unadvertised["multimodal"]["relational"]["output_rows"], 5);
    let caps = &mut manifest["connections"][0]["plugin"]["capabilities"];
    caps.as_array_mut()
        .unwrap()
        .push(json!("parameterized_keys"));
    caps.as_array_mut().unwrap().push(json!("integer_extrema"));
    fs::write(&path, manifest.to_string()).unwrap();
    let bound = report(cli(&exe, &path, true).args(keyed));
    assert_eq!(bound["rows"], json!([{"n":2}]));
    assert_eq!(bound["multimodal"]["relational"]["output_rows"], 1);
    assert_eq!(
        bound["multimodal"]["relational"]["decisions"][0]["strategy"],
        "bind"
    );
    let extrema = report(cli(&exe, &path, true).args([
        "sql",
        "--query",
        "SELECT MIN(points) AS lo, MAX(points) AS hi FROM sample.items",
    ]));
    assert_eq!(extrema["rows"], json!([{"lo":12,"hi":40}]));
    assert_eq!(extrema["multimodal"]["relational"]["output_rows"], 1);
    let dense=report(cli(&exe,&path,true).args(["sql","--query","SELECT COUNT(*) AS n FROM (VALUES (1),(2),(3),(4),(5)) AS d(id) JOIN sample.items i ON i.id=d.id"]));
    assert_eq!(
        dense["multimodal"]["relational"]["decisions"][0]["strategy"],
        "cost_scan"
    );
    manifest["connections"][0]["tables"][0]["optimizer"]["keys"]["id"]["allow_bind"] = json!(false);
    fs::write(&path, manifest.to_string()).unwrap();
    let blocked = report(cli(&exe, &path, true).args(keyed));
    assert_eq!(blocked["multimodal"]["relational"]["output_rows"], 5);
    assert_eq!(blocked["rows"], bound["rows"]);
    let fraud = dir.path().join("fraud");
    let fraud = fraud.to_str().unwrap();
    report(cli(&exe, &path, true).args(["fraud-init", "--fraud-dir", fraud, "--users", "256"]));
    let federation = [
        "sql",
        "--fraud-dir",
        fraud,
        "--query",
        "SELECT l.n AS local_count, p.n AS plugin_count FROM (SELECT COUNT(*) n FROM fraud.user_behavior) l CROSS JOIN (SELECT COUNT(*) n FROM sample.items) p",
    ];
    let pushed = report(cli(&exe, &path, true).args(federation));
    assert_eq!(
        pushed["rows"],
        json!([{"local_count": 255, "plugin_count": 5}])
    );
    assert_eq!(
        pushed["rows"],
        report(cli(&exe, &path, false).args(federation))["rows"]
    );

    manifest["connections"][0]["plugin"]["capabilities"] = json!(["projection", "integer_filter"]);
    fs::write(&path, manifest.to_string()).unwrap();
    let plan = report(cli(&exe, &path, true).args(query).args(["--mode", "plan"]));
    let physical = plan["physical_text"].as_str().unwrap();
    for text in ["ExternalQueryExec", "AggregateExec", "WHERE"] {
        assert!(physical.contains(text), "{physical}");
    }
    assert_eq!(
        report(cli(&exe, &path, true).args(query))["rows"],
        fallback["rows"]
    );

    manifest["connections"][0]["plugin"]["sha256"] = json!("0".repeat(64));
    fs::write(&path, manifest.to_string()).unwrap();
    let error = cli(&exe, &path, true).args(query).output().unwrap();
    assert!(!error.status.success());
    assert!(String::from_utf8_lossy(&error.stderr).contains("checksum mismatch"));
}
