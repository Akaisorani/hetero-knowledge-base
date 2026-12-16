//! Private desktop commands. Only operate on registered sources of an existing workspace.
use anyhow::{Context, Result, bail, ensure};
use kb_agent_bridge::feedback;
use serde_json::{Value, json};
use std::{io::Read, path::Path};

pub async fn run() -> Result<()> {
    let mut bytes = vec![];
    std::io::stdin().take(65537).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65536, "request too large");
    let args: Value = serde_json::from_slice(&bytes)?;
    let s = |name: &str| args[name].as_str().unwrap_or("");
    let data = Path::new(s("workspace"));
    ensure!(data.is_absolute() && data.is_dir(), "invalid workspace");
    let id = s("source_id");
    let rel = Path::new(s("relative"));
    let extensions = (!s("extensions").is_empty()).then(|| {
        s("extensions")
            .split(',')
            .map(|v| v.trim().trim_start_matches('.').to_lowercase())
            .collect()
    });
    let result = match s("action") {
        "browse" => kb_core::large_source::browse(
            data,
            id,
            rel,
            kb_core::large_source::BrowseOptions {
                offset: args["offset"].as_u64().unwrap_or(0) as usize,
                filter: s("filter"),
                term: s("term"),
                extensions,
                exclude: s("exclude"),
            },
        )?,
        "pause" | "resume" | "priority" => {
            kb_core::large_source::control(
                data,
                id,
                s("action"),
                rel,
                extensions,
                s("exclude"),
                Some(crate::emit_scan_progress),
            )
            .await?
        }
        "feedback" => {
            let record = kb_core::workspace::evidence(
                data,
                s("object_id"),
                Some(args["file_version"].as_i64().context("missing version")?),
            )?;
            ensure!(record.status == "current", "原文已更新，请重新检索后反馈。");
            feedback::record_verified(data, "desktop", &args)?
        }
        _ => bail!("unknown action"),
    };
    println!("{result}");
    Ok(())
}

pub fn personalize(data: &Path, q: &str, result: &mut Value, key: &str, limit: usize) {
    let Ok(votes) = feedback::votes(data, "desktop", q) else {
        return;
    };
    if votes.is_empty() {
        return;
    }
    let generation = result["generation"].as_i64();
    let Some(rows) = result[key].as_array_mut() else {
        return;
    };
    feedback::rank(rows, &votes);
    if let Some(v) = votes
        .iter()
        .find(|v| v.missed && v.score > 0 && !rows.iter().any(|row| feedback::matches(row, v)))
        && let Ok(record) = kb_core::workspace::evidence(data, &v.id, Some(v.version))
        && record.status == "current"
        && Some(record.generation) == generation
        && let Some(source) = record.source
    {
        let excerpt = record
            .excerpt
            .or(record.text)
            .unwrap_or_default()
            .chars()
            .take(700)
            .collect::<String>();
        let row = json!({"object_id":v.id,"source":source,"excerpt":excerpt,"kind":record.kind,"path":[],"depth":0,"feedback_recall":true});
        rows.insert(if limit > 1 && !rows.is_empty() { 1 } else { 0 }, row);
        rows.truncate(limit);
        if key == "matches"
            && let Some(other) = result["related"].as_array_mut()
        {
            other.retain(|row| !feedback::matches(row, v));
        }
    }
}
