//! Accept authorized host events locally, outside the model's tool registry.
use crate::{Fault, Profile, memory, records, snapshots::hash};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{ffi::OsString, io::Read, path::Path};

mod task;

const MAX_INPUT: u64 = 512 * 1024;
const OUTBOX: &str = "agent-capture.sqlite3";
const SCHEMA: &str = "CREATE TABLE IF NOT EXISTS agent_capture_pending (
    workspace TEXT NOT NULL, scope TEXT NOT NULL, principal TEXT NOT NULL,
    id TEXT NOT NULL, project TEXT NOT NULL, args TEXT NOT NULL,
    PRIMARY KEY(workspace,scope,principal,id)
);";

#[derive(Deserialize)]
pub(crate) struct PreferenceChange {
    pub current: String,
    pub replaces: Option<String>,
}

fn normalize_preference(value: &str) -> Option<String> {
    let value = value.trim().trim_end_matches(['.', '。', '!', '！']).trim();
    if !usable_line(value) || value.ends_with(['?', '？']) {
        return None;
    }
    Some(
        value
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_ascii_lowercase(),
    )
}

pub(crate) fn stated_preference(quote: &str) -> Option<String> {
    let quote = quote.trim().to_ascii_lowercase();
    [
        "我更喜欢",
        "我平时喜欢",
        "我一直喜欢",
        "我喜欢",
        "我偏好",
        "i generally prefer ",
        "i prefer ",
        "i like ",
    ]
    .iter()
    .find_map(|prefix| quote.strip_prefix(prefix).and_then(normalize_preference))
}

fn explicit_correction(quote: &str) -> Option<PreferenceChange> {
    let quote = quote.trim().to_ascii_lowercase();
    let rest = [
        "我以前更喜欢",
        "我以前喜欢",
        "我原来更喜欢",
        "我原来喜欢",
        "我之前喜欢",
        "i used to prefer ",
        "i used to like ",
    ]
    .iter()
    .find_map(|prefix| quote.strip_prefix(prefix))?;
    let (past, present) = rest.split_once(['，', ','])?;
    let present = present.trim_start();
    let present = present
        .strip_prefix("但")
        .or_else(|| present.strip_prefix("but "))
        .unwrap_or(present);
    let present = present
        .strip_prefix("现在")
        .or_else(|| present.strip_prefix("now "))?
        .trim_start();
    let present = present
        .strip_prefix("我")
        .or_else(|| present.strip_prefix("i "))
        .unwrap_or(present);
    let current = ["更喜欢", "喜欢", "偏好", "prefer ", "like "]
        .iter()
        .find_map(|prefix| present.strip_prefix(prefix).and_then(normalize_preference))?;
    if current.contains(['，', ',']) {
        return None;
    }
    let replaces = normalize_preference(past)?;
    (replaces != current).then_some(PreferenceChange {
        current,
        replaces: Some(replaces),
    })
}

fn digest(parts: &[&str]) -> String {
    hash(
        serde_json::to_string(parts)
            .expect("strings serialize")
            .as_bytes(),
    )
}

fn project_allowed(p: &Profile, cwd: &str) -> bool {
    let path = Path::new(cwd);
    path.is_absolute()
        && p.auto_capture_root
            .as_ref()
            .is_some_and(|root| path.canonicalize().is_ok_and(|cwd| cwd.starts_with(root)))
}

fn usable_line(text: &str) -> bool {
    let lower = text.to_ascii_lowercase();
    !text.is_empty()
        && text.len() <= 800
        && !text.chars().any(char::is_control)
        && !text.contains([char::from(96), '<', '>'])
        && ![
            "api key",
            "api_key",
            "apikey",
            "access token",
            "auth token",
            "token=",
            "token:",
            "password",
            "secret",
            "access key",
            "private key",
            "bearer ",
            "sk-",
            "ghp_",
            "github_pat_",
            "密码",
            "密钥",
            "令牌",
            "口令",
        ]
        .iter()
        .any(|marker| lower.contains(marker))
        && !text
            .split(|c: char| !c.is_ascii_alphanumeric())
            .any(|word| word.len() >= 24)
}

