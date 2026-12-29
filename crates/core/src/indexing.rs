//! Staging and atomic publication of a workspace generation.
use crate::{
    Workspace, WorkspaceStatus, cross_graph, embedding, engines, facts, im,
    ingestion::{self, MAX_WORKSPACE_OBJECTS, MAX_WORKSPACE_TEXT_BYTES, ScanOptions, canonical},
    lexical,
    model::{DIMENSIONS, MODEL, ScanReport, Snapshot},
};
use anyhow::{Context, Result, ensure};
use serde::Serialize;
use std::path::Path;

#[derive(Debug, Serialize)]
pub struct IngestReport {
    pub source_id: String,
    pub generation: Option<i64>,
    pub scan: ScanReport,
    pub objects: usize,
    pub model: String,
    pub reused_generation: bool,
    pub warnings: Vec<String>,
}

pub async fn ingest(
    data: &Path,
    authorized_root: &Path,
    options: ScanOptions,
) -> Result<IngestReport> {
    ingest_with_model(data, authorized_root, options, None).await
}

/// An explicit model selection rebuilds the entire vector generation. Omitted
/// selection retains the published model (legacy workspaces remain readable).
pub async fn ingest_with_model(
    data: &Path,
    authorized_root: &Path,
    options: ScanOptions,
    selected_model: Option<Option<embedding::LocalModel>>,
) -> Result<IngestReport> {
    ingest_with_verified_model(data, authorized_root, options, selected_model, None).await
}

pub(crate) async fn ingest_with_verified_model(
    data: &Path,
    authorized_root: &Path,
    options: ScanOptions,
    selected_model: Option<Option<embedding::LocalModel>>,
    provider: Option<engines::ProviderCache>,
) -> Result<IngestReport> {
    ingest_impl(data,authorized_root,options,selected_model,provider,None).await
}

/// Only the one-shot CLI can pass an explicit trusted processor for one source.
pub async fn ingest_with_ssh(
    data: &Path, authorized_root: &Path, options: ScanOptions,
    selected_model: Option<Option<embedding::LocalModel>>, target: embedding::remote::Target,
) -> Result<IngestReport> {
    ensure!(authorized_root.is_dir() && !matches!(selected_model, Some(None)), "SSH indexing requires a directory and E5");
    ingest_impl(data,authorized_root,options,selected_model,None,Some(target)).await
}

async fn ingest_impl(
    data: &Path, authorized_root: &Path, options: ScanOptions,
    selected_model: Option<Option<embedding::LocalModel>>, provider: Option<engines::ProviderCache>,
    target: Option<embedding::remote::Target>,
) -> Result<IngestReport> {
    let data = data.to_owned();
    let root = authorized_root.to_owned();
    let send = options.progress;
    let mut progress = ingestion::Progress::new(send);
    let progress_root = root.clone();
    let verified = provider.is_some();
    let (workspace, _writer, snapshot, generation, mut report) =
        tokio::task::spawn_blocking(move || {
            stage_source(data, root, options, selected_model, verified)
        })
        .await??;
    if !report.reused_generation {
        let provider = target.map(|target| {
            let pool = embedding::pool::Pool::ssh(target, report.source_id.clone());
            std::sync::Arc::new(std::sync::Mutex::new(Some(pool)))
        }).or(provider);
        build_generation_using(
            &workspace,
            generation.context("missing generation")?,
            snapshot,
            false,
            provider,
            send,
        )
        .await?;
        if let Err(error) = cross_graph::refresh_base(&workspace) {
            report
                .warnings
                .push(format!("cross-partition graph refresh pending: {error:#}"));
        }
    }
    progress.update("complete", &progress_root, 1, Some(1));
    let workspace_root = workspace.root.clone();
    if let Err(error) = tokio::task::spawn_blocking(move || {
        Workspace::open(&workspace_root, None, false)?.purge_inactive()
    })
    .await?
    {
        report
            .warnings
            .push(format!("inactive-generation cleanup pending: {error:#}"));
    }
    Ok(report)
}

