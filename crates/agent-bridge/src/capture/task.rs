//! Consolidate bounded host receipts without inferring task success from assistant prose.
use super::{digest, enqueue_in, outbox, result_text, test_command, usable_line, verification};
use crate::{Profile, is_id, snapshots::hash};
use anyhow::Result;
use rusqlite::{TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{collections::BTreeMap, fs::File, io::Read, path::Path};

const MAX_FILE: u64 = 1024 * 1024;
const MAX_EVENTS: usize = 128;
const MAX_FILES: usize = 8;
const SCHEMA: &str = "CREATE TABLE IF NOT EXISTS agent_task_observations(
    task TEXT NOT NULL, event TEXT NOT NULL, fact TEXT NOT NULL,
    created INTEGER NOT NULL DEFAULT (unixepoch()), PRIMARY KEY(task,event)
);
CREATE INDEX IF NOT EXISTS agent_task_expiry ON agent_task_observations(created);";

#[derive(Clone, Deserialize, Serialize)]
struct Edit {
    path: String,
    digest: String,
    quote: String,
}

#[derive(Deserialize, Serialize)]
enum Observation {
    Exclude,
    Goal(String),
    Edits(Vec<Edit>),
    Start {
        call: String,
        files: BTreeMap<String, String>,
    },
    Passed {
        call: String,
        command: String,
        quote: String,
    },
    Unverified(String),
    End,
}

fn word_id(event: &Value, field: &str) -> Option<String> {
    event[field]
        .as_str()
        .filter(|id| is_id(id))
        .map(str::to_owned)
}

fn goal(input: &str) -> Option<Observation> {
    let text = input.lines().next()?.trim();
    let lower = input.to_ascii_lowercase();
    if [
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
        return Some(Observation::Exclude);
    }
    let lower = text.to_ascii_lowercase();
    let prefixes = [
        "修复",
        "请修复",
        "新增",
        "实现",
        "请实现",
        "调整",
        "fix ",
        "add ",
        "implement ",
        "update ",
        "please fix ",
    ];
    (text.len() <= 240
        && usable_line(text)
        && prefixes.iter().any(|prefix| lower.starts_with(prefix)))
    .then(|| Observation::Goal(text.to_owned()))
}

fn safe_file(root: &Path, cwd: &Path, subject: &str) -> Option<(String, String)> {
    let path = cwd.join(subject).canonicalize().ok()?;
    let relative = path.strip_prefix(root).ok()?.to_str()?.replace('\\', "/");
    if !usable_line(&relative)
        || relative.len() > 220
        || relative
            .split('/')
            .any(|part| part.starts_with('.') || part.is_empty())
        || !matches!(
            path.extension()?.to_str()?,
            "rs" | "py"
                | "js"
                | "mjs"
                | "cjs"
                | "jsx"
                | "ts"
                | "tsx"
                | "go"
                | "java"
                | "kt"
                | "c"
                | "h"
                | "cpp"
                | "hpp"
                | "cs"
                | "sql"
                | "rb"
                | "swift"
                | "md"
                | "rst"
                | "txt"
        )
    {
        return None;
    }
    let meta = std::fs::symlink_metadata(&path).ok()?;
    if !meta.is_file() || meta.len() > MAX_FILE {
        return None;
    }
    let file = File::open(&path).ok()?;
    let mut bytes = Vec::new();
    file.take(MAX_FILE + 1).read_to_end(&mut bytes).ok()?;
    (bytes.len() as u64 <= MAX_FILE).then(|| (relative, hash(&bytes)))
}

fn artifacts(root: &Path, cwd: &Path, host: &str, event: &Value) -> Option<Observation> {
    let tool = event["tool_name"].as_str()?;
    let response = &event["tool_response"];
    if response["isError"] == true || response["exit_code"].as_i64().is_some_and(|n| n != 0) {
        return None;
    }
    let output = result_text(response)?;
    let mut edits = Vec::new();
    if matches!(tool, "apply_patch" | "Edit" | "Write") {
        let (_, listed) = output.split_once("Success. Updated the following files:")?;
        for line in listed.lines().skip_while(|line| line.trim().is_empty()) {
            let part = line.trim();
            if part.is_empty() {
                break;
            }
            let (op, path) = part.split_once(' ')?;
            if edits.len() == MAX_FILES || !matches!(op, "A" | "M") {
                return Some(Observation::Exclude);
            }
            let (path, digest) = safe_file(root, cwd, path)?;
            edits.push(Edit {
                quote: format!("{op} {path}"),
                path,
                digest,
            });
        }
    } else if host == "dsh" && response["isError"] == false {
        let (subject, operation) = match tool {
            "edit" => {
                let line = output.strip_prefix("The file ")?;
                let path = line.split_once(" has been updated")?.0;
                (path, "Updated file")
            }
            "write" => {
                let path = output.strip_prefix("<path>")?.split_once("</path>")?.0;
                let operation = output
                    .lines()
                    .map(str::trim)
                    .find(|line| matches!(*line, "Created file" | "Updated file"))?;
                (path, operation)
            }
            _ => return None,
        };
        if !Path::new(subject).is_absolute() {
            return None;
        }
        let (path, digest) = safe_file(root, cwd, subject)?;
        edits.push(Edit {
            quote: format!("{operation} {path}"),
            path,
            digest,
        });
    }
    (!edits.is_empty()).then_some(Observation::Edits(edits))
}

