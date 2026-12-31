use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    process::Command,
};

use anyhow::{Context, Result, bail, ensure};

mod agent;
mod answer;
mod curate;
mod collection;
mod dossier;
mod format_agent;
mod large_source;
mod llm;
mod vision;
mod speech_setup;
mod mcp_worker;
mod model_setup;
mod multimodal_search;
mod plugins;
mod proactive;
mod related;
mod desktop_read;
mod desktop_index;
mod library_action;
mod insights;
mod sql;

fn extensions(selection: Option<&str>) -> Result<Option<BTreeSet<String>>> {
    let Some(list) = selection else {
        return Ok(None);
    };
    if list.trim().eq_ignore_ascii_case("all") {
        return Ok(None);
    }
    let types: BTreeSet<_> = list
        .split(',')
        .map(|ext| ext.trim().to_lowercase())
        .collect();
    ensure!(
        types.iter().all(|ext| !ext.is_empty() && ext != "all"),
        "use a list of file extensions or all"
    );
    Ok(Some(types))
}

async fn ingest_model(
    data: &Path,
    model_dir: Option<&Path>,
    test: bool,
) -> Result<Option<Option<kb_core::embedding::LocalModel>>> {
    ensure!(
        !(model_dir.is_some() && test),
        "choose --model-dir or --embedding test"
    );
    if test {
        return Ok(Some(None));
    }
    if model_dir.is_none()
        && data.join(".knowledge-workspace").exists()
        && kb_core::status(data).await?.active_generation.is_some()
    {
        return Ok(None);
    }
    let directory = model_dir
        .unwrap_or_else(|| Path::new(".local/models/multilingual-e5-small"))
        .to_owned();
    let model = tokio::task::spawn_blocking(move || {
        kb_core::embedding::LocalModel::from_directory(&directory)
    })
    .await??;
    Ok(Some(Some(model)))
}

fn emit_scan_progress(progress: kb_core::ingestion::ScanProgress<'_>) {
    if let Ok(json) = serde_json::to_string(&progress) {
        eprintln!("KB_SCAN_PROGRESS {json}");
    }
}

fn main() -> Result<()> {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    let command = args.first().and_then(|a| a.to_str()).unwrap_or("--help");
    if matches!(command, "ingest"|"ingest-ssh"|"large-source"|"reembed"|"vision-index"|"vision-search"|"model-prepare") { kb_core::embedding::assets::enable(); }
    if command == "e5-worker" && args.len() == 1 {
        return kb_core::embedding::remote::serve();
    }
    let runtime = tokio::runtime::Runtime::new()?;
    let result = runtime.block_on(run(command, &args));
    if matches!(command, "sql" | "ask" | "index-agent" | "__maintain-facts") && result.is_err() {
        // A blocking file read or model inference may outlive a cancelled future.
        // Index writers drain native generation work before returning here.
        runtime.shutdown_timeout(std::time::Duration::from_millis(200));
    }
    result
}

