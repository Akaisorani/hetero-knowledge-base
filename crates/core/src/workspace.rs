//! Operations on registered sources and versioned references.
use anyhow::{Context, Result, ensure};
use rusqlite::{OptionalExtension, Transaction, params};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
};

use crate::{
    ingestion,
    model::{Message, Snapshot, SourceRef},
    store::Workspace,
};

/// Open an existing workspace or initialize an empty destination before it is selected.
pub fn initialize(path: &Path) -> Result<()> {
    ensure!(path.is_absolute(), "workspace path must be absolute");
    let root = crate::store::destination(path)?;
    let create = !root.join(".knowledge-workspace").try_exists()?;
    if create {
        ensure!(
            !root.ancestors().skip(1).any(|dir| dir.join(".knowledge-workspace").exists()),
            "cannot create a workspace inside another workspace"
        );
        ensure!(!root.exists() || root.is_dir(), "workspace path is not a directory");
    }
    Workspace::open(&root, None, create)?;
    Ok(())
}

#[test]
fn initialize_only_empty_or_valid_workspace() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let root = tmp.path().join("new");
    initialize(&root)?;
    assert!(root.join("catalog.db").is_file());
    initialize(&root)?;
    assert!(initialize(&root.join("nested")).is_err());
    let other = tmp.path().join("documents");
    std::fs::create_dir(&other)?;
    std::fs::write(other.join("notes.txt"), "sample")?;
    assert!(initialize(&other).unwrap_err().to_string().contains("nonempty"));
    assert!(!other.join(".knowledge-workspace").exists());
    assert!(!other.join("catalog.db").exists());
    Ok(())
}

#[derive(Serialize)]
pub struct Source {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub connector_commit: Option<String>,
    pub source_id: String,
    pub root: PathBuf,
    pub file: bool,
    pub sharded: bool,
    pub enabled: bool,
    pub scan_state: String,
    pub last_attempt_utc: Option<String>,
    pub last_success_utc: Option<String>,
    pub last_success_generation: Option<i64>,
    pub last_error: Option<String>,
    pub retryable_failures: i64,
    pub pending_jobs: i64,
}