fn observe_event(
    root: &Path,
    cwd: &Path,
    host: &str,
    event: &Value,
) -> Option<(String, Observation)> {
    let call = || word_id(event, "tool_use_id");
    let test_in_project = || {
        let dir = event["tool_input"]["workdir"]
            .as_str()
            .or_else(|| event["tool_input"]["cwd"].as_str());
        dir.is_none_or(|dir| {
            cwd.join(dir)
                .canonicalize()
                .is_ok_and(|dir| dir.starts_with(root))
        })
    };
    match event["hook_event_name"].as_str()? {
        "UserPromptSubmit" => {
            let id = word_id(event, "event_id").unwrap_or_else(|| "prompt".into());
            Some((format!("goal-{id}"), goal(event["prompt"].as_str()?)?))
        }
        "PreToolUse" if test_command(event).is_some() && test_in_project() => {
            let call = call()?;
            Some((
                format!("start-{call}"),
                Observation::Start {
                    call,
                    files: BTreeMap::new(),
                },
            ))
        }
        "PostToolUse" => {
            let tool = event["tool_name"].as_str().unwrap_or_default();
            if matches!(tool, "apply_patch" | "Edit" | "Write")
                || host == "dsh" && matches!(tool, "edit" | "write")
            {
                let id = word_id(event, "event_id").or_else(call)?;
                let fact = artifacts(root, cwd, host, event).unwrap_or(Observation::Exclude);
                return Some((format!("edit-{id}"), fact));
            }
            if !test_in_project() {
                return None;
            }
            let call = call()?;
            let (runner, original) = test_command(event)?;
            let Some((_, quote)) = verification(host, event) else {
                return Some((format!("test-{call}"), Observation::Unverified(call)));
            };
            Some((
                format!("test-{call}"),
                Observation::Passed {
                    call,
                    command: test_label(root, cwd, runner, original),
                    quote,
                },
            ))
        }
        "Stop" if host == "codex" || event["completed"] == true => {
            Some(("end".into(), Observation::End))
        }
        _ => None,
    }
}

fn test_label(root: &Path, cwd: &Path, runner: &str, command: &str) -> String {
    let file = command
        .strip_prefix(runner)
        .unwrap_or_default()
        .split_whitespace()
        .map(|arg| arg.trim_matches(['"', '\'']))
        .find_map(|arg| {
            if !arg.starts_with(['-', '.'])
                && !arg.contains("..")
                && arg
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._/\\:-".contains(&c))
                && usable_line(arg)
                && [".py", ".rs", ".js", ".ts", ".go"]
                    .iter()
                    .any(|ext| arg.ends_with(ext))
            {
                safe_file(root, cwd, arg).map(|(path, _)| path)
            } else {
                None
            }
        });
    file.map_or_else(|| runner.to_owned(), |file| format!("{runner} {file}"))
}

fn compose(root: &Path, events: &[(String, Observation)]) -> Option<(String, String)> {
    if events.len() > MAX_EVENTS {
        return None;
    }
    let mut request = None;
    let mut edits = BTreeMap::new();
    let mut test = None;
    let mut starts = BTreeMap::new();
    let mut completed = false;
    for (event, observation) in events {
        match observation {
            Observation::Exclude => return None,
            Observation::Goal(text) => request = Some((event, text)),
            Observation::Edits(files) => {
                starts.clear();
                test = None;
                for edit in files {
                    edits.insert(&edit.path, (event, edit));
                }
            }
            Observation::Start { call, files } => {
                if !edits.is_empty()
                    && edits
                        .values()
                        .all(|(_, edit)| files.get(&edit.path) == Some(&edit.digest))
                {
                    starts.insert(call, event);
                }
            }
            Observation::Passed {
                call,
                command,
                quote,
            } => {
                if let Some(start) = starts.get(call) {
                    test = Some((*start, event, command, quote));
                }
            }
            Observation::Unverified(call) if starts.contains_key(call) => test = None,
            Observation::Unverified(_) => {}
            Observation::End => completed = true,
        }
    }
    if !completed || edits.is_empty() || edits.len() > MAX_FILES {
        return None;
    }
    let (start, test_event, command, quote) = test?;
    let mut lines = if let Some((event, request)) = request {
        vec![format!("用户请求（{event}）：{request}")]
    } else {
        Vec::new()
    };
    lines.push(format!(
        "测试回执（{start} → {test_event}）：{command} · {quote}"
    ));
    for (event, edit) in edits.values() {
        let (_, current) = safe_file(root, root, &edit.path)?;
        if current != edit.digest {
            return None;
        }
        lines.push(format!(
            "编辑回执（{event}）：{} · SHA-256 {}",
            edit.quote, edit.digest
        ));
    }
    let title = format!("任务成果 · {}", edits.keys().next()?);
    Some((title, lines.join("\n")))
}

