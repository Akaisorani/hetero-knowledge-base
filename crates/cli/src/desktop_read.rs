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
    if matches!(args.first().map(String::as_str), Some("sql" | "ask")) {
        return interactive(args).await;
    }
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
                attach_table(&mut result,workspace,None,question);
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
            let scope=options.source_id.clone();
            let analyze=options.focus_object.is_none();
            let limit = options.top_k;
            let mut result =
                serde_json::to_value(kb_core::search(workspace, question, options).await?)?;
            if analyze {attach_table(&mut result,workspace,scope.as_deref(),question);}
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

// Only accept the private GUI argument contract. No file, API credential,
// write, arbitrary command or environment options on the persistent pipe.
async fn interactive(args: &[String]) -> Result<serde_json::Value> {
    use std::path::Path;
    ensure!(
        args.len() >= 5 && args[3] == "--data-dir" && args.len() % 2 == 1,
        "invalid query arguments"
    );
    let workspace = Path::new(&args[4]);
    let mut fraud = None;
    let mut params = None;
    let mut timeout = None;
    let mut analyzed = false;
    for pair in args[5..].chunks_exact(2) {
        let value = &pair[1];
        match pair[0].as_str() {
            "--fraud-dir" if fraud.is_none() => fraud = Some(Path::new(value)),
            "--params" if params.is_none() => {
                params = Some(serde_json::from_str::<Vec<serde_json::Value>>(value)?)
            }
            "--timeout-ms" if timeout.is_none() => timeout = Some(value.parse::<u64>()?),
            "--mode" if !analyzed && value == "analyzed" => analyzed = true,
            _ => bail!("invalid desktop query option"),
        }
    }
    match (args[0].as_str(), args[1].as_str()) {
        ("ask", "--question") if params.is_none() && timeout.is_none() && !analyzed => {
            let client = crate::llm::Client::new(Default::default(), 90_000)?;
            crate::agent::ask(&client, workspace, fraud, &args[2], false).await
        }
        ("sql", "--query") if analyzed => {
            let result = kb_core::unified::query_analyzed_with_params(
                workspace,
                fraud,
                &args[2],
                timeout.context("missing timeout")?,
                params.as_deref().unwrap_or_default(),
                100_000,
            )
            .await?;
            Ok(serde_json::to_value(result)?)
        }
        _ => bail!("invalid desktop query"),
    }
}

fn attach_table(result:&mut serde_json::Value,workspace:&std::path::Path,scope:Option<&str>,q:&str){
    match kb_core::tables::query(workspace,scope,q){
        Ok(Some(view))=>result["table_analysis"]=view,
        Ok(None)=>{},
        Err(e)=>result["table_analysis"]=serde_json::json!({"notice":format!("无法完成原表计算 · {e}")}),
    }
}