fn preference(prompt: &str) -> Option<&str> {
    let text = prompt.trim();
    let lower = text.to_ascii_lowercase();
    let english = [
        "i prefer ",
        "i usually ",
        "i generally prefer ",
        "i like to ",
        "i like ",
        "my preference is ",
    ];
    let chinese = [
        "我更喜欢",
        "我喜欢",
        "我平时喜欢",
        "我一直喜欢",
        "我偏好",
        "我倾向于",
        "我习惯",
        "我通常",
        "我更倾向于",
        "我希望以后",
        "我更愿意",
        "我的偏好是",
    ];
    (durable_statement(text)
        && (english.iter().any(|prefix| lower.starts_with(prefix))
            || chinese.iter().any(|prefix| text.starts_with(prefix))))
    .then_some(text)
}

fn durable_statement(text: &str) -> bool {
    let lower = text.to_ascii_lowercase();
    let transient = [
        "这一次",
        "这次",
        "仅本次",
        "暂时",
        "临时",
        "just this time",
        "for this task",
        "only this time",
        "for now",
        "pretend",
        "假装",
        "举例",
    ];
    usable_line(text)
        && !text.ends_with(['?', '？'])
        && !transient.iter().any(|marker| lower.contains(marker))
}

fn result_text(value: &Value) -> Option<&str> {
    value
        .as_str()
        .or_else(|| value["output"].as_str())
        .or_else(|| {
            value["content"]
                .as_array()?
                .iter()
                .find(|part| part["type"] == "text")?["text"]
                .as_str()
        })
}

fn test_command(event: &Value) -> Option<(&str, &str)> {
    let tool = event["tool_name"].as_str()?;
    if !matches!(
        tool,
        "Bash"
            | "bash"
            | "exec_command"
            | "functions.exec_command"
            | "shell"
            | "pwsh"
            | "shell_command"
            | "terminal"
    ) {
        return None;
    }
    let command = event["tool_input"]["command"].as_str()?.trim();
    if command.contains(['|', '&', ';', '\n', '\r', char::from(96), '$', '>', '<']) {
        return None;
    }
    let runner = [
        "cargo test",
        "pytest",
        "python -m pytest",
        "go test",
        "npm test",
        "node --test",
        "dotnet test",
    ]
    .into_iter()
    .find(|runner| {
        command == *runner
            || command
                .strip_prefix(runner)
                .is_some_and(|tail| tail.starts_with(' '))
    })?;
    Some((runner, command))
}

fn verification(host: &str, event: &Value) -> Option<(String, String)> {
    let (runner, _) = test_command(event)?;
    let response = &event["tool_response"];
    let output = result_text(response)?;
    if response["isError"] == true {
        return None;
    }
    let exit = response["exit_code"]
        .as_i64()
        .or_else(|| response["exitCode"].as_i64());
    let dsh_success = host == "dsh"
        && response["isError"] == false
        && !output.lines().any(|line| {
            let line = line.trim();
            [
                "[exit code:",
                "[timed out",
                "[signal:",
                "[still running",
                "[stopped",
                "[aborted",
            ]
            .iter()
            .any(|marker| line.starts_with(marker))
        });
    let codex_success = host == "codex"
        && output
            .lines()
            .take(8)
            .any(|line| line.trim() == "Process exited with code 0");
    if exit != Some(0) && !(exit.is_none() && (dsh_success || codex_success)) {
        return None;
    }
    let summary = output.lines().map(str::trim).rev().find(|line| {
        if let Some(rest) = line.strip_prefix("test result: ok. ") {
            return rest
                .split_whitespace()
                .next()
                .and_then(|n| n.parse::<u64>().ok())
                .is_some_and(|n| n > 0);
        }
        let normalized = line.trim_matches('=').trim();
        !normalized.contains("failed")
            && normalized
                .split_whitespace()
                .collect::<Vec<_>>()
                .windows(2)
                .any(|words| words[1] == "passed" && words[0].parse::<u64>().is_ok_and(|n| n > 0))
    })?;
    usable_line(summary).then(|| (runner.to_owned(), summary.to_owned()))
}