fn receipts(db: &rusqlite::Connection, task: &str) -> Result<Vec<(String, Observation)>> {
    let mut stmt =
        db.prepare("SELECT event,fact FROM agent_task_observations WHERE task=?1 ORDER BY rowid")?;
    let rows = stmt.query_map([task], |r| {
        Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
    })?;
    rows.map(|row| -> Result<_> {
        let (id, encoded) = row?;
        Ok((id, serde_json::from_str(&encoded)?))
    })
    .collect()
}

pub(super) fn observe(p: &Profile, host: &str, event: &Value) -> Result<()> {
    let (Some(root), Some(cwd), Some(session), Some(turn)) = (
        p.auto_capture_root.as_deref(),
        event["cwd"].as_str(),
        word_id(event, "session_id"),
        word_id(event, "turn_id"),
    ) else {
        return Ok(());
    };
    let cwd = Path::new(cwd);
    let Some((event_id, mut fact)) = observe_event(root, cwd, host, event) else {
        return Ok(());
    };
    p.check_grant()?;
    let root_key = root.to_string_lossy();
    let task = digest(&[
        &p.workspace_id,
        &p.scope_id,
        &p.principal_id,
        &root_key,
        host,
        &session,
        &turn,
    ]);
    let mut db = outbox(p)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(SCHEMA)?;
    tx.execute(
        "DELETE FROM agent_task_observations WHERE created < unixepoch()-604800",
        [],
    )?;
    if matches!(fact, Observation::Exclude) {
        // Forget the previously buffered receipt excerpts for an opted-out turn.
        tx.execute("DELETE FROM agent_task_observations WHERE task=?1", [&task])?;
        tx.execute(
            "INSERT INTO agent_task_observations(task,event,fact) VALUES(?1,'exclude',?2)",
            params![task, serde_json::to_string(&fact)?],
        )?;
        tx.commit()?;
        return Ok(());
    }
    let excluded: bool = tx.query_row(
        "SELECT EXISTS(SELECT 1 FROM agent_task_observations WHERE task=?1 AND event='exclude')",
        [&task],
        |row| row.get(0),
    )?;
    if excluded {
        return Ok(());
    }
    if let Observation::Start { files, .. } = &mut fact {
        let edits: std::collections::BTreeSet<_> = receipts(&tx, &task)?
            .into_iter()
            .flat_map(|(_, event)| match event {
                Observation::Edits(items) => {
                    items.into_iter().map(|item| item.path).collect::<Vec<_>>()
                }
                _ => Vec::new(),
            })
            .collect();
        if edits.len() <= MAX_FILES {
            files.extend(
                edits
                    .into_iter()
                    .filter_map(|path| safe_file(root, root, &path)),
            );
        }
    }
    // One extra entry is retained as an overflow marker. Incomplete traces cannot produce a report.
    tx.execute(
        "INSERT OR IGNORE INTO agent_task_observations(task,event,fact)
        SELECT ?1,?2,?3 WHERE (SELECT count(*) FROM agent_task_observations WHERE task=?1) <= ?4",
        params![
            task,
            event_id,
            serde_json::to_string(&fact)?,
            MAX_EVENTS as i64
        ],
    )?;
    if matches!(fact, Observation::End) {
        let events = receipts(&tx, &task)?;
        if let Some((title, mut text)) = compose(root, &events) {
            text.push_str(&format!("\n来源：{host} 会话 {session}，轮次 {turn}"));
            let args = json!({
                "record_id":format!("task-{task}"),"idempotency_key":format!("capture-task-{task}"),
                "expected_revision":0,"kind":"memory.put","memory_kind":"summary","visibility":"private",
                "title":title,"text":text,
            });
            enqueue_in(&tx, p, &task, &args)?;
        }
    }
    tx.commit()?;
    Ok(())
}
