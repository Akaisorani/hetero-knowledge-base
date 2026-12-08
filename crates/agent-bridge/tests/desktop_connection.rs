use serde_json::{Value, json};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
};

struct Host {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
}

impl Host {
    fn open(profile: &std::path::Path) -> Self {
        let mut child = Command::new(env!("CARGO_BIN_EXE_kb-agent-bridge"))
            .arg("--desktop-profile")
            .arg(profile)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let input = child.stdin.take().unwrap();
        let output = BufReader::new(child.stdout.take().unwrap());
        let mut host = Self {
            child,
            input,
            output,
        };
        assert!(
            host.rpc(1, "initialize", json!({"protocolVersion":"2025-11-25"}))["serverInfo"]
                .is_object()
        );
        writeln!(
            host.input,
            "{}",
            json!({"jsonrpc":"2.0","method":"notifications/initialized"})
        )
        .unwrap();
        host
    }

    fn rpc(&mut self, id: u32, method: &str, params: Value) -> Value {
        writeln!(
            self.input,
            "{}",
            json!({"jsonrpc":"2.0","id":id,"method":method,"params":params})
        )
        .unwrap();
        let mut line = String::new();
        self.output.read_line(&mut line).unwrap();
        let reply: Value = serde_json::from_str(&line).unwrap();
        assert_eq!(reply["id"], id);
        assert!(reply["result"].is_object(), "{reply}");
        reply["result"].clone()
    }

    fn status(&mut self, id: u32) -> Value {
        self.rpc(
            id,
            "tools/call",
            json!({"name":"get_connection_status","arguments":{}}),
        )["structuredContent"]
            .clone()
    }
}

impl Drop for Host {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[test]
fn desktop_reports_revocation_and_requires_reopening_after_grant_changes() {
    let dir = tempfile::tempdir().unwrap();
    let profile = dir.path().join("profile.json");
    let marker = dir.path().join(".knowledge-workspace");
    fs::write(marker, "hetero-knowledge-base/workspace-v1\n").unwrap();
    let save = |write| {
        fs::write(
            &profile,
            json!({
                "version":1,"workspace_id":"test","scope_id":"test","principal_id":"tester",
                "data_dir":dir.path(),"allow_write":write
            })
            .to_string(),
        )
        .unwrap()
    };

    let mut inactive = Host::open(&profile);
    assert_eq!(inactive.status(2)["status"], "connection_not_configured");
    assert_eq!(
        inactive.rpc(3, "tools/list", json!({}))["tools"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    save(false);
    assert_eq!(inactive.status(4)["status"], "connection_changed");
    let mut reader = Host::open(&profile);
    assert_eq!(
        reader.status(2),
        json!({"status":"connected","access":"read_only"})
    );
    save(true);
    assert_eq!(reader.status(3)["status"], "connection_changed");
    let mut writer = Host::open(&profile);
    assert_eq!(writer.status(2)["access"], "read_write");
    assert!(
        writer.rpc(3, "tools/list", json!({}))["tools"]
            .as_array()
            .unwrap()
            .iter()
            .any(|tool| tool["name"] == "apply_knowledge_change")
    );
    fs::remove_file(&profile).unwrap();
    let blocked = writer.rpc(
        4,
        "tools/call",
        json!({"name":"search_knowledge","arguments":{"query":"fixture"}}),
    );
    assert_eq!(blocked["isError"], true);
    assert_eq!(blocked["content"][0]["text"], "connection_not_configured");
    assert_eq!(writer.status(5)["status"], "connection_not_configured");
}