fn memory_entry(
    p: &Profile,
    host: &str,
    event: &Value,
    kind: &str,
    title: String,
    body: String,
    identity: &str,
) -> Option<(String, Value)> {
    let origin = |key: &str| event[key].as_str().filter(|value| crate::is_id(value));
    let session = origin("session_id")?;
    let event_id = origin("event_id").or_else(|| {
        origin(if kind == "verification" {
            "tool_use_id"
        } else {
            "turn_id"
        })
    })?;
    let root = p.auto_capture_root.as_deref()?.to_str()?;
    let event_hash = digest(&[&p.scope_id, root, host, session, event_id, kind, identity]);
    let record_hash = if kind == "preference" {
        digest(&[&p.principal_id, identity])
    } else {
        digest(&[&p.principal_id, &event_hash])
    };
    Some((
        event_hash.clone(),
        json!({
            "record_id":format!("capture-{record_hash}"), "idempotency_key":format!("capture-event-{event_hash}"),
            "expected_revision":0, "kind":"memory.put", "memory_kind":kind, "visibility":"private",
            "title":title, "text":format!("{body}\n来源：{host} 会话 {session}，事件 {event_id}"),
        }),
    ))
}

fn candidates(p: &Profile, host: &str, event: &Value) -> Vec<(String, Value)> {
    match event["hook_event_name"].as_str() {
        Some("UserPromptSubmit") => {
            let prompt = event["prompt"].as_str().unwrap_or_default();
            let lower = prompt.to_ascii_lowercase();
            if prompt.contains([char::from(96), '"', '“', '”'])
                || prompt
                    .lines()
                    .any(|line| line.trim_start().starts_with('>'))
                || [
                    "不要保存",
                    "不要记录",
                    "不要记住",
                    "不要入库",
                    "不入库",
                    "don't save",
                    "do not save",
                    "don't remember",
                    "do not remember",
                    "do not store",
                ]
                .iter()
                .any(|marker| lower.contains(marker))
            {
                return Vec::new();
            }
            prompt
                .split_inclusive(['\n', '。', '！', '？'])
                .filter_map(|quote| {
                    let quote = quote.trim();
                    let change = if durable_statement(quote) {
                        explicit_correction(quote)
                    } else {
                        None
                    };
                    if change.is_none() && preference(quote).is_none() {
                        return None;
                    }
                    let (event, mut args) = memory_entry(
                        p,
                        host,
                        event,
                        "preference",
                        "用户陈述的偏好".into(),
                        format!("用户原话：{quote}"),
                        quote,
                    )?;
                    if let Some(change) = change {
                        let text = args["text"].as_str().expect("capture has source text");
                        args["text"] = json!(format!("当前偏好：{}\n{text}", change.current));
                        args["_capture_preference"] =
                            json!({"current":change.current,"replaces":change.replaces});
                    } else if let Some(current) = stated_preference(quote) {
                        args["_capture_preference"] = json!({"current":current});
                    }
                    Some((event, args))
                })
                .take(4)
                .collect()
        }
        Some("PostToolUse") => verification(host, event)
            .and_then(|(runner, summary)| {
                memory_entry(
                    p,
                    host,
                    event,
                    "verification",
                    format!("{runner} 的验证结果"),
                    format!("测试摘要：{summary}"),
                    "",
                )
            })
            .into_iter()
            .collect(),
        _ => Vec::new(),
    }
}

fn enabled(p: &Profile) -> bool {
    p.allow_memory && p.allow_write && p.auto_capture_root.is_some()
}

