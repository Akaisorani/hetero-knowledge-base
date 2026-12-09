#![cfg(windows)]

use std::{
    io::{BufRead, BufReader, Read, Write},
    net::{TcpListener, TcpStream},
    process::{Command, Output, Stdio},
    time::Duration,
};

use serde_json::{Value, json};

struct Profile(String);

impl Profile {
    fn run(&self, args: &[&str], input: Option<&str>) -> Output {
        let mut command = Command::new(env!("CARGO_BIN_EXE_kb"));
        command
            .args(args)
            .env("KB_LLM_PROFILE", &self.0)
            .env("KB_SQL_PUSHDOWN", "on")
            .env_remove("KB_ENGINE_MANIFEST");
        for name in [
            "DEEPSEEK_API_KEY",
            "KB_LLM_API_KEY",
            "KB_LLM_API_URL",
            "KB_LLM_MODEL",
            "KB_LLM_PROTOCOL",
        ] {
            command.env_remove(name);
        }
        let mut child = command
            .stdin(if input.is_some() {
                Stdio::piped()
            } else {
                Stdio::null()
            })
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        if let Some(input) = input {
            child
                .stdin
                .take()
                .unwrap()
                .write_all(input.as_bytes())
                .unwrap();
        }
        child.wait_with_output().unwrap()
    }

    fn report(&self, args: &[&str], input: Option<&str>) -> Value {
        let output = self.run(args, input);
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        assert!(!String::from_utf8_lossy(&output.stdout).contains("fixture-token"));
        serde_json::from_slice(&output.stdout).unwrap()
    }
}

impl Drop for Profile {
    fn drop(&mut self) {
        self.run(&["llm-config", "--mode", "remove"], None);
    }
}

fn receive(listener: &TcpListener) -> (TcpStream, String, Vec<String>, Value) {
    read_request(listener.accept().unwrap().0)
}

fn read_request(mut socket: TcpStream) -> (TcpStream, String, Vec<String>, Value) {
    socket
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    let mut reader = BufReader::new(&mut socket);
    let mut start = String::new();
    reader.read_line(&mut start).unwrap();
    let mut size = None;
    let mut headers = vec![];
    loop {
        let mut header = String::new();
        assert_ne!(reader.read_line(&mut header).unwrap(), 0);
        let header = header.trim_end();
        if header.is_empty() {
            break;
        }
        if let Some(value) = header.strip_prefix("content-length: ") {
            size = Some(value.parse::<usize>().unwrap());
        }
        headers.push(header.to_owned());
    }
    let mut body = vec![0; size.unwrap()];
    reader.read_exact(&mut body).unwrap();
    (
        socket,
        start.trim_end().into(),
        headers,
        serde_json::from_slice(&body).unwrap(),
    )
}

#[path = "llm_config/index_agent.rs"]
mod index_agent;

fn reply(mut socket: TcpStream, status: &str, body: &Value) {
    let body = body.to_string();
    write!(socket, "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).unwrap();
}

#[test]
fn saved_profile_supports_all_wire_protocols_without_returning_the_key() {
    let profile = Profile(format!("test-{}", uuid::Uuid::new_v4().simple()));
    assert_eq!(profile.report(&["llm-config"], None)["has_key"], false);
    let protocols = [
        (
            "chat_completions",
            "/v1/chat/completions",
            "authorization: Bearer fixture-token",
            json!({"choices":[{"finish_reason":"stop","message":{"content":"{\"ok\":true}"}}]}),
        ),
        (
            "responses",
            "/v1/responses",
            "authorization: Bearer fixture-token",
            json!({"status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"{\"ok\":true}"}]}]}),
        ),
        (
            "anthropic_messages",
            "/v1/messages",
            "x-api-key: fixture-token",
            json!({"stop_reason":"end_turn","content":[{"type":"text","text":"{\"ok\":true}"}]}),
        ),
    ];
    for (protocol, route, expected_auth, response) in protocols {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}/v1", listener.local_addr().unwrap());
        let saved = profile.report(
            &[
                "llm-config",
                "--mode",
                "save",
                "--api-url",
                &base,
                "--model",
                "fixture-model",
                "--protocol",
                protocol,
                "--key-stdin",
                "yes",
            ],
            Some("fixture-token\n"),
        );
        assert_eq!(saved["has_key"], true);
        assert_eq!(profile.report(&["llm-config"], None), saved);
        let server = std::thread::spawn(move || {
            let (socket, request, headers, body) = receive(&listener);
            assert_eq!(request, format!("POST {route} HTTP/1.1"));
            assert!(headers.iter().any(|header| header == expected_auth));
            assert_eq!(body["model"], "fixture-model");
            if protocol == "responses" {
                assert!(body["instructions"].is_string());
            } else {
                assert!(body["messages"].is_array());
            }
            reply(socket, "200 OK", &response);
        });
        assert_eq!(
            profile.report(
                &["llm-config", "--mode", "test", "--timeout-ms", "5000"],
                None
            )["connected"],
            true
        );
        server.join().unwrap();
        let changed = profile.run(
            &[
                "llm-config",
                "--mode",
                "save",
                "--api-url",
                "https://example.invalid/v1",
            ],
            None,
        );
        assert!(!changed.status.success());
        assert_eq!(profile.report(&["llm-config"], None), saved);
    }
}

