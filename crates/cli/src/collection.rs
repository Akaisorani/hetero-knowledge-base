use anyhow::{Context, Result, bail, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
};

const STATE: &str = "scan-state.json";
const MAX_LEAVES: usize = 256;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Scan {
    root: PathBuf,
    count: u16,
    next: u16,
    engine: String,
    #[serde(default)]
    inventory: Option<uuid::Uuid>,
}

fn read<T: serde::de::DeserializeOwned>(path: &Path) -> Result<T> {
    let mut bytes = Vec::new();
    fs::File::open(path)?.take(65_537).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65_536, "collection manifest exceeds 64 KiB");
    Ok(serde_json::from_slice(&bytes)?)
}

fn write_json(dir: &Path, name: &str, data: &impl Serialize) -> Result<()> {
    let mut stage = tempfile::NamedTempFile::new_in(dir)?;
    serde_json::to_writer(&mut stage, data)?;
    stage.flush()?;
    stage.as_file().sync_all()?;
    stage.persist(dir.join(name))?;
    Ok(())
}

fn shard(dir: &Path, index: u16) -> PathBuf {
    dir.join(format!("shard-{index:03}"))
}

pub async fn scan(args: &[std::ffi::OsString]) -> Result<()> {
    let [dir, root, count, engine, tail @ ..] = args else {
        bail!(
            "usage: kb scan-shards COLLECTION SOURCE COUNT MODEL_DIR|test [--refresh] [--steps N]"
        )
    };
    let get = |value: &std::ffi::OsStr| -> Result<String> {
        Ok(value
            .to_str()
            .context("expected Unicode argument")?
            .to_owned())
    };
    let count: u16 = get(count)?.parse()?;
    let mut steps = count;
    let mut refresh = false;
    match tail {
        [] => {}
        [flag] if flag == "--refresh" => refresh = true,
        [flag, n] if flag == "--steps" => steps = get(n)?.parse()?,
        [flag, limit, n] if flag == "--refresh" && limit == "--steps" => {
            refresh = true;
            steps = get(n)?.parse()?;
        }
        _ => bail!("use optional --refresh [--steps N] or --steps N"),
    }
    ensure!(
        (2..=256).contains(&count) && steps > 0,
        "require 2..256 shards and positive steps"
    );
    let root = kb_core::ingestion::canonical(Path::new(root))?;
    ensure!(root.is_dir(), "source must be a directory");
    let dir = std::path::absolute(dir)?;
    if !dir.exists() {
        let parent =
            kb_core::ingestion::canonical(dir.parent().context("collection needs a parent")?)?;
        let destination = parent.join(
            dir.file_name()
                .context("collection needs a directory name")?,
        );
        ensure!(
            !destination.starts_with(&root) && !root.starts_with(&destination),
            "collection and source must not overlap"
        );
        fs::create_dir(&destination)?;
    }
    let dir = kb_core::ingestion::canonical(&dir)?;
    ensure!(
        !dir.starts_with(&root) && !root.starts_with(&dir),
        "collection and source must not overlap"
    );
    let engine = if engine == "test" {
        "test".to_owned()
    } else {
        kb_core::ingestion::canonical(Path::new(engine))?
            .to_str()
            .context("invalid model directory")?
            .to_owned()
    };
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(dir.join(".scan-lock"))?;
    lock.try_lock()?;
    let path = dir.join(STATE);
    let mut scan = if path.try_exists()? {
        let scan: Scan = read(&path)?;
        ensure!(
            scan.root == root && scan.count == count && scan.next <= count && scan.engine == engine,
            "collection source, partition count or model differs from checkpoint"
        );
        scan
    } else {
        ensure!(
            fs::read_dir(&dir)?.count() == 1,
            "choose an empty collection directory"
        );
        let scan = Scan {
            root,
            count,
            next: 0,
            engine,
            inventory: None,
        };
        write_json(&dir, STATE, &scan)?;
        scan
    };
    if scan.next == scan.count && !refresh {
        println!(
            "{}",
            json!({"completed":count,"count":count,"finished":true})
        );
        return Ok(());
    }
    let planned: Vec<Vec<PathBuf>> = if scan.inventory.is_none() || refresh {
        let root = scan.root.clone();
        let items = tokio::task::spawn_blocking(move || {
            kb_core::ingestion::partition_inventory(&root, count)
        })
        .await??;
        let inventory = uuid::Uuid::new_v4();
        write_json(&dir, &format!("inventory-{inventory}.json"), &items)?;
        let prior = scan.inventory.replace(inventory);
        scan.next = 0;
        write_json(&dir, STATE, &scan)?;
        if let Some(prior) = prior {
            fs::remove_file(dir.join(format!("inventory-{prior}.json")))?;
        }
        items
    } else {
        let inventory = scan.inventory.context("scan inventory is missing")?;
        let path = dir.join(format!("inventory-{inventory}.json"));
        let file = fs::File::open(path)?;
        ensure!(
            file.metadata()?.len() <= 512 * 1024 * 1024,
            "scan inventory exceeds 512 MiB"
        );
        serde_json::from_reader(std::io::BufReader::new(file))?
    };
    ensure!(
        planned.len() == usize::from(count),
        "scan inventory does not match shard count"
    );
    let end = scan.next.saturating_add(steps).min(scan.count);
    for index in scan.next..end {
        let data = shard(&dir, index);
        let options = kb_core::ingestion::ScanOptions {
            shard: Some((index, count)),
            planned_paths: Some(planned[usize::from(index)].clone()),
            ..Default::default()
        };
        let model = super::ingest_model(
            &data,
            (scan.engine != "test").then(|| Path::new(&scan.engine)),
            scan.engine == "test",
        )
        .await?;
        let report = kb_core::ingest_with_model(&data, &scan.root, options, model)
            .await
            .with_context(|| format!("shard {index}/{count} remains pending; rerun to resume"))?;
        scan.next = index + 1;
        write_json(&dir, STATE, &scan)?;
        eprintln!(
            "Published shard {}/{} at generation {:?}",
            scan.next, count, report.generation
        );
    }
    println!(
        "{}",
        json!({"completed":scan.next,"count":count,"finished":scan.next==count})
    );
    Ok(())
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Leaf {
    id: String,
    workspace: Option<PathBuf>,
    credential: Option<PathBuf>,
}

fn leaves(path: &Path) -> Result<Vec<Leaf>> {
    let leaves = if path.is_dir() {
        let state: Scan = read(&path.join(STATE))?;
        ensure!(
            (2..=256).contains(&state.count) && state.next <= state.count,
            "invalid collection state"
        );
        (0..state.count)
            .map(|index| Leaf {
                id: format!("shard-{index:03}"),
                workspace: Some(shard(path, index)),
                credential: None,
            })
            .filter(|leaf| {
                leaf.workspace
                    .as_ref()
                    .is_some_and(|path| path.join(".knowledge-workspace").is_file())
            })
            .collect::<Vec<_>>()
    } else {
        read(path)?
    };
    ensure!(
        !leaves.is_empty() && leaves.len() <= MAX_LEAVES,
        "collection requires 1..256 queryable leaves"
    );
    let parent = if path.is_dir() {
        Path::new(".")
    } else {
        path.parent().unwrap_or(Path::new("."))
    };
    let mut ids = BTreeSet::new();
    let mut targets = BTreeSet::new();
    leaves
        .into_iter()
        .map(|mut leaf| {
            ensure!(
                !leaf.id.is_empty() && leaf.id.len() <= 64 && ids.insert(leaf.id.clone()),
                "invalid or duplicate leaf ID"
            );
            let selected = match (&mut leaf.workspace, &mut leaf.credential) {
                (Some(workspace), None) => workspace,
                (None, Some(credential)) => credential,
                _ => bail!("leaf must supply either workspace or credential"),
            };
            let absolute = std::path::absolute(parent.join(&*selected))?;
            *selected = kb_core::ingestion::canonical(&absolute).unwrap_or(absolute);
            ensure!(targets.insert(selected.clone()), "duplicate leaf target");
            Ok(leaf)
        })
        .collect()
}

async fn call(leaf: &Leaf, operation: &str, args: Value) -> Result<Value> {
    if let Some(credential) = &leaf.credential {
        return kb_agent_bridge::call_remote(credential, operation, &args).await;
    }
    let data = leaf.workspace.as_deref().context("missing workspace")?;
    match operation {
        "search_knowledge" => {
            let limit = args["limit"].as_u64().context("expected limit")? as usize;
            let mode = args["retrieval_mode"]
                .as_str()
                .context("expected retrieval mode")?
                .parse()?;
            let query = args["query"].as_str().context("expected query")?;
            let result = kb_core::search(
                data,
                query,
                kb_core::SearchOptions {
                    retrieval_mode: mode,
                    top_k: limit,
                    limit,
                    hops: 0,
                    ..Default::default()
                },
            )
            .await?;
            Ok(json!({"generation":result.generation,"citations":result.evidence}))
        }
        "get_evidence" => {
            let id = args["object_id"].as_str().context("expected object ID")?;
            let version = args["file_version"]
                .as_i64()
                .context("expected file version")?;
            Ok(serde_json::to_value(kb_core::workspace::evidence(
                data,
                id,
                Some(version),
            )?)?)
        }
        "query_sql" => {
            let sql = args["sql"].as_str().context("expected SQL")?;
            let result = kb_core::unified::prepare_agent_remote(data, sql, 20_000, &[])
                .await?
                .execute(100)
                .await?;
            Ok(json!({"columns":result.columns,"rows":result.rows}))
        }
        _ => bail!("unsupported federation operation"),
    }
}

pub async fn query(args: &[std::ffi::OsString]) -> Result<()> {
    let [manifest, action, payload @ ..] = args else {
        bail!(
            "usage: kb federate MANIFEST|COLLECTION search QUERY [MODE] | sql SELECT | evidence LEAF ID VERSION"
        );
    };
    let arg = |i: usize| -> Result<&str> {
        payload
            .get(i)
            .and_then(|v| v.to_str())
            .context("missing or invalid federation argument")
    };
    let leaves = leaves(Path::new(manifest))?;
    if action == "evidence" && payload.len() == 3 {
        let leaf = leaves
            .iter()
            .find(|leaf| leaf.id == arg(0).unwrap_or(""))
            .context("unknown citation leaf")?;
        let out = call(
            leaf,
            "get_evidence",
            json!({"object_id":arg(1)?,"file_version":arg(2)?.parse::<i64>()?}),
        )
        .await?;
        println!("{}", json!({"leaf":leaf.id,"evidence":out}));
        return Ok(());
    }
    let (tool, input) = match action.to_str() {
        Some("search") if (1..=2).contains(&payload.len()) => {
            let mode = if payload.len() == 2 {
                arg(1)?
            } else {
                "lexical"
            };
            mode.parse::<kb_core::RetrievalMode>()?;
            ensure!(
                !arg(0)?.trim().is_empty() && arg(0)?.len() <= 4096,
                "query must contain 1..4096 bytes"
            );
            (
                "search_knowledge",
                json!({"query":arg(0)?,"retrieval_mode":mode,"graph":false,"limit":20}),
            )
        }
        Some("sql") if payload.len() == 1 && arg(0)?.len() <= 16_384 => {
            ("query_sql", json!({"sql":arg(0)?}))
        }
        _ => bail!("invalid federation operation"),
    };
    let mut outputs = BTreeMap::new();
    let mut errors = BTreeMap::new();
    // Keep at most four native models/remote requests active.
    for batch in leaves.chunks(4) {
        let mut jobs = tokio::task::JoinSet::new();
        for leaf in batch.iter().cloned() {
            let args = input.clone();
            jobs.spawn(async move {
                let result = tokio::time::timeout(
                    std::time::Duration::from_secs(35),
                    call(&leaf, tool, args),
                )
                .await;
                (leaf.id, result)
            });
        }
        while let Some(job) = jobs.join_next().await {
            let (id, result) = job?;
            match result {
                Ok(Ok(result)) => {
                    outputs.insert(id, result);
                }
                Ok(Err(error)) => {
                    errors.insert(id, error.to_string());
                }
                Err(_) => {
                    errors.insert(id, "timeout".to_owned());
                }
            }
        }
    }
    if tool == "query_sql" {
        println!("{}", json!({"leaves":outputs,"errors":errors}));
    } else {
        let mut citations = Vec::new();
        for (leaf, result) in &outputs {
            let mut seen = BTreeSet::new();
            for (rank, citation) in result["citations"]
                .as_array()
                .into_iter()
                .flatten()
                .enumerate()
            {
                let Some(id) = citation["object_id"].as_str() else {
                    continue;
                };
                let Some(version) = citation["file_version"]
                    .as_i64()
                    .or_else(|| citation["source"]["version"].as_i64())
                else {
                    continue;
                };
                if seen.insert((id, version)) {
                    citations.push((rank, leaf, id, version, citation, &result["generation"]));
                }
            }
        }
        // Ranks are comparable across leaves with different embedding models.
        citations.sort_by_key(|(rank, leaf, id, _, _, _)| (*rank, *leaf, *id));
        let top = citations.into_iter().take(20).map(|(rank,leaf,id,version,citation,generation)| json!({
            "leaf":leaf,"rank_in_leaf":rank+1,"object_id":id,"file_version":version,"generation":generation,"citation":citation
        })).collect::<Vec<_>>();
        println!(
            "{}",
            json!({"citations":top,"queried_leaves":outputs.keys().collect::<Vec<_>>(),"errors":errors})
        );
    }
    ensure!(!outputs.is_empty(), "all federation leaves failed");
    Ok(())
}
