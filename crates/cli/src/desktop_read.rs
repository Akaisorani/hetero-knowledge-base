//! Private desktop pipe. Reopen the workspace for every request. Keep only verified inference assets and sessions warm.
use anyhow::{Context, Result, bail, ensure};
use std::io::{BufRead, Read, Write};

pub(super) async fn serve(index: bool) -> Result<()> {
    kb_core::embedding::enable_model_reuse();
    let mut input = std::io::stdin().lock();
    loop {
        let mut line = Vec::new();
        if input.by_ref().take(65537).read_until(b'\n', &mut line)? == 0 {
            break;
        }
        ensure!(
            line.len() <= 65536 && line.last() == Some(&b'\n'),
            "invalid request size"
        );
        let args: Vec<String> = serde_json::from_slice(&line)?;
        let result = match if index {
            super::desktop_index::dispatch(&args).await
        } else {
            read(&args).await
        } {
            Ok(body) => serde_json::json!({"ok":body}),
            Err(error) => serde_json::json!({"error":format!("{error:#}")}),
        };
        let mut out = std::io::stdout().lock();
        serde_json::to_writer(&mut out, &result)?;
        out.write_all(b"\n")?;
        out.flush()?;
    }
    Ok(())
}

async fn read(args: &[String]) -> Result<serde_json::Value> {
    ensure!(
        args.len() >= 4 && args.len().is_multiple_of(2) && args[2] == "--data-dir",
        "invalid read request"
    );
    let workspace = std::path::Path::new(&args[3]);
    let question = &args[1];
    match args[0].as_str() {
        "related" => {
            let first = !args[4..].chunks_exact(2).any(|p| p[0] == "--cursor");
            let limit = args[4..]
                .chunks_exact(2)
                .find(|p| p[0] == "--top-k")
                .and_then(|p| p[1].parse::<usize>().ok())
                .unwrap_or(20);
            let args = args[1..]
                .iter()
                .map(std::ffi::OsString::from)
                .collect::<Vec<_>>();
            let mut result = crate::related::query(&args).await?;
            if first {
                crate::library_action::personalize(
                    workspace,
                    question,
                    &mut result,
                    "matches",
                    limit,
                );
            }
            Ok(result)
        }
        "search" => {
            let mut options = kb_core::SearchOptions::default();
            for pair in args[4..].chunks_exact(2) {
                let v = &pair[1];
                match pair[0].as_str() {
                    "--source-id" => options.source_id = Some(v.clone()),
                    "--focus-object" => options.focus_object = Some(v.clone()),
                    "--top-k" => options.top_k = v.parse()?,
                    "--hops" => options.hops = v.parse()?,
                    "--retrieval-mode" => {
                        options.retrieval_mode = v.parse().context("invalid retrieval mode")?
                    }
                    _ => bail!("unknown read option"),
                }
            }
            let plain = options.source_id.is_none()
                && options.focus_object.is_none()
                && matches!(
                    options.retrieval_mode,
                    kb_core::RetrievalMode::Lexical
                        | kb_core::RetrievalMode::Hybrid
                        | kb_core::RetrievalMode::Vector
                );
            let limit = options.top_k;
            let mut result =
                serde_json::to_value(kb_core::search(workspace, question, options).await?)?;
            if plain {
                crate::library_action::personalize(
                    workspace,
                    question,
                    &mut result,
                    "evidence",
                    limit,
                );
            }
            Ok(result)
        }
        _ => bail!("expected a desktop search"),
    }
}
