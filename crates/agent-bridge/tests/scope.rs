use kb_agent_bridge::{Profile, call, list_tools};
use serde_json::{Value, json};
use std::{fs, path::Path};

fn profile(dir: &Path, scope: &str, actor: &str, write: bool, excerpt: bool) -> Profile {
    fs::write(
        dir.join(".knowledge-workspace"),
        "hetero-knowledge-base/workspace-v1\n",
    )
    .unwrap();
    let path = dir.join(format!("{scope}-{actor}.json"));
    fs::write(
        &path,
        json!({"version":1,"workspace_id":"demo","scope_id":scope,"principal_id":actor,
        "data_dir":dir,"allow_write":write,"allow_excerpts":excerpt})
        .to_string(),
    )
    .unwrap();
    Profile::load(&path).unwrap()
}
async fn issue(p: &Profile, kind: &str, args: Value) -> anyhow::Result<Value> {
    call(p, None, kind, &args).await
}

#[tokio::test]
async fn scopes_retries_update_and_retract() {
    let tmp = tempfile::tempdir().unwrap();
    let a = profile(tmp.path(), "group1", "alice", true, true);
    let g = profile(tmp.path(), "group2", "alice", true, true);
    let b = profile(tmp.path(), "group1", "bob", true, false);
    let ro = profile(tmp.path(), "group1", "guest", false, false);
    assert!(list_tools(&ro).iter().all(|t| !matches!(
        t["name"].as_str(),
        Some("apply_knowledge_change" | "query_sql" | "query_knowledge")
    )));
    assert!(!tmp.path().join("agent-records.sqlite3").exists());
    let mut draft = json!({"kind":"record.put","record_id":"linux-report","idempotency_key":"run-1","expected_revision":0,"text":"synthetic release note v1","evidence":[]});
    assert!(
        issue(&ro, "apply_knowledge_change", draft.clone())
            .await
            .is_err()
    );
    let r = issue(&a, "apply_knowledge_change", draft.clone())
        .await
        .unwrap();
    assert_eq!(r["revision"], 1);
    assert_eq!(
        issue(&a, "apply_knowledge_change", draft.clone())
            .await
            .unwrap()["job_id"],
        r["job_id"]
    );
    assert_eq!(
        issue(&a, "get_job", json!({"job_id":r["job_id"]}))
            .await
            .unwrap()["object_id"],
        r["object_id"]
    );
    assert!(
        issue(&g, "get_job", json!({"job_id":r["job_id"]}))
            .await
            .is_err()
    );
    draft["text"] = json!("replacement");
    assert_eq!(
        issue(&a, "apply_knowledge_change", draft.clone())
            .await
            .unwrap_err()
            .to_string(),
        "conflict"
    );
    assert_eq!(
        issue(&g, "search_knowledge", json!({"query":"synthetic"}))
            .await
            .unwrap()["citations"],
        json!([])
    );
    let locator = issue(&b, "search_knowledge", json!({"query":"synthetic"}))
        .await
        .unwrap();
    assert_eq!(locator["citations"][0]["object_id"], r["object_id"]);
    assert!(!locator.to_string().contains("synthetic release"));
    let pin = json!({"object_id":r["object_id"],"file_version":1});
    assert_eq!(
        issue(&a, "get_evidence", pin.clone()).await.unwrap()["text"],
        "synthetic release note v1"
    );
    assert!(issue(&g, "get_evidence", pin.clone()).await.is_err());
    assert!(
        issue(
            &a,
            "search_knowledge",
            json!({"query":"linux","workspace_id":"other"})
        )
        .await
        .is_err()
    );
    assert!(
        issue(&a, "get_catalog", json!({"data_dir":"other"}))
            .await
            .is_err()
    );
    draft["expected_revision"] = json!(1);
    draft["idempotency_key"] = json!("run-2");
    assert!(
        issue(&b, "apply_knowledge_change", draft.clone())
            .await
            .is_err()
    );
    assert_eq!(
        issue(&a, "apply_knowledge_change", draft).await.unwrap()["revision"],
        2
    );
    assert_eq!(
        issue(&a, "get_evidence", pin)
            .await
            .unwrap_err()
            .to_string(),
        "stale_evidence"
    );
    let retract = json!({"kind":"record.retract","record_id":"linux-report","expected_revision":2,"idempotency_key":"remove-1"});
    assert_eq!(
        issue(&a, "apply_knowledge_change", retract.clone())
            .await
            .unwrap()["revision"],
        3
    );
    assert_eq!(
        issue(&a, "apply_knowledge_change", retract).await.unwrap()["revision"],
        3
    );
    assert_eq!(
        issue(&a, "search_knowledge", json!({"query":"replacement"}))
            .await
            .unwrap()["citations"],
        json!([])
    );
}

#[test]
fn insufficient_grants_reject_sql_or_llm() {
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("unsafe.json");
    fs::write(
        tmp.path().join(".knowledge-workspace"),
        "hetero-knowledge-base/workspace-v1\n",
    )
    .unwrap();
    for (whole, excerpts) in [(true, false), (false, true), (false, false)] {
        fs::write(&path,json!({"version":1,"workspace_id":"test","scope_id":"a","principal_id":"b",
            "data_dir":tmp.path(),"allow_sql":true,"whole_workspace":whole,"allow_excerpts":excerpts}).to_string()).unwrap();
        assert!(Profile::load(&path).is_err());
    }
}