// The write guard must survive both staging and publishing.
type StagedSource = (
    Workspace,
    std::fs::File,
    Snapshot,
    Option<i64>,
    IngestReport,
);
fn stage_source(
    data: std::path::PathBuf,
    root: std::path::PathBuf,
    mut options: ScanOptions,
    selected_model: Option<Option<embedding::LocalModel>>,
    verified: bool,
) -> Result<StagedSource> {
    let original = root;
    let root = canonical(&original)?;
    ingestion::check_source_root(&root)?;
    let file_source = root.is_file();
    ensure!(
        root.is_dir()
            || (file_source
                && options.shard.is_none()
                && root.extension().is_some_and(
                    |e| e.eq_ignore_ascii_case("json") || e.eq_ignore_ascii_case("jsonl")
                )),
        "authorized source must be a directory or a JSON/JSONL chat export"
    );
    if file_source {
        ensure!(
            !ingestion::is_link(&std::fs::symlink_metadata(&original)?),
            "chat export must not be a link"
        );
    }
    let workspace = Workspace::open(&data, Some(&root), options.expected_source_id.is_none())?;
    let guard = workspace.lock()?;
    let shard_marker = workspace.root.join(".scan-shard");
    let identity = match (options.shard, options.managed_shard) {
        (Some((index, count)), None) => Some(serde_json::to_vec(&(index, count, &root))?),
        (None, Some(index)) => Some(serde_json::to_vec(&("managed", index, &root))?),
        (None, None) => None,
        _ => anyhow::bail!("ambiguous source partition"),
    };
    match identity {
        Some(identity) => {
            if shard_marker.try_exists()? {
                ensure!(
                    std::fs::read(&shard_marker)? == identity,
                    "workspace belongs to another scan partition"
                );
            } else {
                ensure!(
                    workspace.active()?.is_none(),
                    "cannot partition an existing workspace"
                );
                let mut marker = tempfile::NamedTempFile::new_in(&workspace.root)?;
                std::io::Write::write_all(&mut marker, &identity)?;
                marker.as_file().sync_all()?;
                marker.persist_noclobber(&shard_marker)?;
            }
        }
        None => ensure!(
            !shard_marker.try_exists()?,
            "use scan-shards to maintain this workspace"
        ),
    }
    let source_id = if let Some(id) = options.expected_source_id.take() {
        ensure!(
            crate::workspace::source_list(&workspace)?
                .into_iter()
                .any(|source| source.source_id == id
                    && source.enabled
                    && source.root == root
                    && source.file == file_source),
            "source no longer matches its enabled registration; select it again"
        );
        id
    } else {
        workspace.source(&root, file_source)?
    };
    if let Some(receipt) = options.connector_commit.as_deref() {
        ensure!(receipt.len() == 64 && receipt.bytes().all(|b| b.is_ascii_hexdigit()), "invalid connector manifest digest");
    } else {
        let managed: bool = workspace.catalog()?.query_row(
            "SELECT EXISTS(SELECT 1 FROM knowledge_state WHERE key=?1)",
            [format!("connector:{source_id}")], |r| r.get(0)
        )?;
        ensure!(!managed, "use the connector to refresh this managed source");
    }
    crate::workspace::scan_start(&workspace, &source_id)?;
    let prepared = scan_and_stage(
        &workspace,
        &root,
        &source_id,
        options,
        selected_model,
        verified,
    );
    if let Err(error) = &prepared {
        crate::workspace::scan_failed(&workspace, &source_id, error)?;
    }
    let (snapshot, generation, report) = prepared?;
    Ok((workspace, guard, snapshot, generation, report))
}

