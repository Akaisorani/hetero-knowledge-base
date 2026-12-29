//! Shared command validation for one-shot and resident index jobs.
use super::{emit_scan_progress, extensions, ingest_model};
use anyhow::{Context, Result, bail, ensure};
use serde_json::Value;
use std::{
    collections::BTreeSet,
    ffi::OsString,
    path::{Path, PathBuf},
};

pub(super) async fn dispatch(args: &[String]) -> Result<Value> {
    let (command, rest) = args.split_first().context("missing index command")?;
    let args = rest.iter().map(OsString::from).collect::<Vec<_>>();
    match (command.as_str(), args.as_slice()) {
        ("model-prepare", args) if args.iter().any(|a| a == "--for-index") => {
            super::model_setup::dispatch(args).await
        }
        ("ingest", args) => ingest(args).await,
        ("large-source", [scan, data, id, options @ ..]) if scan == "scan" => {
            super::large_source::scan(Path::new(data), id, options).await
        }
        ("vision-index", args) => super::vision::dispatch("vision-index", args).await,
        _ => bail!("invalid index request"),
    }
}
pub(super) async fn ingest(args: &[OsString]) -> Result<Value> {
    ingest_job(args, None).await
}
pub(super) async fn ingest_job(args: &[OsString], ssh: Option<kb_core::embedding::remote::Target>) -> Result<Value> {
    let mut values = std::collections::BTreeMap::new();
    ensure!(args.len().is_multiple_of(2), "option requires a value");
    for pair in args.chunks_exact(2) {
        let key = pair[0].to_str().context("invalid option")?;
        ensure!(
            key == "--data-dir"
                || matches!(
                    key,
                    "--root"
                        | "--max-files"
                        | "--extensions"
                        | "--exclude"
                        | "--model-dir"
                        | "--embedding"
                        | "--im-conversations"
                        | "--expected-source-id"
                        | "--connector-commit"
                ),
            "unknown option {key}"
        );
        ensure!(
            values.insert(key, &pair[1]).is_none(),
            "duplicate option {key}"
        );
    }
    let data = values
        .get("--data-dir")
        .map(|v| PathBuf::from(*v))
        .unwrap_or_else(|| PathBuf::from(".local/knowledge"));
    let root = PathBuf::from(
        values
            .get("--root")
            .context("ingest requires an explicit --root directory or chat export")?,
    );
    let options = kb_core::ingestion::ScanOptions {
        connector_commit: values.get("--connector-commit")
            .map(|value| value.to_string_lossy().into_owned()),
        exclude: values
            .get("--exclude")
            .map(|v| v.to_string_lossy().into_owned())
            .unwrap_or_default(),
        im_conversations: values
            .get("--im-conversations")
            .map(|v| -> Result<_> {
                let ids: BTreeSet<_> = v
                    .to_str()
                    .context("invalid conversation list")?
                    .split(',')
                    .map(|s| s.trim().to_owned())
                    .collect();
                ensure!(
                    ids.len() <= 128
                        && ids
                            .iter()
                            .all(|s| s.starts_with("im-conversation-") && s.len() == 80),
                    "use comma-separated selection_id values from im-preview"
                );
                Ok(ids)
            })
            .transpose()?,
        max_files: values
            .get("--max-files")
            .map(|v| {
                v.to_str()
                    .context("invalid number")?
                    .parse::<usize>()
                    .context("invalid max files")
            })
            .transpose()?
            .unwrap_or(kb_core::ingestion::DEFAULT_MAX_FILES),
        progress: (std::env::var_os("KB_SCAN_PROGRESS").as_deref()
            == Some(std::ffi::OsStr::new("1")))
        .then_some(emit_scan_progress),
        expected_source_id: values
            .get("--expected-source-id")
            .map(|value| {
                value
                    .to_str()
                    .context("invalid expected source ID")
                    .map(str::to_owned)
            })
            .transpose()?,
        extensions: extensions(
            values
                .get("--extensions")
                .map(|value| value.to_str().context("invalid extensions"))
                .transpose()?,
        )?,
        ..Default::default()
    };
    ensure!(
        values.get("--embedding").is_none_or(|v| *v == "test"),
        "only explicit --embedding test is supported; local models use --model-dir"
    );
    let selected = ingest_model(
        &data,
        values.get("--model-dir").map(Path::new),
        values.contains_key("--embedding"),
    )
    .await?;
    let report = if let Some(target) = ssh {
        kb_core::ingest_with_ssh(&data, &root, options, selected, target).await?
    } else {
        kb_core::ingest_with_model(&data, &root, options, selected).await?
    };
    Ok(serde_json::to_value(report)?)
}
