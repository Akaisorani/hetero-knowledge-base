//! File adapters from third-party chat exports to the offline IM envelope.
use std::{collections::BTreeMap, path::Path};

use anyhow::{Context, Result, anyhow, ensure};
use chrono::{DateTime, SecondsFormat};
use serde_json::{Value, json};

use crate::{im::field, model::id};

pub(crate) fn chatlab_jsonl_header(text: &str) -> bool {
    data_lines(text)
        .next()
        .and_then(|line| serde_json::from_str::<Value>(line).ok())
        .is_some_and(|row| row["_type"] == "header" && row.get("chatlab").is_some())
}

pub(crate) fn normalize(text: &str, path: &Path) -> Result<Option<Value>> {
    let extension = path.extension().and_then(|ext| ext.to_str()).unwrap_or("");
    let value = if extension.eq_ignore_ascii_case("jsonl") {
        if !chatlab_jsonl_header(text) {
            return Ok(None);
        }
        chatlab_jsonl(text)?
    } else if extension.eq_ignore_ascii_case("json") {
        let Ok(json) = serde_json::from_str::<Value>(text) else {
            let first = text.trim_start().strip_prefix('{').map(str::trim_start);
            ensure!(
                !["\"chatlab\"", "\"chatInfo\"", "\"conversations\""]
                    .iter()
                    .any(|key| first.is_some_and(|object| object.starts_with(key))),
                "invalid JSON in IM export"
            );
            return Ok(None);
        };
        json
    } else {
        return Ok(None);
    };
    if value.get("conversations").is_some() {
        return Ok(Some(value));
    }
    if value.get("chatlab").is_some() {
        return chatlab(&value, path).map(Some);
    }
    if value["chatInfo"].is_object() && value.get("messages").is_some() {
        return qqchat_exporter(&value, path).map(Some);
    }
    Ok(None)
}

fn data_lines(text: &str) -> impl Iterator<Item = &str> {
    text.lines()
        .map(str::trim)
        .filter(|line| !line.is_empty() && !line.starts_with('#'))
}

fn chatlab_jsonl(text: &str) -> Result<Value> {
    let mut lines = data_lines(text);
    let mut header =
        serde_json::from_str::<Value>(lines.next().context("missing ChatLab header")?)?;
    let mut messages = Vec::new();
    for line in lines {
        let record: Value =
            serde_json::from_str(line).context("invalid JSONL record in ChatLab export")?;
        match record["_type"].as_str() {
            Some("message") => messages.push(record),
            Some("member") => {}
            _ => return Err(anyhow!("unknown ChatLab JSONL record type")),
        }
    }
    header["messages"] = messages.into();
    Ok(header)
}

fn envelope(
    provider: &str,
    adapter: &str,
    path: &Path,
    owner: Option<String>,
    c: (Option<String>, String, &str),
    messages: Vec<Value>,
) -> Value {
    let (peer, title, kind) = c;
    let local = || id("export", &[&path.to_string_lossy()]);
    let account = owner.unwrap_or_else(local);
    let conversation = peer.unwrap_or_else(local);
    json!({"provider":provider,"tenant_id":adapter,"account_id":account,
        "conversations":[{"conv_id":format!("{kind}-{conversation}"),"title":title,
            "kind":kind,"messages":messages}]})
}

fn chatlab(value: &Value, path: &Path) -> Result<Value> {
    ensure!(
        matches!(
            value["chatlab"]["version"].as_str(),
            Some("0.0.1" | "0.0.2")
        ),
        "unsupported ChatLab export version"
    );
    let meta = &value["meta"];
    let provider = field(meta, "platform")
        .context("missing ChatLab platform")?
        .to_ascii_lowercase();
    ensure!(
        provider.len() <= 64
            && provider
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_')),
        "invalid ChatLab platform ID"
    );
    let kind = match meta["type"].as_str() {
        Some("group") => "group",
        Some("private") => "direct",
        _ => return Err(anyhow!("unknown ChatLab conversation type")),
    };
    let title = field(meta, "name").context("missing ChatLab conversation name")?;
    let peer = (kind == "group").then(|| field(meta, "groupId")).flatten();
    let mut occurrences = BTreeMap::<String, usize>::new();
    let mut messages = Vec::new();
    for row in value["messages"]
        .as_array()
        .context("missing ChatLab messages")?
    {
        let message_type = row["type"]
            .as_i64()
            .context("missing ChatLab message type")?;
        if !matches!(message_type, 0 | 25) {
            continue;
        }
        let Some(content) = row["content"].as_str().filter(|s| !s.trim().is_empty()) else {
            continue;
        };
        let author = field(row, "sender").context("missing ChatLab sender")?;
        let time = timestamp(row, "timestamp", false)?;
        let key = field(row, "platformMessageId").unwrap_or_else(|| {
            let digest = id("local", &[&author, &time, content]);
            let count = occurrences.entry(digest.clone()).or_default();
            *count += 1;
            format!("{digest}-{count}")
        });
        messages.push(message(
            key,
            content,
            time,
            author,
            field(row, "groupNickname").or_else(|| field(row, "accountName")),
            field(row, "replyToMessageId"),
        ));
    }
    Ok(envelope(
        &provider,
        "chatlab",
        path,
        field(meta, "ownerId"),
        (peer, title, kind),
        messages,
    ))
}

fn qqchat_exporter(value: &Value, path: &Path) -> Result<Value> {
    let chat = &value["chatInfo"];
    let kind = match chat["type"].as_str() {
        Some("group") => "group",
        Some("private") => "direct",
        Some("temp") => "temporary",
        _ => return Err(anyhow!("unknown QQChatExporter conversation type")),
    };
    let title = field(chat, "name").unwrap_or_else(|| {
        path.file_stem()
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned()
    });
    let mut messages = Vec::new();
    for row in value["messages"]
        .as_array()
        .context("missing QQChatExporter messages")?
    {
        if row["recalled"] == true || row["system"] == true {
            continue;
        }
        let Some(content) = row["content"]["text"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
        else {
            continue;
        };
        let sender = &row["sender"];
        let author = field(sender, "uin")
            .or_else(|| field(sender, "uid"))
            .context("missing QQ message sender")?;
        let key = field(row, "id").context("missing QQ message ID")?;
        messages.push(message(
            key,
            content,
            timestamp(row, "timestamp", true)?,
            author,
            field(sender, "name"),
            None,
        ));
    }
    let owner = field(chat, "selfUin").or_else(|| field(chat, "selfUid"));
    let peer = field(chat, "peerUin").or_else(|| field(chat, "peerUid"));
    Ok(envelope(
        "qq",
        "qqchat-exporter",
        path,
        owner,
        (peer, title, kind),
        messages,
    ))
}

fn message(
    id: String,
    text: &str,
    time: String,
    author: String,
    display: Option<String>,
    reply: Option<String>,
) -> Value {
    json!({"message_id":id,"content":text,"created_at":time,"author_id":author,
        "display_name":display,"role":"member","reply_to_id":reply})
}

fn timestamp(row: &Value, key: &str, milliseconds: bool) -> Result<String> {
    let time = row[key].as_i64().context("invalid IM export timestamp")?;
    let date = if milliseconds {
        DateTime::from_timestamp_millis(time)
    } else {
        DateTime::from_timestamp(time, 0)
    }
    .context("IM export timestamp out of range")?;
    Ok(date.to_rfc3339_opts(SecondsFormat::AutoSi, true))
}
