use anyhow::{Context, Result, bail, ensure};
use std::{ffi::OsString, path::PathBuf};

pub(crate) async fn run(args: &[OsString]) -> Result<()> {
    println!("{}", query(args).await?);
    Ok(())
}
pub(crate) async fn query(args: &[OsString]) -> Result<serde_json::Value> {
    let question = args
        .first()
        .and_then(|arg| arg.to_str())
        .context("expected related search query")?;
    let mut data = PathBuf::from(".local/knowledge");
    let mut options = kb_core::related::Options::default();
    let mut pairs = args[1..].chunks_exact(2);
    for pair in &mut pairs {
        let key = pair[0].to_str().context("invalid related option")?;
        if key == "--data-dir" {
            data = PathBuf::from(&pair[1]);
            continue;
        }
        let value = pair[1].to_str().context("invalid related option value")?;
        match key {
            "--retrieval-mode" => options.retrieval_mode = value.parse()?,
            "--threshold" => options.threshold = value.parse()?,
            "--top-k" => options.top_k = value.parse()?,
            "--direct-limit" => options.direct_limit = value.parse()?,
            "--page-size" => options.page_size = value.parse()?,
            "--cursor" => options.cursor = Some(value.into()),
            _ => bail!("unknown related option {key}"),
        }
    }
    ensure!(
        pairs.remainder().is_empty(),
        "related option requires a value"
    );
    match kb_core::related::search(&data, question, options).await {
        Ok(page) => Ok(serde_json::to_value(page)?),
        Err(e) if e.is::<kb_core::related::CursorExpired>() => {
            Ok(serde_json::json!({"status":"cursor_expired"}))
        }
        Err(e) => Err(e),
    }
}
