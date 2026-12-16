use std::{fs, path::Path, process::Command};

#[test]
fn verified_citations_source_changes_and_restore() -> anyhow::Result<()> {
    let temp = tempfile::tempdir()?;
    let data = temp.path().join("workspace");
    let a = temp.path().join("team");
    let b = temp.path().join("personal");
    fs::create_dir(&a)?;
    fs::create_dir(&b)?;
    fs::write(a.join("note.txt"), "Team document version one.")?;
    fs::write(b.join("note.txt"), "Private marker.")?;
    let ingest = |dir: &Path| {
        run(
            &[
                "ingest",
                "--embedding",
                "test",
                "--root",
                dir.to_str().unwrap(),
            ],
            &data,
        )
    };
    let src = ingest(&a)["source_id"].as_str().unwrap().to_owned();
    ingest(&b);
    {
        use std::io::Write;
        use std::process::Stdio;
        let mut worker = Command::new(env!("CARGO_BIN_EXE_kb"))
            .arg("__mcp-query")
            .arg(&data)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()?;
        let query = serde_json::json!({"sql":"SELECT upper(path) AS location FROM knowledge.objects WHERE kind='chunk' ORDER BY location","params":[],"plan":false,"remote":true});
        worker
            .stdin
            .take()
            .unwrap()
            .write_all(&serde_json::to_vec(&query)?)?;
        let response = worker.wait_with_output()?;
        assert!(
            response.status.success(),
            "{}",
            String::from_utf8_lossy(&response.stderr)
        );
        let value: serde_json::Value = serde_json::from_slice(&response.stdout)?;
        let rows = value["rows"].as_array().unwrap();
        assert_eq!(rows.len(), 2);
        for row in rows {
            let uri = row["location"].as_str().unwrap();
            assert!(uri.starts_with("KB://SOURCE-") && uri.ends_with("/NOTE.TXT"));
        }
    }
    let result = run(
        &[
            "sql",
            "--query",
            "SELECT object_id,file_version FROM knowledge.current_objects WHERE kind='chunk' AND excerpt LIKE 'Team%'",
        ],
        &data,
    );
    let id = result["rows"][0]["object_id"].as_str().unwrap();
    let evidence = || {
        run(
            &["evidence", "--object-id", id, "--file-version", "1"],
            &data,
        )
    };
    assert_eq!(evidence()["status"], "current");
    let count = |table: &str, where_clause: &str| {
        run(
            &[
                "sql",
                "--query",
                &format!("SELECT COUNT(*) AS n FROM knowledge.{table} WHERE {where_clause}"),
            ],
            &data,
        )["rows"][0]["n"]
            .as_i64()
            .unwrap()
    };
    fs::write(a.join("note.txt"), "Team document version two.")?;
    assert_eq!(count("objects", "kind='chunk'"), 2);
    assert_eq!(count("current_objects", "kind='chunk'"), 1);
    let stale = evidence();
    assert_eq!(stale["status"], "stale");
    assert!(stale.get("text").is_none());
    let q = format!(
        "WITH hits(id) AS (VALUES ('{id}')) SELECT o.excerpt FROM hits LEFT JOIN knowledge.current_objects AS o ON o.object_id=hits.id"
    );
    assert!(run(&["sql", "--query", &q], &data)["rows"][0]["excerpt"].is_null());
    ingest(&a);
    assert_ne!(evidence()["status"], "current");
    let stats = run(&["status"], &data);
    assert_eq!(stats["vector_build"]["encoded"], 1);
    assert_eq!(stats["vector_build"]["reused"], 1);
    run(
        &["source-set", "--source-id", &src, "--enabled", "no"],
        &data,
    );
    assert_eq!(count("objects", "kind='chunk'"), 1);
    let vectors = "SELECT COUNT(*) AS n FROM VECTOR_TABLE (knowledge.chunks QUERY TEXT ('Team') TOP 100) AS v";
    assert_eq!(run(&["sql", "--query", vectors], &data)["rows"][0]["n"], 1);
    run(
        &["source-set", "--source-id", &src, "--enabled", "yes"],
        &data,
    );
    assert_eq!(count("current_objects", "kind='chunk'"), 2);
    let backup = temp.path().join("backup");
    run(&["backup", "--backup-dir", backup.to_str().unwrap()], &data);
    let restored = temp.path().join("restored");
    run(
        &["restore", "--backup-dir", backup.to_str().unwrap()],
        &restored,
    );
    assert_eq!(
        run(&["sql", "--query", vectors], &restored)["rows"][0]["n"],
        2
    );
    let rejected = temp.path().join("corrupted-restore");
    fs::write(backup.join(".knowledge-workspace"), "corrupted test copy")?;
    let restore = Command::new(env!("CARGO_BIN_EXE_kb"))
        .arg("restore")
        .arg("--backup-dir")
        .arg(&backup)
        .arg("--data-dir")
        .arg(&rejected)
        .output()?;
    assert!(!restore.status.success() && !rejected.exists());
    run(&["source-remove", "--source-id", &src], &data);
    assert_eq!(
        run(&["sources"], &data)["sources"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(run(&["sql", "--query", vectors], &data)["rows"][0]["n"], 1);
    assert_eq!(
        fs::read_to_string(a.join("note.txt"))?,
        "Team document version two."
    );
    fs::remove_file(b.join("note.txt"))?;
    assert_eq!(count("current_objects", "kind='chunk'"), 0);
    Ok(())
}

fn run(arguments: &[&str], data: &Path) -> serde_json::Value {
    let output = Command::new(env!("CARGO_BIN_EXE_kb"))
        .args(arguments)
        .arg("--data-dir")
        .arg(data)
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
fn directory_import_and_queries_survive_process_restart() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("原始文档");
    fs::create_dir(&root).unwrap();
    let document = "# Design\nUse group_by_root for parameter batches.\n";
    fs::write(root.join("design.md"), document).unwrap();
    fs::write(root.join("planner.rs"), "pub fn group_by_root() {}\n").unwrap();
    fs::write(
        root.join(".env"),
        "ATLAS_PORT=NEVER_INDEX_THIS_SECRET\n# PRIVATE_COMMENT",
    )
    .unwrap();
    let data = temp.path().join("索引 workspace");
    let imported = run(
        &[
            "ingest",
            "--root",
            root.to_str().unwrap(),
            "--embedding",
            "test",
        ],
        &data,
    );
    // Hidden configuration contributes only the projected variable names.
    assert_eq!(imported["scan"]["indexed"], 3);
    let chunks = run(
        &[
            "sql",
            "--query",
            "SELECT object_id, excerpt FROM knowledge.current_objects WHERE kind='chunk'",
        ],
        &data,
    );
    let config = chunks["rows"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| {
            r["excerpt"]
                .as_str()
                .is_some_and(|s| s.contains("ATLAS_PORT"))
        })
        .expect("environment variable name is searchable");
    let read = run(
        &[
            "evidence",
            "--object-id",
            config["object_id"].as_str().unwrap(),
            "--file-version",
            "1",
        ],
        &data,
    );
    assert_eq!(read["status"], "current");
    assert!(read["text"].as_str().unwrap().contains("ATLAS_PORT"));
    for response in [&chunks, &read] {
        assert!(!response.to_string().contains("NEVER_INDEX_THIS_SECRET"));
        assert!(!response.to_string().contains("PRIVATE_COMMENT"));
    }
    let search = run(&["search", "group_by_root", "--top-k", "2"], &data);
    assert!(
        search["evidence"]
            .as_array()
            .unwrap()
            .iter()
            .any(|e| e["kind"] == "symbol")
    );
    assert!(
        search["evidence"]
            .as_array()
            .unwrap()
            .iter()
            .all(|e| e["source"]["file_hash"].as_str().is_some())
    );
    let unchanged = run(&["ingest", "--root", root.to_str().unwrap()], &data);
    assert_eq!(unchanged["reused_generation"], true);
    assert_eq!(imported["generation"], unchanged["generation"]);
    assert_eq!(run(&["status"], &data)["files"], 3);
    assert_eq!(
        fs::read_to_string(root.join("design.md")).unwrap(),
        document
    );
    let baseline = run(&["search", "group_by_root", "--baseline"], &data);
    assert_eq!(baseline["graph_batches"], 0);
}
