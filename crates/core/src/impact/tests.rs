use super::*;
use crate::{ingest, ingestion::ScanOptions};
use std::fs;

#[test]
fn proposed_experiments_require_matching_evidence() {
    let row = |line: usize, file: &str, role, name: &str, text: &str| Site {
        role,
        file: file.into(),
        line,
        owner: Some("Worker".into()),
        value: json!({"symbol":name,"source_id":"source","excerpt":text}),
    };
    let mut rows = vec![
        row(
            10,
            "a",
            "owner_context",
            "Worker",
            "LWLockRelease(c->lock);",
        ),
        row(
            30,
            "a",
            "owner_context",
            "Worker",
            "if (!LWLockConditionalAcquire(c->lock, X))",
        ),
        row(50, "a", "possible_write", "pages", "c->pages = 0;"),
    ];
    let probes = |sites: &[Site]| probes::propose(sites, "Worker", Some("pages"));
    assert_eq!(probes(&rows)[0]["evidence"], json!([0, 1, 2]));
    rows[1].value["excerpt"] = json!("LWLockAcquire(c->other, X);");
    assert!(probes(&rows).is_empty());
    rows[1].value["excerpt"] = json!("if (early) continue;");
    assert_eq!(probes(&rows)[0]["kind"], "possible_skipped_write");
    rows[2].file = "b".into();
    assert!(probes(&rows).is_empty());
    let mut switch = vec![
        row(1, "a", "owner_context", "Worker", "case ONE:"),
        row(2, "a", "owner_context", "Worker", "case TWO:"),
        row(3, "b", "reference", "THREE", "make(THREE);"),
    ];
    assert_eq!(
        probes::propose(&switch, "Worker", Some("THREE"))[0]["kind"],
        "verify_switch_coverage"
    );
    switch.push(row(4, "a", "case", "THREE", "case THREE:"));
    assert!(probes::propose(&switch, "Worker", Some("THREE")).is_empty());
}

#[test]
fn excludes_comments_strings_shadow_names_and_comparisons() {
    let text = masked("/* x\nAdvance() */ \"Advance()\"; // Advance()\nAdvanceFast();");
    assert!(occurrence(&text, "Advance").is_none());
    assert_eq!(
        occurrence("obj->pages == 0", "pages").unwrap().1,
        "reference"
    );
    assert_eq!(
        occurrence("obj->pages[i] -= n", "pages").unwrap().1,
        "possible_write"
    );
    assert_eq!(occurrence("case READY:", "READY").unwrap().1, "case");
    assert!(identifier("_advance2"));
    assert!(!identifier("or NEAR(x)"));
    assert!(!identifier("3rd"));
}

#[tokio::test]
async fn tracks_callers_state_and_versioned_history_without_stale_expansion() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let data = tmp.path().join("index");
    let root = tmp.path().join("input");
    fs::create_dir(&root)?;
    let caller = root.join("checkpoint.cpp");
    fs::write(
        root.join("store.cpp"),
        "void Advance(int n) { ctx->pages -= n; }\n",
    )?;
    fs::write(
        &caller,
        "void Checkpoint() {\n if (ctx->pages > 0) Advance(1);\n}\n",
    )?;
    fs::write(
        root.join("service.cpp"),
        "void Service() { Checkpoint(); }\n",
    )?;
    fs::write(
        root.join("noise.cpp"),
        "void Unrelated() { log(\"Advance()\"); }\n",
    )?;
    fs::write(root.join("history.md"), "Advance changed in release 2\n")?;
    ingest(&data, &root, ScanOptions::default()).await?;
    let report = analyze(&data, "Advance", Some("pages"))?;
    let rows = report["evidence"].as_array().unwrap();
    assert!(
        rows.iter()
            .any(|s| s["role"] == "possible_write" && s["owner"] == "Advance")
    );
    assert!(rows.iter().any(|s| s["role"] == "document_or_history"));
    assert!(
        rows.iter()
            .any(|s| s["role"] == "definition" && s["symbol"] == "Advance")
    );
    assert!(
        rows.iter()
            .any(|s| s["role"] == "possible_call" && s["owner"] == "Service")
    );
    assert_eq!(report["expanded_callers"], json!(["Checkpoint"]));
    assert!(!report.to_string().contains("noise.cpp"));
    for s in rows {
        let proof = crate::workspace::evidence(
            &data,
            s["object_id"].as_str().unwrap(),
            s["file_version"].as_i64(),
        )?;
        let text = proof.text.unwrap();
        let range = s["excerpt_start_byte"].as_u64().unwrap() as usize
            ..s["excerpt_end_byte"].as_u64().unwrap() as usize;
        assert_eq!(&text[range], s["excerpt"].as_str().unwrap());
    }
    fs::write(&caller, "void Checkpoint() {}")?;
    let stale = analyze(&data, "Advance", None)?;
    assert_eq!(stale["stale_files"], 1);
    assert_eq!(stale["expanded_callers"], json!([]));
    assert!(!stale.to_string().contains("Checkpoint"));
    Ok(())
}