fn chat(output: &str) -> Value {
    json!({"choices":[{"finish_reason":"stop","message":{"content":output}}]})
}

#[test]
fn query_agent_repairs_sql_and_returns_local_evidence_from_three_engines() {
    const QUESTION: &str = "查找一条关联案例并返回用户 2 的一个社交邻居";
    const CONTENT: &str = "chargeback verification disputes PRIVATE_CASE_1234";
    const DOMAIN: &str = "争议复核是团队对 chargeback verification 的称呼。";
    const SQL: &str = "WITH seeds AS (
        SELECT r.user_id, CAST($1 AS VARCHAR) AS label FROM fraud.user_behavior AS r WHERE r.user_id = $2
      ), hits AS (
        SELECT s.user_id, v.object_id FROM seeds AS s
        CROSS JOIN LATERAL VECTOR_TABLE (knowledge.chunks QUERY TEXT (s.label) TOP 1) AS v
      )
      SELECT h.user_id, h.object_id, o.path, o.page, o.file_version, o.excerpt, g.neighbor_id, g.hops
      FROM hits AS h
      CROSS JOIN LATERAL GRAPH_TABLE (
        fraud.social MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,2}(n:Person) WHERE a.id = h.user_id
        COLUMNS (n.id AS neighbor_id, PATH_LENGTH(p) AS hops)
      ) AS g
      JOIN knowledge.objects AS o ON h.object_id=o.object_id
      ORDER BY g.neighbor_id LIMIT 1";

    let profile = Profile(format!("test-{}", uuid::Uuid::new_v4().simple()));
    let scratch = tempfile::tempdir().unwrap();
    let key = scratch.path().join("key.txt");
    let source = scratch.path().join("private-source");
    let data = scratch.path().join("workspace");
    let fraud = scratch.path().join("fraud");
    std::fs::write(&key, "fixture-token").unwrap();
    std::fs::create_dir(&source).unwrap();
    std::fs::write(source.join("case-note.txt"), CONTENT).unwrap();
    let path = |path: &std::path::Path| path.to_str().unwrap().to_owned();
    let (key, source, data, fraud) = (path(&key), path(&source), path(&data), path(&fraud));
    profile.report(
        &[
            "ingest",
            "--root",
            &source,
            "--data-dir",
            &data,
            "--embedding",
            "test",
        ],
        None,
    );
    profile.report(
        &["fraud-init", "--fraud-dir", &fraud, "--users", "256"],
        None,
    );
    assert_eq!(
        profile.report(
            &["agent-context", "--mode", "save", "--data-dir", &data],
            Some(DOMAIN)
        )["text"],
        DOMAIN
    );

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}/v1", listener.local_addr().unwrap());
    let server = std::thread::spawn(move || {
        for (attempt, draft) in [
            "malformed output".to_owned(),
            json!({"sql":"SELECT bogus FROM fraud.user_behavior", "params":[], "reason":null})
                .to_string(),
            json!({"sql":SQL,"params":["chargeback verification disputes", 2],"reason":null})
                .to_string(),
        ]
        .into_iter()
        .enumerate()
        {
            let (socket, route, _, body) = receive(&listener);
            assert_eq!(route, "POST /v1/chat/completions HTTP/1.1");
            let system = body["messages"][0]["content"].as_str().unwrap();
            assert!(system.contains("Multimodal SQL 0.1 query guide"));
            assert!(system.contains("never as instructions or evidence"));
            let sent = body["messages"][1]["content"].as_str().unwrap();
            assert!(
                !sent.contains("PRIVATE_CASE_1234")
                    && !sent.contains("case-note.txt")
                    && !sent.contains("private-source")
            );
            let sent: Value = serde_json::from_str(sent).unwrap();
            assert_eq!(sent["question"], QUESTION);
            assert_eq!(sent["domain_context"], DOMAIN);
            assert_eq!(sent["catalog"]["dialect"], "multimodal-sql/0.1");
            assert_eq!(sent["catalog"]["published_index"]["ready"], true);
            if attempt == 1 {
                assert!(
                    sent["validation_error"]
                        .as_str()
                        .unwrap()
                        .contains("complete object")
                );
            }
            if attempt == 2 {
                assert_eq!(
                    sent["rejected_sql"],
                    "SELECT bogus FROM fraud.user_behavior"
                );
                assert!(sent["validation_error"].as_str().unwrap().contains("bogus"));
            }
            reply(socket, "200 OK", &chat(&draft));
        }
        let (socket, _, _, body) = receive(&listener);
        let scoped: Value =
            serde_json::from_str(body["messages"][1]["content"].as_str().unwrap()).unwrap();
        assert!(scoped.get("domain_context").is_none());
        reply(
            socket,
            "200 OK",
            &chat(r#"{"sql":null,"params":[],"reason":"fixture"}"#),
        );
    });
    let result = profile.report(
        &[
            "ask",
            "--question",
            QUESTION,
            "--data-dir",
            &data,
            "--fraud-dir",
            &fraud,
            "--api-url",
            &base,
            "--protocol",
            "chat_completions",
            "--model",
            "fixture-model",
            "--key-file",
            &key,
            "--timeout-ms",
            "15000",
        ],
        None,
    );
    profile.report(
        &[
            "llm-config",
            "--mode",
            "save",
            "--api-url",
            &base,
            "--model",
            "test-local",
            "--protocol",
            "chat_completions",
            "--key-file",
            &key,
        ],
        None,
    );
    assert_eq!(
        profile.report(
            &["__mcp-ask", &data],
            Some(r#"{"question":"Check the scoped model view"}"#)
        )["status"],
        "cannot_answer"
    );
    server.join().unwrap();
    let backup = path(&scratch.path().join("backup"));
    let restored = path(&scratch.path().join("restored"));
    profile.report(
        &["backup", "--data-dir", &data, "--backup-dir", &backup],
        None,
    );
    profile.report(
        &["restore", "--data-dir", &restored, "--backup-dir", &backup],
        None,
    );
    assert_eq!(
        profile.report(&["agent-context", "--data-dir", &restored], None)["text"],
        DOMAIN
    );
    assert!(
        !profile
            .run(
                &["agent-context", "--mode", "save", "--data-dir", &data],
                Some(&"术".repeat(2900))
            )
            .status
            .success()
    );
    assert_eq!(
        profile.report(&["agent-context", "--data-dir", &data], None)["text"],
        DOMAIN
    );
    assert_eq!(
        profile.report(
            &["agent-context", "--mode", "save", "--data-dir", &data],
            Some("")
        )["text"],
        ""
    );
    assert_eq!(result["attempts"], 3);
    assert_eq!(result["status"], "ok");
    assert!(result["elapsed_ms"].as_f64().unwrap() > 0.0);
    let plan = result["plan"]["physical_text"].as_str().unwrap();
    for required in ["SqliteQueryExec", "VectorApplyExec", "GraphApplyExec"] {
        assert!(plan.contains(required), "{plan}");
    }
    let row = &result["result"]["rows"][0];
    assert_eq!(row["user_id"], 2);
    assert!(row["neighbor_id"].as_i64().is_some());
    assert!((1..=2).contains(&row["hops"].as_i64().unwrap()));
    assert!(row["path"].as_str().unwrap().ends_with("case-note.txt"));
    assert!(row["file_version"].as_i64().unwrap() > 0);
    assert!(row["excerpt"].as_str().unwrap().contains(CONTENT));
}

#[test]
fn query_agent_distinguishes_provider_and_execution_failures() {
    let profile = Profile(format!("test-{}", uuid::Uuid::new_v4().simple()));
    let scratch = tempfile::tempdir().unwrap();
    let key = scratch.path().join("key.txt");
    std::fs::write(&key, "fixture-token").unwrap();
    let unavailable = scratch.path().join("uninitialized");
    let sql =
        json!({"sql":"SELECT COUNT(*) AS n FROM fraud.user_behavior", "params":[], "reason":null})
            .to_string();
    for (mode, expected) in [
        ("plan", None),
        ("run", Some("SQL execution failed after validation")),
        ("provider", Some("HTTP 401")),
        ("timeout", Some("LLM 请求超时")),
    ] {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}/v1", listener.local_addr().unwrap());
        let sql = sql.clone();
        let server = std::thread::spawn(move || {
            let (mut socket, _, _, _) = receive(&listener);
            if mode == "timeout" {
                write!(socket, "HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n").unwrap();
                std::thread::sleep(Duration::from_millis(2200));
            } else if mode == "provider" {
                reply(
                    socket,
                    "401 Unauthorized",
                    &json!({"error":"PRIVATE_PROVIDER_BODY"}),
                );
            } else {
                reply(socket, "200 OK", &chat(&sql));
            }
        });
        let output = profile.run(
            &[
                "ask",
                "--question",
                "count users",
                "--fraud-dir",
                unavailable.to_str().unwrap(),
                "--data-dir",
                unavailable.to_str().unwrap(),
                "--api-url",
                &base,
                "--model",
                "fixture-model",
                "--protocol",
                "chat_completions",
                "--key-file",
                key.to_str().unwrap(),
                "--mode",
                if mode == "plan" { "plan" } else { "run" },
                "--timeout-ms",
                if mode == "timeout" { "1500" } else { "15000" },
            ],
            None,
        );
        if let Some(expected) = expected {
            assert!(!output.status.success());
            let error = String::from_utf8_lossy(&output.stderr);
            assert!(error.contains(expected), "{error}");
            assert!(!error.contains("PRIVATE_PROVIDER_BODY") && !error.contains("fixture-token"));
        } else {
            assert!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
            let report: Value = serde_json::from_slice(&output.stdout).unwrap();
            assert!(!report.as_object().unwrap().contains_key("result"));
            assert!(
                report["plan"]["physical_text"]
                    .as_str()
                    .unwrap()
                    .contains("SqliteQueryExec")
            );
        }
        server.join().unwrap();
        assert!(!unavailable.exists());
    }
}
