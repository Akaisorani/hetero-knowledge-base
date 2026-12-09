use std::{
    fs,
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};

use super::*;

const QUOTE: &str = "Orchid Unit works with Comet Lab.";
const DOMAIN: &str = "设施部门称联调组织为共测单位。";

struct Fixture {
    scratch: tempfile::TempDir,
    source: PathBuf,
    workspace: PathBuf,
    key: PathBuf,
    profile: Profile,
    domain_configured: bool,
}

impl Fixture {
    fn new() -> Self {
        let scratch = tempfile::tempdir().unwrap();
        let source = scratch.path().join("private-selected-source");
        let workspace = scratch.path().join("private-workspace");
        let key = scratch.path().join("key.txt");
        fs::create_dir(&source).unwrap();
        fs::write(&key, "fixture-token").unwrap();
        Self {
            scratch,
            source,
            workspace,
            key,
            profile: Profile(format!("test-{}", uuid::Uuid::new_v4().simple())),
            domain_configured: false,
        }
    }

    /// Each invocation has its own planner response and synthetic extraction endpoint.
    /// The returned count excludes the metadata-only planning request.
    fn agent(
        &self,
        role: &str,
        action: &'static str,
        options: &[&str],
        invalid_batch: Option<usize>,
    ) -> (Output, usize) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let done = Arc::new(AtomicBool::new(false));
        let stopped = done.clone();
        let domain = self.domain_configured.then_some(DOMAIN);
        let server = std::thread::spawn(move || {
            let mut batches = 0;
            loop {
                let (socket, _) = listener.accept().unwrap();
                if stopped.load(Ordering::Acquire) {
                    return batches;
                }
                let (socket, _, _, body) = read_request(socket);
                let contents = body["messages"][1]["content"].as_str().unwrap();
                assert!(!contents.contains("private-selected-source"));
                assert!(!contents.contains("private-workspace"));
                assert!(!contents.contains("UNSELECTED_SOURCE"));
                let input: Value = serde_json::from_str(contents).unwrap();
                assert_eq!(input["domain_context"].as_str(), domain);
                let draft = if let Some(objects) = input["objects"].as_array() {
                    batches += 1;
                    assert!(!objects.is_empty() && objects.len() <= 2);
                    let records = objects.iter().map(|object| {
                        assert_eq!(object.as_object().unwrap().len(), 2);
                        assert!(object["text"].as_str().unwrap().contains(QUOTE));
                        let relation_quote = if invalid_batch == Some(batches) { "invented quote" } else { QUOTE };
                        json!({
                            "object_id": object["object_id"], "entities":[
                                {"name":"Orchid Unit","kind":"organization","quote":QUOTE,"confidence":1.0},
                                {"name":"Comet Lab","kind":"organization","quote":QUOTE,"confidence":0.8}],
                            "relations":[{"subject":"Orchid Unit","predicate":"works with","object":"Comet Lab","quote":relation_quote,"confidence":0.9}],
                        })
                    }).collect::<Vec<_>>();
                    json!({"objects":records})
                } else {
                    assert!(!contents.contains("Orchid") && !contents.contains("private-note"));
                    assert!(
                        input["allowed_actions"]
                            .as_array()
                            .unwrap()
                            .iter()
                            .any(|allowed| allowed == action)
                    );
                    if !input["workspace_state"].is_null() {
                        assert!(input["workspace_state"].get("pending_generation").is_some());
                        assert!(input["workspace_state"]["files"].is_number());
                    }
                    json!({"action":action, "reason":"fixture decision"})
                };
                reply(socket, "200 OK", &chat(&draft.to_string()));
            }
        });
        let base = format!("http://{addr}/v1");
        let mut args = vec![
            "index-agent",
            "--role",
            role,
            "--instruction",
            "perform selected operation",
            "--root",
            self.source.to_str().unwrap(),
            "--data-dir",
            self.workspace.to_str().unwrap(),
            "--api-url",
            &base,
            "--protocol",
            "chat_completions",
            "--model",
            "test-llm",
            "--key-file",
            self.key.to_str().unwrap(),
            "--timeout-ms",
            "15000",
        ];
        args.extend(options);
        let output = self.profile.run(&args, None);
        done.store(true, Ordering::Release);
        let _ = TcpStream::connect(addr);
        (output, server.join().unwrap())
    }

    fn facts(&self) -> Value {
        self.profile.report(
            &["facts", "--data-dir", self.workspace.to_str().unwrap()],
            None,
        )
    }
}