async fn run(command: &str, args: &[std::ffi::OsString]) -> Result<()> {
    match command {
        "__library-action" if args.len()==1 => library_action::run().await?,
        "__desktop-read" if args.len()==1 => desktop_read::serve(false).await?,
        "__desktop-index" if args.len()==1 => desktop_read::serve(true).await?,
        "__format-plan" if args.len() == 1 => format_agent::run().await?,
        "__connector-plan" if args.len() == 1 => {
            use std::io::Read;
            let mut bytes = Vec::new();
            std::io::stdin().take(32769).read_to_end(&mut bytes)?;
            ensure!(bytes.len() <= 32768, "connector description too large");
            let req: serde_json::Value = serde_json::from_slice(&bytes)?;
            let output: serde_json::Value = llm::Client::new(Default::default(), 30_000)?
                .request(req["system"].as_str().context("missing plan instructions")?, &req["input"], None)
                .await?;
            println!("{output}");
        }
        "__archive-profile" if args.len() == 3 => {
            let profile = kb_core::archive_worker::profile(
                Path::new(&args[1]), args[2].to_str().context("invalid model")?,
            ).await?;
            println!("{}", serde_json::to_string(&profile)?);
        }
        "__archive-worker" if args.len() == 1 => kb_core::archive_worker::serve().await?,
        "__replica" if args.len() == 1 => kb_core::replica::serve().await?,
        "memory-curate" => curate::run(&args[1..]).await?,
        "answer" | "methods" => answer::run(command, &args[1..]).await?,
        "dossier" => dossier::run(&args[1..]).await?,
        "vision-index" | "vision-search" => vision::run(command, &args[1..]).await?,
        "multimodal-search" => multimodal_search::run(&args[1..]).await?,
        "llm-auth" => llm::enterprise::run(&args[1..]).await?,
        "plugin" => plugins::run(&args[1..]).await?,
        "scan-shards" => collection::scan(&args[1..]).await?,
        "large-source" => large_source::run(&args[1..]).await?,
        "cross-links" => {
            ensure!(args.len()==2,"usage: kb cross-links WORKSPACE");
            println!("{}",serde_json::json!({"changed_objects":kb_core::cross_graph::refresh(Path::new(&args[1]))?}));
        }
        "visual-evidence" | "visual-answer" | "audio-evidence" => sql::run(command, &args[1..]).await?,
        "model-install" => {
            ensure!(args.len() == 2, "usage: kb model-install e5|vision|speech|status");
            match args[1].to_str() {
                Some("status") => {
                    let vision = vision::prepare(None, false).await?;
                    let ready = serde_json::json!({
                        "e5": kb_core::embedding::desktop_model_candidates()
                            .any(|dir| kb_core::embedding::verify_assets(&dir).is_ok()),
                        "vision": kb_core::vision::verify_assets(&vision).is_ok(),
                        "speech": kb_core::speech::Speech::installed().is_ok_and(|s| s.is_some()),
                    });
                    println!("{ready}");
                }
                Some("e5") => {
                    let directory = model_setup::prepare(None, None, true).await?;
                    println!("{}", serde_json::json!({"directory":directory}));
                }
                Some("vision") => {
                    let directory = vision::prepare(None, true).await?;
                    kb_core::vision::verify_assets(&directory)?;
                    println!("{}", serde_json::json!({"directory":directory}));
                }
                Some("speech") => speech_setup::prepare().await?,
                _ => anyhow::bail!("usage: kb model-install e5|vision|speech|status"),
            }
        }
        "speech-prepare" => {
            ensure!(args.len()==1,"usage: kb speech-prepare");
            speech_setup::prepare().await?;
        }
        "federate" => collection::query(&args[1..]).await?,
        "im-preview" => {
            ensure!(
                args.len() == 3 && args[1] == "--file",
                "usage: kb im-preview --file EXPORT.json"
            );
            println!(
                "{}",
                serde_json::json!({"conversations":kb_core::ingestion::preview_im(Path::new(&args[2]))?})
            );
        }
        "search-suite" => {
            ensure!(
                args.len() == 4 && args[2] == "--data-dir",
                "usage: kb search-suite CASES.json --data-dir PATH"
            );
            let file = Path::new(&args[1]);
            ensure!(
                file.metadata()?.len() <= 1024 * 1024,
                "search suite exceeds 1 MiB"
            );
            let cases: Vec<serde_json::Value> = serde_json::from_slice(&std::fs::read(file)?)?;
            ensure!(
                (1..=512).contains(&cases.len()),
                "search suite must contain 1..512 cases"
            );
            let mut session = kb_core::SearchSession::open(Path::new(&args[3])).await?;
            for case in cases {
                let id = case["id"].as_str().context("missing case id")?;
                let mode = case["mode"].as_str().context("missing mode")?.parse()?;
                let question = case["query"].as_str().context("missing query")?;
                let number = |name: &str, default: usize| -> Result<usize> {
                    case.get(name)
                        .map(|value| {
                            let number = value.as_u64().context("invalid search-suite option")?;
                            Ok(usize::try_from(number)?)
                        })
                        .unwrap_or(Ok(default))
                };
                let source_id = case
                    .get("source_id")
                    .map(|v| v.as_str().context("invalid source ID").map(str::to_owned))
                    .transpose()?;
                let start = std::time::Instant::now();
                let bundle = session
                    .search(
                        question,
                        kb_core::SearchOptions {
                            source_id,
                            retrieval_mode: mode,
                            top_k: number("top_k", 20)?,
                            limit: number("limit", 20)?,
                            hops: number("hops", 0)?,
                            ..Default::default()
                        },
                    )
                    .await?;
                println!(
                    "{}",
                    serde_json::json!({"id": id, "ms": start.elapsed().as_secs_f64()*1000.0, "bundle": bundle})
                );
            }
        }
        "related" => related::run(&args[1..]).await?,
        "proactive" => proactive::run(&args[1..])?,
        "--version" | "-V" if args.len() == 1 => println!("kb {}", env!("CARGO_PKG_VERSION")),
        "--help" | "-h" if args.len() <= 1 => {
            println!(
                "kb related QUERY --data-dir PATH [--retrieval-mode vector|lexical|hybrid|contextual|guided|prepared] [--threshold N] [--top-k N] [--page-size N] [--cursor TOKEN]"
            );
            println!(
                "kb scan-shards COLLECTION SOURCE COUNT MODEL_DIR|test [--refresh] [--steps N]"
            );
            println!(
                "kb federate MANIFEST|COLLECTION search QUERY [MODE] | sql SELECT | evidence LEAF ID VERSION"
            );
            println!(
                "kb table DATA_DIR QUESTION [SOURCE_ID]\nkb ingest-ssh ABSOLUTE_SSH_CONFIG HOST_ALIAS --root PATH [ingest options] (sends text passages to trusted host)\nkb ingest --root PATH [--data-dir PATH] [--max-files N] [--extensions pdf,docx,pptx,md,txt] [--model-dir PATH | --embedding test]\nkb reembed --model-dir PATH [--data-dir PATH]\nkb search QUERY [--data-dir PATH] [--retrieval-mode vector|lexical|hybrid|contextual|guided|prepared] [--source-id ID] [--focus-object ID] [--top-k N] [--hops N] [--limit N] [--baseline]\nkb status [--data-dir PATH]\nkb repair [--data-dir PATH]\nkb smoke [--data-dir PATH]\n\nKnowledge workspace defaults to .local/knowledge.\nNew workspaces use local multilingual-e5-small from .local/models/multilingual-e5-small. Run scripts/setup-local-model.ps1 first. Existing workspaces retain their published model unless explicitly changed.\nIngest only reads the authorized root. PDF and Office extraction preserve page, slide or line locations. Set KB_OCR_TESSERACT to enable local OCR on image-only PDF pages."
            );
            println!(
                "File-type policy: ingest --extensions md,txt (replaces the indexed file-type selection for this root)."
            );
            println!("{}", sql::HELP);
            println!("kb impact --symbol NAME [--state FIELD_OR_ENUM] --data-dir PATH");
            println!(
                "kb answer --question TEXT --data-dir PATH [--source ID ...] [--learn]\nkb memory-curate --profile PATH --data-dir DIR --share-memory yes\nkb methods --data-dir DIR [--source ID ...] [--withdraw RECORD --revision N]\nkb dossier --data-dir DIR --source ID --query TERM [--git ROOT] [--markdown]\nkb evidence --object-id ID [--file-version N] [--data-dir PATH]\nkb preview --root DIR [--extensions CSV]\nkb sources [--data-dir PATH]\nkb source-set --source-id ID --enabled yes|no [--data-dir PATH]\nkb source-remove --source-id ID [--data-dir PATH]\nkb backup --data-dir WORKSPACE --backup-dir NEW_DIR\nkb restore --backup-dir BACKUP --data-dir NEW_DIR"
            );
            println!(
                "kb mcp --profile PATH   Run the local MCP server with an explicit connection profile."
            );
            println!(
                "kb workspace-size --data-dir PATH\nkb workspace-migrate --data-dir PATH --destination NEW_DIR"
            );
            println!("{}", kb_agent_bridge::REMOTE_HELP);
            println!("{}", sql::CONTEXT_HELP);
            println!("{}", plugins::HELP);
            println!("kb llm-auth login|status|refresh|revoke|forget");
            println!("kb model-install e5|vision|speech|status\nkb speech-prepare\nkb audio-evidence --data-dir PATH --object-id ID --file-version N");
            println!("kb vision-index --data-dir PATH [--model-dir PATH] [--profile fixed|naflex-int8] [--source-id ID]\nkb vision-search --query TEXT --data-dir PATH [--model-dir PATH] [--profile fixed|naflex-int8] [--source-id ID] [--top-k N]\nkb visual-answer --data-dir PATH --references JSON --question TEXT --share-visual yes");
            println!("kb cross-links WORKSPACE\nkb visual-evidence --data-dir PATH --object-id ID --file-version N\nkb visual-answer --data-dir PATH --object-id ID --file-version N --question TEXT --share-visual yes");
            println!("kb multimodal-search --query TEXT --data-dir PATH [--source-id ID] [--top-k N] [--graph off|media|all] [--llm off|plan|text|visual]");
        }
        "mcp" => kb_agent_bridge::stdio(&args[1..], Some(std::env::current_exe()?)).await?,
        "model-prepare" => model_setup::run(&args[1..]).await?,
        "remote" => kb_agent_bridge::remote(&args[1..], Some(std::env::current_exe()?)).await?,
        "__workspace-init" if args.len() == 2 => {
            kb_core::workspace::initialize(Path::new(&args[1]))?;
            println!("{{}}");
        }
        "__maintain-slides" if args.len()==3 => {
            let batch=kb_core::slide::maintain(Path::new(&args[1]),Path::new(&args[2]))?;
            let (objects,images,formulas)=batch.unwrap_or_default();
            println!("{}",serde_json::json!({"objects":objects,"images":images,"formulas":formulas,"remaining":batch.is_some()}));
        }
        "table" if args.len()==3 || args.len()==4 => {
            let q=args[2].to_str().context("invalid table question")?;
            let view=kb_core::tables::query(Path::new(&args[1]),args.get(3).and_then(|s|s.to_str()),q)?;
            println!("{}",serde_json::to_string_pretty(&view)?);
        }
        "__maintain-facts" => {
            ensure!(
                args.len() == 3,
                "expected workspace and authorized source paths"
            );
            let result = agent::maintain_facts(Path::new(&args[1]), Path::new(&args[2])).await?;
            println!("{}", result);
        }
        "__mcp-query" | "__mcp-ask" => mcp_worker::run(&args[1..], command == "__mcp-ask").await?,
        "__mcp-memory-score" => mcp_worker::memory_score(&args[1..]).await?,
        "__mcp-host-facts" => mcp_worker::host_facts(&args[1..])?,
        "__mcp-view" => mcp_worker::view(&args[1..]).await?,
        "__mcp-catalog" if args.len() == 1 => println!("{}", kb_core::unified::catalog(false)),
        "insights" | "sql" | "catalog" | "ask" | "index-agent" | "facts" | "llm-config" | "fraud-init"
        | "fraud-bench" | "impact" | "evidence" | "preview" | "sources" | "source-set" | "source-remove"
        | "backup" | "restore" | "workspace-migrate" | "workspace-size" | "agent-context" => {
            Box::pin(sql::run(command, &args[1..])).await?
        }
        "smoke" => {
            let directory = if args.len() == 1 {
                PathBuf::from(".local/smoke")
            } else if args.len() == 3 && args[1] == "--data-dir" {
                PathBuf::from(&args[2])
            } else {
                bail!("usage: kb smoke [--data-dir PATH]");
            };
            std::fs::create_dir_all(&directory)?;
            let root = tempfile::Builder::new()
                .prefix("run-")
                .tempdir_in(&directory)?
                .keep();
            let run = root.join("data");
            eprintln!("Smoke artifacts: {}", root.display());
            let executable = std::env::current_exe()?;
            for phase in ["__smoke-write", "__smoke-verify", "__smoke-verify"] {
                let status = Command::new(&executable)
                    .arg(phase)
                    .arg(&run)
                    .status()
                    .with_context(|| format!("start child process {phase}"))?;
                ensure!(
                    status.success(),
                    "{phase} failed ({status}); retained artifacts: {}",
                    root.display()
                );
            }
            println!(
                "PASS: SQLite + LanceDB + LadybugDB persisted; DataFusion JOIN verified in two fresh processes."
            );
        }
        "__smoke-write" | "__smoke-verify" => {
            ensure!(args.len() == 2, "internal smoke phase requires a directory");
            let directory = PathBuf::from(&args[1]);
            if command == "__smoke-write" {
                kb_engine_smoke::write(&directory)
                    .await
                    .context("write smoke fixture")?;
            } else {
                let report = kb_engine_smoke::verify(&directory)
                    .await
                    .context("verify persisted smoke fixture")?;
                println!("{}", serde_json::to_string_pretty(&report)?);
            }
        }
        "ingest-ssh" if args.len() >= 5 => {
            let target = kb_core::embedding::remote::Target::new(
                PathBuf::from(&args[1]), args[2].to_str().context("invalid SSH alias")?,
            )?;
            println!("{}", serde_json::to_string_pretty(&desktop_index::ingest_job(&args[3..], Some(target)).await?)?);
        }
        "ingest" => println!("{}",serde_json::to_string_pretty(&desktop_index::ingest(&args[1..]).await?)?),
        "search" | "status" | "repair" | "reembed" => {
            let mut values = std::collections::BTreeMap::new();
            let mut baseline = false;
            let mut position = 1;
            let question = if command == "search" {
                let value = args
                    .get(1)
                    .and_then(|v| v.to_str())
                    .context("usage: kb search QUERY [options]")?
                    .to_owned();
                position = 2;
                Some(value)
            } else {
                None
            };
            while position < args.len() {
                let key = args[position].to_str().context("invalid option")?;
                if key == "--baseline" && command == "search" {
                    baseline = true;
                    position += 1;
                    continue;
                }
                let allowed = key == "--data-dir"
                    || command == "reembed" && key == "--model-dir"
                    || command == "search"
                        && matches!(
                            key,
                            "--top-k"
                                | "--hops"
                                | "--limit"
                                | "--retrieval-mode"
                                | "--source-id"
                                | "--focus-object"
                        );
                ensure!(allowed, "unknown option {key}");
                let value = args.get(position + 1).context("option requires a value")?;
                ensure!(
                    values.insert(key.to_owned(), value.clone()).is_none(),
                    "duplicate option {key}"
                );
                position += 2;
            }
            let data = values
                .get("--data-dir")
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from(".local/knowledge"));
            let number = |key: &str, default: usize| -> Result<usize> {
                values
                    .get(key)
                    .map(|v| {
                        v.to_str()
                            .context("invalid number")?
                            .parse::<usize>()
                            .map_err(Into::into)
                    })
                    .unwrap_or(Ok(default))
            };
            match command {
                "search" => {
                    let source_id = values
                        .get("--source-id")
                        .map(|v| v.to_str().context("invalid source ID").map(str::to_owned))
                        .transpose()?;
                    let retrieval_mode = values
                        .get("--retrieval-mode")
                        .map(|v| v.to_str().context("invalid retrieval mode")?.parse())
                        .transpose()?
                        .unwrap_or(kb_core::RetrievalMode::Vector);
                    let default_hops = if source_id.is_some()
                        || matches!(
                            retrieval_mode,
                            kb_core::RetrievalMode::Contextual
                                | kb_core::RetrievalMode::Guided
                                | kb_core::RetrievalMode::Prepared
                        ) {
                        0
                    } else {
                        2
                    };
                    let options = kb_core::SearchOptions {
                        retrieval_mode,
                        focus_object: values
                            .get("--focus-object")
                            .map(|id| {
                                id.to_str()
                                    .context("invalid focus object")
                                    .map(str::to_owned)
                            })
                            .transpose()?,
                        top_k: number("--top-k", 10)?,
                        hops: if baseline {
                            0
                        } else {
                            number("--hops", default_hops)?
                        },
                        source_id,
                        limit: number("--limit", 100)?,
                        ..Default::default()
                    };
                    let bundle =
                        kb_core::search(&data, question.as_deref().unwrap(), options).await?;
                    println!("{}", serde_json::to_string_pretty(&bundle)?);
                }
                "status" => println!(
                    "{}",
                    serde_json::to_string_pretty(&kb_core::status(&data).await?)?
                ),
                "repair" => println!(
                    "{}",
                    serde_json::json!({"repaired_generation":kb_core::repair(&data).await?})
                ),
                "reembed" => {
                    let directory = PathBuf::from(
                        values
                            .get("--model-dir")
                            .context("reembed requires --model-dir")?,
                    );
                    let model = kb_core::embedding::LocalModel::from_directory(&directory)?;
                    println!(
                        "{}",
                        serde_json::json!({"reembedded_generation": kb_core::reembed(&data, model).await?})
                    );
                }
                _ => unreachable!(),
            }
        }
        _ => bail!("unknown command; run kb --help"),
    }
    Ok(())
}