fn outbox(p: &Profile) -> Result<Connection> {
    let db = Connection::open_with_flags(
        p.data_dir.join(OUTBOX),
        OpenFlags::default() | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    db.execute_batch(SCHEMA)?;
    Ok(db)
}

fn enqueue(p: &Profile, event: &str, args: &Value) -> Result<()> {
    p.check_grant()?;
    let db = outbox(p)?;
    enqueue_in(&db, p, event, args)
}

fn enqueue_in(db: &Connection, p: &Profile, event: &str, args: &Value) -> Result<()> {
    db.execute(
        "INSERT OR IGNORE INTO agent_capture_pending VALUES(?1,?2,?3,?4,?5,?6)",
        params![
            p.workspace_id,
            p.scope_id,
            p.principal_id,
            event,
            p.auto_capture_root.as_deref().and_then(Path::to_str),
            args.to_string()
        ],
    )?;
    Ok(())
}

pub(crate) fn drain(path: &Path) -> Result<()> {
    let p = Profile::load(path)?;
    if !enabled(&p) || !p.data_dir.join(OUTBOX).is_file() {
        return Ok(());
    }
    let db = outbox(&p)?;
    let project = p.auto_capture_root.as_deref().and_then(Path::to_str);
    let items = {
        let mut statement = db.prepare("SELECT id,args FROM agent_capture_pending
            WHERE workspace=?1 AND scope=?2 AND principal=?3 AND project=?4 ORDER BY rowid LIMIT 24")?;
        statement
            .query_map(
                params![p.workspace_id, p.scope_id, p.principal_id, project],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
            )?
            .collect::<rusqlite::Result<Vec<_>>>()?
    };
    for (id, encoded) in items {
        let args: Value = serde_json::from_str(&encoded)?;
        match memory::write_capture(&p, &args) {
            Ok(_) => {}
            Err(error)
                if error
                    .downcast_ref::<Fault>()
                    .is_some_and(|fault| fault.0 == "conflict") =>
            {
                // An identical preference may already exist or may have been withdrawn.
                let owner: Option<String> = records::reader(&p)?.ok_or(Fault("evidence_unavailable"))?.query_row(
                    "SELECT author FROM memory_heads JOIN memory_revisions USING(workspace,project,id,revision)
                       WHERE workspace=?1 AND project=?2 AND id=?3",
                    params![p.workspace_id,p.scope_id,args["record_id"].as_str()],
                    |row| row.get(0),
                ).optional()?;
                if owner.as_deref() != Some(&p.principal_id) {
                    return Err(error);
                }
            }
            Err(error) => return Err(error),
        }
        db.execute("DELETE FROM agent_capture_pending WHERE workspace=?1 AND scope=?2 AND principal=?3 AND id=?4",
            params![p.workspace_id,p.scope_id,p.principal_id,id])?;
    }
    Ok(())
}

pub fn run(args: &[OsString]) -> Result<()> {
    let [mode, path] = args else {
        anyhow::bail!("usage: --agent-capture codex|dsh|drain PROFILE")
    };
    let mode = mode.to_str().unwrap_or_default();
    let path = Path::new(path);
    ensure!(
        path.is_absolute() && matches!(mode, "codex" | "dsh" | "drain"),
        "invalid capture mode or profile path"
    );
    if mode == "drain" {
        return drain(path);
    }
    let mut bytes = Vec::new();
    std::io::stdin()
        .take(MAX_INPUT + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_INPUT || !path.is_file() {
        return Ok(());
    }
    let p = Profile::load(path)?;
    if !enabled(&p) {
        return Ok(());
    }
    let event: Value = serde_json::from_slice(&bytes)?;
    if !project_allowed(&p, event["cwd"].as_str().unwrap_or_default()) {
        return Ok(());
    }
    for (id, args) in candidates(&p, mode, &event) {
        enqueue(&p, &id, &args)?;
    }
    task::observe(&p, mode, &event)?;
    // The persisted outbox is retried even if an index publication holds the writer lock.
    if let Err(error) = drain(path)
        && error
            .downcast_ref::<Fault>()
            .is_none_or(|fault| fault.0 != "workspace_busy")
    {
        return Err(error);
    }
    Ok(())
}