fn scan_and_stage(
    workspace: &Workspace,
    root: &Path,
    source_id: &str,
    mut options: ScanOptions,
    selected_model: Option<Option<embedding::LocalModel>>,
    verified: bool,
) -> Result<(Snapshot, Option<i64>, IngestReport)> {
    let active = workspace.active()?;
    let mut previous = if let Some(generation) = active {
        workspace.snapshot(generation)?
    } else {
        Snapshot::empty()
    };
    let model_changed = if let Some(selected) = selected_model {
        if let Some(model) = &selected
            && !verified
        {
            model.verify()?;
        }
        let changed = match (&previous.local_model, &selected) {
            (Some(old), Some(new)) => !old.same_identity(new),
            (None, None) => false,
            _ => true,
        };
        previous.local_model = selected;
        previous.model = previous
            .local_model
            .as_ref()
            .map(|m| m.id.as_str())
            .unwrap_or(MODEL)
            .into();
        changed
    } else {
        false
    };
    let old_scope = previous.im_scopes.get(source_id).cloned();
    if options.im_conversations.is_none() {
        options.im_conversations.clone_from(&old_scope);
    }
    let changed_scope = old_scope != options.im_conversations;
    if let Some(scope) = &options.im_conversations {
        ensure!(!scope.is_empty(), "select at least one IM conversation");
        previous
            .im_scopes
            .insert(source_id.to_owned(), scope.clone());
    }
    options.reparse_im = changed_scope;
    options.speech_checkpoint_root = Some(workspace.root.clone());
    let (other_objects, other_bytes) = previous
        .files
        .iter()
        .filter(|file| file.source_id != source_id)
        .flat_map(|file| &file.objects)
        .fold((0, 0), |(count, bytes), object| {
            (count + 1, bytes + object.text.len())
        });
    options.workspace_remaining = Some((
        MAX_WORKSPACE_OBJECTS.saturating_sub(other_objects),
        MAX_WORKSPACE_TEXT_BYTES.saturating_sub(other_bytes),
    ));
    let old_files = previous
        .files
        .iter()
        .filter(|f| f.source_id == source_id)
        .cloned()
        .collect::<Vec<_>>();
    let (new_files, mut scan) = ingestion::scan(root, source_id, &old_files, &options)?;
    if options.connector_commit.is_some() {
        ensure!(scan.failed_paths + scan.invalid_text + scan.oversized + scan.unsupported
            + scan.excluded + scan.filtered == 0, "incomplete connector scan");
    }
    use crate::model::VisualLocation::{Image, VideoFrame};
    scan.visual_files = new_files.iter().filter(|file| {
        file.objects.iter().any(|object| {
            matches!(object.source.visual, Some(Image { .. } | VideoFrame { .. }))
        })
    }).count();
    drop(old_files);
    im::reconcile(&mut previous, source_id, &new_files)?;
    let changed = scan.added + scan.updated + scan.moved + scan.deleted + scan.metadata_updated > 0
        || active.is_none()
        || model_changed
        || changed_scope;
    if changed {
        previous.files.retain(|f| f.source_id != source_id);
        previous.files.extend(new_files);
        previous.files.sort_by(|a, b| a.id.cmp(&b.id));
        ensure!(
            previous.objects().count() <= MAX_WORKSPACE_OBJECTS,
            "workspace object budget exceeded ({}); split the material across workspaces",
            MAX_WORKSPACE_OBJECTS
        );
        ensure!(
            previous.objects().map(|o| o.text.len()).sum::<usize>() <= MAX_WORKSPACE_TEXT_BYTES,
            "workspace text budget exceeded (128 MiB)"
        );
        previous.edges = ingestion::relations(&previous.files);
    }
    let generation = if changed {
        ingestion::Progress::new(options.progress).update("publish", root, 0, None);
        Some(workspace.stage_for(&previous, None, Some(source_id), options.connector_commit.as_deref())?)
    } else {
        active
    };
    if !changed {
        let mut db = workspace.catalog()?;
        let tx = db.transaction()?;
        if let Some(receipt) = &options.connector_commit {
            crate::workspace::commit_connector(&tx, source_id, receipt)?;
        }
        crate::workspace::scan_succeeded(
            &tx,
            source_id,
            generation.context("active generation is missing")?,
        )?;
        tx.commit()?;
    }
    let report = IngestReport {
        source_id: source_id.to_owned(),
        generation,
        scan,
        objects: previous.objects().count(),
        model: previous.model.clone(),
        reused_generation: !changed,
        warnings: vec![],
    };
    Ok((previous, generation, report))
}

pub fn active_local_model(data: &Path) -> Result<Option<Option<embedding::LocalModel>>> {
    if !data.join(".knowledge-workspace").is_file() {
        return Ok(None);
    }
    let workspace = Workspace::open(data, None, false)?;
    workspace
        .active()?
        .map(|id| Ok(workspace.search_header(id)?.1))
        .transpose()
}

pub(crate) async fn build_generation(
    workspace: &Workspace,
    generation: i64,
    snapshot: Snapshot,
    repair_facts: bool,
) -> Result<()> {
    build_generation_using(workspace, generation, snapshot, repair_facts, None, None).await
}