fn success(output: Output) -> Value {
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

fn failure(output: Output, expected: &str) {
    assert!(!output.status.success());
    let error = String::from_utf8_lossy(&output.stderr);
    assert!(error.contains(expected), "{error}");
}

#[test]
fn preview_ingest_extract_resume_and_maintain_a_scoped_source() {
    let mut fixture = Fixture::new();
    for i in 0..3 {
        fs::write(
            fixture.source.join(format!("private-note-{i}.md")),
            format!("{QUOTE} Item {i}."),
        )
        .unwrap();
    }
    let plan = success(
        fixture
            .agent("ingest", "ingest", &["--extensions", "md"], None)
            .0,
    );
    assert_eq!(plan["preview"]["selected_files"], 3);
    assert!(!plan.to_string().contains(QUOTE));
    assert!(!fixture.workspace.exists());
    fixture.profile.report(
        &[
            "agent-context",
            "--mode",
            "save",
            "--data-dir",
            fixture.workspace.to_str().unwrap(),
        ],
        Some(DOMAIN),
    );
    fixture.domain_configured = true;
    let ingest = success(
        fixture
            .agent(
                "ingest",
                "ingest",
                &[
                    "--mode",
                    "run",
                    "--expect-action",
                    "ingest",
                    "--embedding",
                    "test",
                    "--extensions",
                    "md",
                ],
                None,
            )
            .0,
    );
    assert_eq!(ingest["result"]["scan"]["added"], 3);
    // Register a second source to verify the extraction request only exports one root.
    let other = fixture.scratch.path().join("other");
    fs::create_dir(&other).unwrap();
    fs::write(other.join("other.md"), "UNSELECTED_SOURCE").unwrap();
    fixture.profile.report(
        &[
            "ingest",
            "--root",
            other.to_str().unwrap(),
            "--data-dir",
            fixture.workspace.to_str().unwrap(),
        ],
        None,
    );

    let (plan, batches) = fixture.agent("build", "extract_facts", &[], None);
    let preview = success(plan);
    assert_eq!(batches, 0);
    assert_eq!(preview["preview"]["objects"], 3);
    assert_eq!(preview["preview"]["batches"], 2);
    assert!(!preview.to_string().contains(QUOTE));
    let (denied, batches) = fixture.agent("build", "extract_facts", &["--mode", "run"], None);
    failure(denied, "--share-excerpts yes");
    assert_eq!(batches, 0);
    assert!(fixture.facts()["entities"].as_array().unwrap().is_empty());
    let args = [
        "--mode",
        "run",
        "--expect-action",
        "extract_facts",
        "--share-excerpts",
        "yes",
    ];
    let (invalid, batches) = fixture.agent("build", "extract_facts", &args, Some(2));
    failure(invalid, "2 objects committed");
    assert_eq!(batches, 2);
    assert_eq!(fixture.facts()["relations"].as_array().unwrap().len(), 2);
    let (retried, batches) = fixture.agent("build", "extract_facts", &args, None);
    assert_eq!(success(retried)["result"]["objects"], 1);
    assert_eq!(batches, 1);
    let facts = fixture.facts();
    assert_eq!(facts["relations"].as_array().unwrap().len(), 3);
    assert_eq!(facts["relations"][0]["evidence"]["quote"], QUOTE);
    assert_eq!(facts["relations"][0]["evidence"]["model"], "test-llm");
    let (again, batches) = fixture.agent("build", "extract_facts", &args, None);
    assert_eq!(success(again)["result"]["objects"], 0);
    assert_eq!(batches, 0);
    for i in 0..3 {
        assert_eq!(
            fs::read_to_string(fixture.source.join(format!("private-note-{i}.md"))).unwrap(),
            format!("{QUOTE} Item {i}.")
        );
    }

    fs::write(
        fixture.source.join("private-note-0.md"),
        "Edited source without original evidence",
    )
    .unwrap();
    fs::remove_file(fixture.source.join("private-note-1.md")).unwrap();
    fs::write(fixture.source.join("new.txt"), "Added source").unwrap();
    let maintain = [
        "--mode",
        "run",
        "--expect-action",
        "rescan",
        "--extensions",
        "all",
    ];
    failure(
        fixture.agent("maintain", "repair", &maintain, None).0,
        "expected rescan",
    );
    let rescan = success(fixture.agent("maintain", "rescan", &maintain, None).0);
    assert_eq!(rescan["result"]["scan"]["added"], 1);
    assert_eq!(rescan["result"]["scan"]["updated"], 1);
    assert_eq!(rescan["result"]["scan"]["deleted"], 1);
    assert_eq!(fixture.facts()["relations"].as_array().unwrap().len(), 1);
    let again = success(fixture.agent("maintain", "rescan", &maintain, None).0);
    assert_eq!(again["result"]["reused_generation"], true);
}