pub(crate) fn source_list(ws: &Workspace) -> Result<Vec<Source>> {
    let db = ws.catalog()?;
    let writer = match std::fs::File::open(ws.root.join("writer.lock")) {
        Ok(file) => match file.try_lock_shared() {
            Ok(()) => false,
            Err(std::fs::TryLockError::WouldBlock) => true,
            Err(std::fs::TryLockError::Error(e)) => return Err(e.into()),
        },
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
        Err(e) => return Err(e.into()),
    };
    let mut stmt = db.prepare("SELECT s.source_id,s.root_uri,s.enabled,coalesce(a.phase,'idle'),a.last_attempt_utc,a.last_success_utc,a.last_success_generation,a.last_error,
      (SELECT count(*) FROM index_jobs j WHERE j.object_id=('generation:' || a.pending_generation) AND j.state='failed'),
      (SELECT count(*) FROM index_jobs j WHERE j.object_id=('generation:' || a.pending_generation) AND j.state IN ('pending','running')),s.kind='filesystem_file',s.kind='sharded',
      (SELECT value FROM knowledge_state WHERE key=('connector:' || s.source_id))
      FROM sources s LEFT JOIN source_activity a USING(source_id) WHERE s.kind IN ('filesystem','filesystem_file','sharded') ORDER BY s.root_uri")?;
    Ok(stmt
        .query_map([], |r| {
            let phase: String = r.get(3)?;
            let interrupted = !writer && matches!(phase.as_str(), "scanning" | "building");
            let failures: i64 = r.get(8)?;
            Ok(Source {
                connector_commit: r.get(12)?,
                source_id: r.get(0)?,
                root: PathBuf::from(r.get::<_, String>(1)?),
                file: r.get(10)?,
                sharded: r.get(11)?,
                enabled: r.get(2)?,
                scan_state: if interrupted {
                    "interrupted".into()
                } else {
                    phase.clone()
                },
                last_attempt_utc: r.get(4)?,
                last_success_utc: r.get(5)?,
                last_success_generation: r.get(6)?,
                last_error: r.get(7)?,
                retryable_failures: failures.max(i64::from(phase == "failed" || interrupted)),
                pending_jobs: r.get(9)?,
            })
        })?
        .collect::<rusqlite::Result<_>>()?)
}

pub(crate) fn scan_start(ws: &Workspace, id: &str) -> Result<()> {
    ws.catalog()?.execute("INSERT INTO source_activity(source_id,phase,last_attempt_utc) VALUES (?1,'scanning',strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        ON CONFLICT(source_id) DO UPDATE SET phase='scanning',last_attempt_utc=excluded.last_attempt_utc,last_error=NULL,pending_generation=NULL",[id])?;
    Ok(())
}

pub(crate) fn scan_failed(ws: &Workspace, id: &str, error: &anyhow::Error) -> Result<()> {
    ws.catalog()?.execute(
        "UPDATE source_activity SET phase='failed',last_error=?2 WHERE source_id=?1",
        params![
            id,
            format!("{error:#}").chars().take(1000).collect::<String>()
        ],
    )?;
    Ok(())
}

pub(crate) fn scan_succeeded(db: &rusqlite::Connection, id: &str, generation: i64) -> Result<()> {
    db.execute("UPDATE source_activity SET phase='succeeded',last_success_utc=strftime('%Y-%m-%dT%H:%M:%fZ','now'),last_success_generation=?2,last_error=NULL,pending_generation=NULL WHERE source_id=?1",params![id,generation])?;
    Ok(())
}

pub fn sources(data: &Path) -> Result<Vec<Source>> {
    source_list(&Workspace::open(data, None, false)?)
}

#[derive(Serialize)]
pub struct Citation {
    pub object_id: String,
    pub generation: i64,
    pub status: &'static str,
    pub file_version: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verified_at_utc: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source: Option<SourceRef>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub excerpt: Option<String>,
    pub message: Option<Message>,
    pub kind: Option<String>,
}

/// Apply the remote presentation boundary before SQL expressions inspect paths.
pub(crate) fn logical_path(source: &SourceRef, root: &Path) -> Result<String> {
    let relative = Path::new(&source.path)
        .strip_prefix(root)
        .context("file is outside its registered source")?;
    Ok(format!(
        "kb://{}/{}",
        source.source_id,
        relative.to_string_lossy().replace('\\', "/")
    ))
}

pub fn evidence(data: &Path, id: &str, version: Option<i64>) -> Result<Citation> {
    let ws = Workspace::open(data, None, false)?;
    let _lease = ws.reader()?;
    if let Some(generation) = ws.active()? {
        let result = evidence_at(&ws, generation, id, version)?;
        if result.status != "missing" {
            return Ok(result);
        }
        if let Some((leaf, source)) = crate::large_source::evidence_origin(&ws, id)? {
            return partition_evidence(&leaf, source, id, version);
        }
        return Ok(result);
    }
    let (leaf, source) = crate::large_source::evidence_origin(&ws, id)?
        .context("no published generation for this citation")?;
    partition_evidence(&leaf, source, id, version)
}

fn partition_evidence(path: &Path, source: String, id: &str, version: Option<i64>) -> Result<Citation> {
    let leaf = Workspace::open(path, None, false)?;
    let _leaf_reader = leaf.reader()?;
    let mut result = evidence_at(
        &leaf,
        leaf.active()?.context("no published partition")?,
        id,
        version,
    )?;
    if let Some(location) = &mut result.source {
        location.source_id = source;
    }
    Ok(result)
}

fn evidence_at(
    ws: &Workspace,
    generation: i64,
    id: &str,
    version: Option<i64>,
) -> Result<Citation> {
    let mut result = Citation {
        object_id: id.into(),
        generation,
        status: "missing",
        file_version: None,
        verified_at_utc: None,
        source: None,
        text: None,
        excerpt: None,
        kind: None,
        message: None,
    };
    let Some(object) = ws
        .lookup(generation, &BTreeSet::from([id.to_owned()]))?
        .pop()
    else {
        return Ok(result);
    };
    let roots = ws.roots()?;
    let Some(root) = roots.get(&object.source.source_id) else {
        return Ok(result);
    };
    result.file_version = Some(object.source.version);
    if version.is_some_and(|v| v != object.source.version) {
        result.status = "version_mismatch";
    } else if ws.verify_source(&object.source, root).is_err() {
        result.status = "stale";
    } else {
        result.status = "current";
        result.verified_at_utc = Some(
            chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now())
                .to_rfc3339_opts(chrono::SecondsFormat::Millis, true),
        );
        result.source = Some(object.source);
        result.excerpt = Some(object.text.chars().take(600).collect());
        result.text = Some(object.text);
        result.message = object.message;
        result.kind = Some(object.kind);
    }
    Ok(result)
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Change {
    id: String,
    enabled: Option<bool>,
}

fn staged_change(db: &rusqlite::Connection, generation: i64) -> Result<Option<Change>> {
    let json: Option<String> = db
        .query_row(
            "SELECT value FROM knowledge_state WHERE key=?1",
            [format!("source_change:{generation}")],
            |r| r.get(0),
        )
        .optional()?;
    json.map(|s| Ok(serde_json::from_str(&s)?)).transpose()
}

pub(crate) fn publish_change(tx: &Transaction<'_>, generation: i64) -> Result<()> {
    let pending = format!("connector-pending:{generation}");
    let batch: Option<String> = tx.query_row(
        "SELECT value FROM knowledge_state WHERE key=?1", [&pending], |r| r.get(0)
    ).optional()?;
    if let Some(batch) = batch {
        let (id, receipt): (String, String) = serde_json::from_str(&batch)?;
        commit_connector(tx, &id, &receipt)?;
    }
    tx.execute("DELETE FROM knowledge_state WHERE key GLOB 'connector-pending:*' AND CAST(substr(key,19) AS INTEGER)<=?1", [generation])?;
    if let Some(change) = staged_change(tx, generation)? {
        if let Some(enabled) = change.enabled {
            tx.execute(
                "UPDATE sources SET enabled=?1 WHERE source_id=?2",
                params![enabled, change.id],
            )?;
        } else {
            // Old generations may still hold a foreign key until their readers finish.
            tx.execute("DELETE FROM knowledge_state WHERE key=?1", [format!("connector:{}", change.id)])?;
            tx.execute(
                "UPDATE sources SET kind='removed',root_uri=source_id,enabled=0 WHERE source_id=?1",
                [change.id],
            )?;
        }
        tx.execute(
            "DELETE FROM knowledge_state WHERE key=?1",
            [format!("source_change:{generation}")],
        )?;
    }
    Ok(())
}

pub(crate) fn commit_connector(tx: &Transaction<'_>, source: &str, receipt: &str) -> Result<()> {
    tx.execute(
        "INSERT INTO knowledge_state VALUES (?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        params![format!("connector:{source}"), receipt],
    )?;
    Ok(())
}

pub(crate) fn visible_sources(ws: &Workspace, generation: i64) -> Result<BTreeSet<String>> {
    let mut enabled = ws.roots()?.into_keys().collect::<BTreeSet<_>>();
    if let Some(change) = staged_change(&ws.catalog()?, generation)? {
        if change.enabled == Some(true) {
            enabled.insert(change.id);
        } else {
            enabled.remove(&change.id);
        }
    }
    Ok(enabled)
}

pub(crate) fn visible_snapshot(
    ws: &Workspace,
    generation: i64,
    snapshot: &std::sync::Arc<Snapshot>,
) -> Result<std::sync::Arc<Snapshot>> {
    let enabled = visible_sources(ws, generation)?;
    if snapshot.files.iter().all(|f|enabled.contains(&f.source_id)){
        return Ok(std::sync::Arc::clone(snapshot));
    }
    let files: Vec<_>=snapshot.files.iter().filter(|f|enabled.contains(&f.source_id)).cloned().collect();
    Ok(std::sync::Arc::new(Snapshot{
        edges:ingestion::relations(&files),
        files,
        model:snapshot.model.clone(),
        local_model:snapshot.local_model.clone(),
        im_history:snapshot.im_history.clone(),
        im_scopes:snapshot.im_scopes.clone(),
    }))
}

pub async fn change_source(data: &Path, id: &str, enabled: Option<bool>) -> Result<i64> {
    let ws = Workspace::open(data, None, false)?;
    let _writer = ws.lock()?;
    let source = source_list(&ws)?
        .into_iter()
        .find(|s| s.source_id == id)
        .context("unknown source")?;
    if source.sharded {
        crate::large_source::change(&ws, id, enabled)?;
        return Ok(ws.active()?.unwrap_or(0));
    }
    let active = ws.active()?.context("no published generation")?;
    ensure!(
        ws.pending()?.is_empty(),
        "finish pending index repair before changing sources"
    );
    if enabled == Some(source.enabled) {
        return Ok(active);
    }
    let mut snapshot = ws.snapshot(active)?;
    if enabled == Some(true) {
        for file in snapshot.files.iter().filter(|f| f.source_id == id) {
            ingestion::verify_file(file, &source.root)
                .context("source has changed; rescan this directory before enabling")?;
        }
    }
    if enabled.is_none() {
        snapshot.files.retain(|f| f.source_id != id);
        snapshot.im_scopes.remove(id);
        snapshot.im_history.remove(id);
        snapshot.edges = ingestion::relations(&snapshot.files);
    }
    let generation = ws.stage_change(
        &snapshot,
        Some(&Change {
            id: id.into(),
            enabled,
        }),
    )?;
    crate::build_generation(&ws, generation, snapshot, false).await?;
    if enabled.is_none() && let Err(error) = crate::speech_cache::forget(&ws.root, id) {
        eprintln!("Speech checkpoint cleanup pending: {error:#}");
    }
    if let Err(error) = crate::cross_graph::refresh_base(&ws) {
        eprintln!("Cross-partition graph refresh pending: {error:#}");
    }
    ws.purge_inactive()?;
    Ok(generation)
}