async fn build_generation_using(
    workspace: &Workspace,
    generation: i64,
    snapshot: Snapshot,
    repair_facts: bool,
    provider: Option<engines::ProviderCache>,
    send: Option<fn(ingestion::ScanProgress<'_>)>,
) -> Result<()> {
    let root = workspace.root.clone();
    tokio::task::spawn_blocking(move || -> Result<()> {
        let workspace = Workspace::open(&root, None, false)?;
        workspace.reset_unpublished(generation)?;
        workspace.job(generation, "lance", "running", None)?;
        Ok(())
    })
    .await??;
    let outcome = async {
        let path = workspace.generation_dir(generation);
        let snapshot = std::sync::Arc::new(snapshot);
        let visible = crate::workspace::visible_snapshot(workspace, generation, &snapshot)?;
        let last = workspace.active()?.filter(|_| !repair_facts);
        let previous = if let Some(last) = last {
            let (model, local, _) = workspace.search_header(last)?;
            let dimensions = local.map_or(DIMENSIONS, |m| m.dimensions);
            (model == snapshot.model && dimensions == snapshot.dimensions())
                .then(|| workspace.generation_dir(last).join("vectors"))
        } else {
            None
        };
        let metrics = engines::write_vectors_using(
            &path.join("vectors"),
            &visible,
            previous.as_deref(),
            provider,
            send,
        )
        .await?;
        std::fs::write(
            path.join("vector-build.json"),
            serde_json::to_vec(&metrics)?,
        )?;
        let root = workspace.root.clone();
        tokio::task::spawn_blocking(move || -> Result<()> {
            let workspace = Workspace::open(&root, None, false)?;
            workspace.job(generation, "lance", "succeeded", None)?;
            workspace.job(generation, "ladybug", "running", None)?;
            let mut progress = ingestion::Progress::new(send);
            progress.update("graph", Path::new(""), 0, None);
            engines::write_graph(
                &workspace.generation_dir(generation).join("graph.lbdb"),
                &visible,
            )?;
            workspace.job(generation, "ladybug", "succeeded", None)?;
            progress.update("lexical", Path::new(""), 0, None);
            lexical::build(&workspace.generation_dir(generation), &visible)?;
            facts::carry_forward(&workspace, generation, &snapshot, repair_facts)?;
            workspace.publish(generation, &snapshot)?;
            Ok(())
        })
        .await??;
        Ok::<_, anyhow::Error>(())
    }
    .await;
    if let Err(error) = &outcome {
        let root = workspace.root.clone();
        let message = format!("{error:#}");
        tokio::task::spawn_blocking(move || {
            Workspace::open(&root, None, false)?.failed(generation, &message)
        })
        .await??;
    }
    outcome
}

pub async fn repair(data: &Path) -> Result<i64> {
    rebuild(data, None).await
}

pub async fn reembed(data: &Path, model: embedding::LocalModel) -> Result<i64> {
    rebuild(data, Some(model)).await
}

async fn rebuild(data: &Path, model: Option<embedding::LocalModel>) -> Result<i64> {
    let data = data.to_owned();
    let repair_facts = model.is_none();
    let (workspace, _guard, generation, snapshot) =
        tokio::task::spawn_blocking(move || -> Result<_> {
            let workspace = Workspace::open(&data, None, false)?;
            let guard = workspace.lock()?;
            let pending = if model.is_some() {
                None
            } else {
                workspace.pending()?.first().copied()
            };
            let mut snapshot = workspace.snapshot(
                pending
                    .or(workspace.active()?)
                    .context("no index generation to repair")?,
            )?;
            if let Some(model) = model {
                model.verify()?;
                snapshot.model = model.id.clone();
                snapshot.local_model = Some(model);
            }
            let enabled = crate::workspace::visible_sources(&workspace, pending.unwrap_or(0))?;
            let sources = crate::workspace::source_list(&workspace)?;
            for file in snapshot
                .files
                .iter()
                .filter(|f| enabled.contains(&f.source_id))
            {
                let source = sources
                    .iter()
                    .find(|s| s.source_id == file.source_id)
                    .context("source is missing")?;
                ingestion::verify_file(file, &source.root).with_context(|| {
                    format!("source changed; ingest its root again: {}", file.path)
                })?;
            }
            let generation = if let Some(generation) = pending {
                generation
            } else {
                snapshot.edges = ingestion::relations(&snapshot.files);
                workspace.stage(&snapshot)?
            };
            Ok((workspace, guard, generation, snapshot))
        })
        .await??;
    build_generation(&workspace, generation, snapshot, repair_facts).await?;
    let root = workspace.root.clone();
    tokio::task::spawn_blocking(move || Workspace::open(&root, None, false)?.purge_inactive())
        .await??;
    Ok(generation)
}

pub async fn status(data: &Path) -> Result<WorkspaceStatus> {
    let data = data.to_owned();
    tokio::task::spawn_blocking(move || Workspace::open(&data, None, false)?.status()).await?
}
