//! Resumable directory collections. A manifest is small SQLite rows, while each
//! partition publishes through the same generation builder as an ordinary source.
use std::{
    collections::BTreeSet,
    fs::{self, File, Metadata, OpenOptions},
    path::{Path, PathBuf},
    time::{Duration, UNIX_EPOCH},
};

use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::{Deserialize, Serialize};

use crate::{
    embedding::LocalModel,
    ingestion::{self, ScanOptions, ScanProgress, canonical, is_link},
    model::{ScanFailure, ScanReport},
    store::Workspace,
};

mod control;
pub use control::{BrowseOptions, browse, control};
const FILES_PER_PART: usize = 512;
const MIB: u64 = 1024 * 1024;
const PLAN_SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS pass(singleton INTEGER PRIMARY KEY, epoch INTEGER NOT NULL, phase TEXT NOT NULL, report TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS partitions(id INTEGER PRIMARY KEY, pending INTEGER NOT NULL, generation INTEGER, files INTEGER NOT NULL DEFAULT 0, objects INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS inventory(path TEXT PRIMARY KEY, part INTEGER NOT NULL, bytes INTEGER NOT NULL, stamp TEXT NOT NULL, epoch INTEGER NOT NULL, dirty INTEGER NOT NULL, removed INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS inventory_part ON inventory(part,removed);
CREATE TABLE IF NOT EXISTS keyword_filters(part INTEGER PRIMARY KEY, generation INTEGER NOT NULL, bits BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS scheduler(singleton INTEGER PRIMARY KEY,paused INTEGER NOT NULL,priority TEXT);
INSERT OR IGNORE INTO scheduler VALUES (1,0,NULL);
CREATE TABLE IF NOT EXISTS routes(object_id TEXT PRIMARY KEY, part INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS routes_part ON routes(part);";

#[derive(Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct Configuration {
    #[serde(default)]
    pub exclude:String,
    pub extensions: Option<BTreeSet<String>>,
    pub model_dir: Option<PathBuf>,
    pub test_model: bool,
    pub files_per_part: usize,
}

impl Default for Configuration {
    fn default() -> Self {
        Self {
            exclude:String::new(),
            extensions: None,
            model_dir: None,
            test_model: false,
            files_per_part: FILES_PER_PART,
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Status {
    pub id: String,
    pub root: PathBuf,
    pub enabled: bool,
    pub phase: String,
    pub published: i64,
    pub remaining: i64,
    pub total_parts: i64,
    pub paused: bool,
    pub files: i64,
    pub objects: i64,
    pub report: ScanReport,
    pub free_bytes: Option<u64>,
}

struct Registration {
    id: String,
    root: PathBuf,
    directory: PathBuf,
    enabled: bool,
    config: Configuration,
}

pub fn register(data: &Path, root: &Path, config: Configuration) -> Result<String> {
    let root = canonical(root)?;
    ingestion::check_source_root(&root)?;
    ensure!(root.is_dir(), "large source must be a directory");
    ensure!(
        (1..=FILES_PER_PART).contains(&config.files_per_part),
        "partition file count must be 1..{FILES_PER_PART}"
    );
    ensure!(
        !config.test_model || config.model_dir.is_none(),
        "select a local model or test vectors"
    );
    crate::scan_policy::Rules::parse(&config.exclude)?;
    ingestion::validate_extensions(&ScanOptions {
        extensions: config.extensions.clone(),
        ..Default::default()
    })?;
    let ws = Workspace::open(data, Some(&root), true)?;
    let _lock = ws.lock()?;
    let id = ws.source_kind(&root, "sharded", Some(&serde_json::to_string(&config)?))?;
    let previous = registration(&ws,&id)?;
    if previous.config.exclude != config.exclude || previous.config.extensions != config.extensions {
        let db = plan_db(&previous.directory, true)?.context("missing inventory")?;
        let _guard = scan_lock(&previous.directory)?;
        // Mark the inventory stale before updating the separate catalog. A crash
        // between the writes only causes another reconciliation with the old rules.
        // Published partitions stay readable and dirty rows remain pending.
        db.execute("UPDATE pass SET phase='queued',report='' WHERE singleton=1", [])?;
        let mut next = previous.config;
        next.exclude = config.exclude;
        next.extensions = config.extensions;
        ws.catalog()?.execute("UPDATE knowledge_state SET value=?1 WHERE key=?2",params![serde_json::to_string(&next)?,format!("large-source:{id}")])?;
    }
    Ok(id)
}

fn registrations(ws: &Workspace, id: Option<&str>) -> Result<Vec<Registration>> {
    let db = ws.catalog()?;
    let mut query = db.prepare(
        "SELECT s.source_id,s.root_uri,s.enabled,t.value FROM sources s
        JOIN knowledge_state t ON t.key='large-source:'||s.source_id
        WHERE s.kind='sharded' AND (?1 IS NULL OR s.source_id=?1) ORDER BY s.source_id",
    )?;
    let rows = query.query_map([id], |r| {
        Ok((
            r.get::<_, String>(0)?,
            PathBuf::from(r.get::<_, String>(1)?),
            r.get::<_, bool>(2)?,
            r.get::<_, String>(3)?,
        ))
    })?;
    rows.map(|row| {
        let (id, root, enabled, raw) = row?;
        ensure!(
            id.strip_prefix("source-")
                .is_some_and(|s| uuid::Uuid::parse_str(s).is_ok()),
            "invalid large source ID"
        );
        Ok(Registration {
            directory: ws.root.join("partitioned-sources").join(&id),
            id,
            root,
            enabled,
            config: serde_json::from_str(&raw)?,
        })
    })
    .collect()
}

fn registration(ws: &Workspace, id: &str) -> Result<Registration> {
    registrations(ws, Some(id))?
        .pop()
        .context("unknown large source")
}

fn plan_db(dir: &Path, write: bool) -> Result<Option<Connection>> {
    let path = dir.join("inventory.db");
    if !write && !path.try_exists()? {
        return Ok(None);
    }
    if write {
        fs::create_dir_all(dir)?;
    }
    ensure!(
        canonical(dir)? == dir,
        "partition storage must not be redirected"
    );
    if path.try_exists()? {
        ensure!(
            !is_link(&fs::symlink_metadata(&path)?),
            "inventory must be an ordinary file"
        );
    }
    let db = if write {
        Connection::open(path)?
    } else {
        Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?
    };
    db.busy_timeout(Duration::from_secs(5))?;
    if write {
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.execute_batch(PLAN_SCHEMA)?;
        db.execute("INSERT OR IGNORE INTO pass VALUES (1,0,'queued','')", [])?;
    }
    Ok(Some(db))
}

fn status(entry: &Registration, db: Option<&Connection>) -> Result<Status> {
    let mut result = Status {
        id: entry.id.clone(),
        root: entry.root.clone(),
        enabled: entry.enabled,
        phase: "queued".into(),
        published: 0,
        remaining: 0,
        total_parts: 0,
        paused: false,
        files: 0,
        objects: 0,
        report: ScanReport::default(),
        free_bytes: fs4::available_space(&entry.directory).ok(),
    };
    if let Some(db) = db {
        let (phase, report): (String, String) =
            db.query_row("SELECT phase,report FROM pass WHERE singleton=1", [], |r| {
                Ok((r.get(0)?, r.get(1)?))
            })?;
        result.phase = phase;
        result.total_parts=db.query_row("SELECT count(*) FROM partitions",[],|r|r.get(0))?;
        if db.table_exists(None,"scheduler")? {
            result.paused=db.query_row("SELECT paused FROM scheduler WHERE singleton=1",[],|r|r.get(0))?;
        }
        if !report.is_empty() {
            result.report = serde_json::from_str(&report)?;
        }
        (result.published, result.remaining, result.files, result.objects) = db.query_row(
            "SELECT count(generation),coalesce(sum(pending),0),coalesce(sum(files),0),coalesce(sum(objects),0) FROM partitions",
            [], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))?;
    }
    Ok(result)
}

pub fn list(data: &Path) -> Result<Vec<Status>> {
    let ws = Workspace::open(data, None, false)?;
    registrations(&ws, None)?
        .iter()
        .map(|entry| status(entry, plan_db(&entry.directory, false)?.as_ref()))
        .collect()
}

pub fn configuration(data: &Path, id: &str) -> Result<Configuration> {
    Ok(registration(&Workspace::open(data, None, false)?, id)?.config)
}

fn partition(dir: &Path, id: i64) -> PathBuf {
    dir.join(format!("part-{id:06}"))
}

fn stamp(metadata: &Metadata) -> String {
    let time = |time: std::io::Result<std::time::SystemTime>| {
        time.ok()
            .and_then(|value| value.duration_since(UNIX_EPOCH).ok())
            .map_or(0, |value| value.as_nanos())
    };
    #[cfg(unix)]
    let changed = {
        use std::os::unix::fs::MetadataExt;
        format!(
            "{}:{}:{}",
            metadata.ino(),
            metadata.ctime(),
            metadata.ctime_nsec()
        )
    };
    #[cfg(not(unix))]
    let changed = time(metadata.created()).to_string();
    format!("{}:{changed}", time(metadata.modified()))
}

fn estimate(path: &Path, bytes: u64) -> u64 {
    let ext = path
        .extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_ascii_lowercase();
    if matches!(ext.as_str(), "pdf" | "docx" | "pptx" | "xlsx") || crate::media::format(path).is_some() {
        8 * MIB
    } else {
        bytes.max(16 * 1024)
    }
}

fn inventory(
    db: &mut Connection,
    entry: &Registration,
    progress: Option<fn(ScanProgress<'_>)>,
) -> Result<()> {
    let speech = if entry.config.extensions.as_ref().is_none_or(|set|set.iter().any(|ext|
        matches!(crate::media::format(Path::new(&format!("file.{ext}"))),Some(crate::media::Format::Video(_) | crate::media::Format::Audio(_))))) {
        crate::speech::Speech::configured()?
    } else {None};
    db.execute("UPDATE pass SET phase='planning' WHERE singleton=1", [])?;
    let scan = ScanOptions {
        exclude: entry.config.exclude.clone(),
        extensions: entry.config.extensions.clone(),
        progress,
        ..Default::default()
    };
    let tx = db.transaction()?;
    let epoch: i64 = tx.query_row("SELECT epoch+1 FROM pass WHERE singleton=1", [], |row| {
        row.get(0)
    })?;
    let tail: i64 = tx.query_row("SELECT coalesce(max(id),0) FROM partitions", [], |row| {
        row.get(0)
    })?;
    let mut part = tail.max(1);
    let mut allocated = tail > 0;
    let (mut count, mut weighted) = {
        let mut q = tx.prepare("SELECT path,bytes FROM inventory WHERE part=?1")?;
        let mut count = 0;
        let mut weighted = 0;
        for row in q.query_map([tail], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
        })? {
            let (path, bytes) = row?;
            count += 1;
            weighted += estimate(Path::new(&path), bytes as u64);
        }
        (count, weighted)
    };
    let mut oversized = ScanReport::default();
    let (mut report, unread) = {
        let mut previous = tx.prepare("SELECT bytes,stamp FROM inventory WHERE path=?1")?;
        let mut seen = tx.prepare("UPDATE inventory SET epoch=?2,dirty=(dirty OR removed OR bytes<>?3 OR stamp<>?4),removed=0,bytes=?3,stamp=?4 WHERE path=?1")?;
        let mut insert = tx.prepare("INSERT INTO inventory VALUES (?1,?2,?3,?4,?5,1,0)")?;
        let mut create = tx.prepare("INSERT INTO partitions(id,pending) VALUES (?1,1)")?;
        ingestion::plan_inventory(&entry.root, &scan, &mut |path, metadata| {
            let path_text = path
                .strip_prefix(&entry.root)?
                .to_str()
                .context("non-Unicode source path")?;
            let bytes = metadata.len();
            let limit = ingestion::file_limit(path, &scan);
            if bytes > limit {
                oversized.oversized += 1;
                oversized.failed_paths += 1;
                if oversized.failures.len() < 1000 {
                    oversized.failures.push(ScanFailure {
                        path: path.into(),
                        reason: format!("超过单文件大小限制（{} MiB）", limit / MIB),
                    });
                }
                return Ok(());
            }
            let mut stamp = stamp(metadata);
            if path.extension().and_then(|s| s.to_str())
                .is_some_and(|ext| crate::chunking::native_source(&ext.to_ascii_lowercase()))
            {
                stamp.push(':');
                stamp.push_str(crate::chunking::NATIVE_PROFILE);
            }
            if path.extension().is_some_and(|x|x.eq_ignore_ascii_case("pptx")) { stamp.push_str(":pptx-v3"); }
            if path.extension().is_some_and(|x|x.eq_ignore_ascii_case("pdf")) { stamp.push_str(":pdf-v2"); }
            if matches!(crate::media::format(path), Some(crate::media::Format::Video(_) | crate::media::Format::Audio(_))) {
                stamp.push(':');
                stamp.push_str(crate::media::VIDEO_INDEX_REVISION);
                if let Some(speech)=&speech {stamp.push_str(speech.identity());}
                match crate::media::sidecars(path,&entry.root) {
                    Ok(tracks)=>stamp.push_str(&crate::media::sidecar_tag(&tracks)),
                    Err(_)=>stamp.push_str(":unreadable-subtitles"),
                }
            }
            if previous.exists([path_text])? {
                seen.execute(params![path_text, epoch, bytes as i64, stamp])?;
            } else {
                let weight = estimate(path, bytes);
                // Publish an initial searchable sample sooner. Keep explicit
                // partition sizes and the steady-state fan-out unchanged.
                let first = part == 1 && entry.config.files_per_part == FILES_PER_PART;
                if count >= entry.config.files_per_part || weighted + weight > 64 * MIB
                    || first && count > 0 && (count >= 32 || weighted + weight > 16 * MIB)
                {
                    part += 1;
                    count = 0;
                    weighted = 0;
                    allocated = false;
                }
                if !allocated {
                    create.execute([part])?;
                    allocated = true;
                }
                insert.execute(params![path_text, part, bytes as i64, stamp, epoch])?;
                count += 1;
                weighted += weight;
            }
            Ok(())
        })?
    };
    report.oversized += oversized.oversized;
    merge_failures(&mut report, oversized);
    // A directory that could not be listed has unknown membership. Keep its
    // old inventory and citations until the next successful enumeration.
    for directory in unread {
        let relative = directory.strip_prefix(&entry.root)?.to_string_lossy();
        let prefix = format!("{relative}{}", std::path::MAIN_SEPARATOR);
        tx.execute("UPDATE inventory SET epoch=?1 WHERE epoch<>?1 AND (path=?2 OR substr(path,1,length(?3))=?3)", params![epoch,relative,prefix])?;
    }
    tx.execute(
        "UPDATE inventory SET removed=1,dirty=1 WHERE epoch<>?1",
        [epoch],
    )?;
    tx.execute(
        "UPDATE partitions SET pending=1 WHERE id IN (SELECT part FROM inventory WHERE dirty=1)",
        [],
    )?;
    tx.execute(
        "UPDATE pass SET epoch=?1,phase='building',report=?2 WHERE singleton=1",
        params![epoch, serde_json::to_string(&report)?],
    )?;
    tx.commit()?;
    Ok(())
}

fn merge_failures(report: &mut ScanReport, next: ScanReport) {
    report.failed_paths += next.failed_paths;
    let remaining = 1000_usize.saturating_sub(report.failures.len());
    report
        .failures
        .extend(next.failures.into_iter().take(remaining));
}

fn commit_partition(
    db: &mut Connection,
    id: i64,
    leaf: &Path,
    update: crate::IngestReport,
) -> Result<()> {
    let active = update
        .generation
        .context("partition has no published generation")?;
    let ws = Workspace::open(leaf, None, false)?;
    let catalog = ws.catalog()?;
    let bits = filter::build(&ws.generation_dir(active))?;
    let tx = db.transaction()?;
    tx.execute("INSERT OR REPLACE INTO keyword_filters VALUES (?1,?2,?3)",params![id,active,bits])?;
    tx.execute("DELETE FROM routes WHERE part=?1", [id])?;
    {
        let mut rows =
            catalog.prepare("SELECT object_id FROM knowledge_objects WHERE generation=?1")?;
        let mut insert = tx.prepare("INSERT INTO routes VALUES (?1,?2)")?;
        for row in rows.query_map([active], |r| r.get::<_, String>(0))? {
            insert.execute(params![row?, id])?;
        }
    }
    tx.execute("UPDATE scheduler SET priority=NULL WHERE priority IN (SELECT path FROM inventory WHERE part=?1)",[id])?;
    tx.execute("DELETE FROM inventory WHERE part=?1 AND removed=1", [id])?;
    if update.scan.failed_paths == 0 {
        tx.execute("UPDATE inventory SET dirty=0 WHERE part=?1", [id])?;
    } else {
        tx.execute("UPDATE inventory SET dirty=1 WHERE part=?1", [id])?;
    }
    tx.execute(
        "UPDATE partitions SET pending=0,generation=?2,files=?3,objects=?4 WHERE id=?1",
        params![
            id,
            active,
            update.scan.indexed as i64,
            update.objects as i64
        ],
    )?;
    let raw: String = tx.query_row("SELECT report FROM pass WHERE singleton=1", [], |r| {
        r.get(0)
    })?;
    let mut report: ScanReport = serde_json::from_str(&raw)?;
    report.read_files += update.scan.read_files;
    report.visual_files += update.scan.visual_files;
    report.speech_windows_inferred += update.scan.speech_windows_inferred;
    report.speech_windows_reused += update.scan.speech_windows_reused;
    report.speech_windows_silent += update.scan.speech_windows_silent;
    report.read_bytes += update.scan.read_bytes;
    report.added += update.scan.added;
    report.updated += update.scan.updated;
    report.moved += update.scan.moved;
    report.deleted += update.scan.deleted;
    merge_failures(&mut report, update.scan);
    tx.execute(
        "UPDATE pass SET report=?1 WHERE singleton=1",
        [serde_json::to_string(&report)?],
    )?;
    tx.commit()?;
    Ok(())
}

fn split_unpublished(db: &mut Connection, part: i64) -> Result<bool> {
    let tx = db.transaction()?;
    let published: bool = tx.query_row(
        "SELECT generation IS NOT NULL FROM partitions WHERE id=?1",
        [part],
        |r| r.get(0),
    )?;
    if published {
        return Ok(false);
    }
    let count: i64 = tx.query_row(
        "SELECT count(*) FROM inventory WHERE part=?1 AND removed=0",
        [part],
        |r| r.get(0),
    )?;
    if count < 2 {
        return Ok(false);
    }
    let sibling: i64 = tx.query_row("SELECT max(id)+1 FROM partitions", [], |r| r.get(0))?;
    tx.execute(
        "INSERT INTO partitions(id,pending) VALUES (?1,1)",
        [sibling],
    )?;
    tx.execute("UPDATE inventory SET part=?2 WHERE path IN (SELECT path FROM inventory WHERE part=?1 AND removed=0 ORDER BY path LIMIT ?3)",
        params![part,sibling,count/2])?;
    tx.commit()?;
    Ok(true)
}

pub async fn run(
    data: &Path,
    id: &str,
    model: Option<LocalModel>,
    refresh: bool,
    steps: usize,
    progress: Option<fn(ScanProgress<'_>)>,
    notify: Option<fn(&Status)>,
) -> Result<Status> {
    let ws = Workspace::open(data, None, false)?;
    let registration_lock = ws.lock()?;
    let entry = registration(&ws, id)?;
    ensure!(entry.enabled, "large source is disabled");
    ensure!(
        canonical(&entry.root)? == entry.root,
        "large source root changed"
    );
    ensure!(
        entry.config.test_model == model.is_none(),
        "large source model configuration differs from its checkpoint"
    );
    let mut db = plan_db(&entry.directory, true)?.context("missing inventory")?;
    let _scan_lock = scan_lock(&entry.directory)?;
    drop(registration_lock);
    if let Some(model) = &model {
        model.verify()?;
    }
    let phase = status(&entry, Some(&db))?.phase;
    if refresh && phase == "idle" || matches!(phase.as_str(), "queued" | "planning") {
        // Every commit below syncs its leaf. Rechecking *all* older leaves
        // on every one-step continuation would make a pass quadratic.
        ingestion::Progress::new(progress).update("reconcile", &entry.root, 0, None);
        crate::cross_graph::refresh(data)?;
        inventory(&mut db, &entry, progress)?;
    }
    let mut finished = 0;
    let provider = crate::engines::ProviderCache::default();
    loop {
        let current = status(&entry, Some(&db))?;
        if let Some(notify) = notify {
            notify(&current);
        }
        if current.remaining == 0 {
            db.execute("UPDATE pass SET phase='idle' WHERE singleton=1", [])?;
            return status(&entry, Some(&db));
        }
        ensure!(current.free_bytes.is_none_or(|available| available >= 512 * MIB),
            "partition paused: workspace disk has less than 512 MiB free");
        if current.paused || finished >= steps {
            return Ok(current);
        }
        let part: i64 = db.query_row(
            "SELECT id FROM partitions WHERE pending=1 ORDER BY CASE WHEN id=(SELECT part FROM inventory WHERE path=(SELECT priority FROM scheduler WHERE singleton=1) AND removed=0) THEN 0 ELSE 1 END,id LIMIT 1",
            [],
            |r| r.get(0),
        )?;
        let (paths, reuse) = {
            let mut query = db.prepare(
                "SELECT path,dirty FROM inventory WHERE part=?1 AND removed=0 ORDER BY path",
            )?;
            let rows = query.query_map([part], |row| {
                Ok((
                    PathBuf::from(row.get::<_, String>(0)?),
                    row.get::<_, bool>(1)?,
                ))
            })?;
            let (mut paths, mut reuse) = (Vec::new(), BTreeSet::new());
            for row in rows {
                let (path, dirty) = row?;
                if !dirty {
                    reuse.insert(path.clone());
                }
                paths.push(path);
            }
            (paths, reuse)
        };
        let leaf = partition(&entry.directory, part);
        let options = ScanOptions {
            managed_shard: Some(part),
            exclude: entry.config.exclude.clone(),
            planned_paths: Some(paths),
            reuse_paths: Some(reuse),
            progress,
            ..Default::default()
        };
        let update = crate::ingest_with_verified_model(
            &leaf,
            &entry.root,
            options,
            Some(model.clone()),
            Some(provider.clone()),
        )
        .await;
        let update = match update {
            Ok(update) => update,
            Err(error) => {
                let message = error.to_string();
                if (message.starts_with("workspace object budget")
                    || message.starts_with("workspace text budget")
                    || message.starts_with("scan byte budget"))
                    && split_unpublished(&mut db, part)?
                {
                    continue;
                }
                return Err(error).with_context(|| format!("partition {part} remains pending"));
            }
        };
        ingestion::Progress::new(progress).update("commit", &entry.root, 0, None);
        crate::cross_graph::sync(&ws,&Workspace::open(&leaf,None,false)?,Some(id))?;
        commit_partition(&mut db, part, &leaf, update)?;
        finished += 1;
    }
}

fn scan_lock(directory: &Path) -> Result<File> {
    let path = directory.join("scan.lock");
    if path.try_exists()? {
        ensure!(!is_link(&fs::symlink_metadata(&path)?), "invalid scan lock");
    }
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)?;
    file.try_lock()
        .context("large source scan is already running")?;
    Ok(file)
}

/// Hold these locks under the parent writer lease until the complete snapshot is staged.
pub(crate) fn snapshot_locks(ws: &Workspace) -> Result<Vec<File>> {
    let mut locks = Vec::new();
    for entry in registrations(ws, None)? {
        if entry.directory.try_exists()? {
            ensure!(canonical(&entry.directory)? == entry.directory, "invalid partition storage");
            locks.push(scan_lock(&entry.directory)?);
        }
    }
    Ok(locks)
}

/// Include disabled sources and unfinished inventories. A worker may have been
/// interrupted between publishing a leaf and committing its routing table.
pub(crate) fn snapshot_files(ws: &Workspace) -> Result<Vec<PathBuf>> {
    let mut files = Vec::new();
    for entry in registrations(ws, None)? {
        let Some(db) = plan_db(&entry.directory, false)? else { continue };
        files.push(entry.directory.join("inventory.db"));
        let mut statement = db.prepare("SELECT id,generation FROM partitions WHERE generation IS NOT NULL")?;
        let rows = statement.query_map([], |row| Ok((row.get::<_, i64>(0)?,row.get::<_, i64>(1)?)))?;
        for row in rows {
            let (id,generation) = row?;
            let path = partition(&entry.directory,id);
            ensure!(canonical(&path)? == path, "invalid partition directory");
            let leaf = Workspace::open(&path,None,false)?;
            ensure!(leaf.active()? == Some(generation) && leaf.pending()?.is_empty(),
                "resume the interrupted partition before copying");
            let directory = leaf.generation_dir(generation);
            ensure!(directory.join("graph.lbdb").is_file() && directory.join("vectors").is_dir(),
                "incomplete partition generation");
            files.extend([path.join(".knowledge-workspace"), path.join("catalog.db"), directory]);
            for name in crate::backup::VISUAL_INDEXES {
                if path.join(name).is_file() {
                    files.push(path.join(name));
                }
            }
        }
    }
    Ok(files)
}

pub(crate) fn change(ws: &Workspace, id: &str, enabled: Option<bool>) -> Result<()> {
    let entry = registration(ws, id)?;
    let _worker = entry
        .directory
        .try_exists()?
        .then(|| scan_lock(&entry.directory))
        .transpose()?;
    let mut db = ws.catalog()?;
    if let Some(enabled) = enabled {
        db.execute(
            "UPDATE sources SET enabled=?2 WHERE source_id=?1",
            params![id, enabled],
        )?;
        return Ok(());
    }
    let lease = ws.reader()?;
    lease.unlock()?;
    lease
        .try_lock()
        .context("finish reading this workspace before removing the partitioned source")?;
    db.execute("UPDATE sources SET enabled=0 WHERE source_id=?1", [id])?;
    crate::cross_graph::forget_partitioned(ws, id, &entry.directory)?;
    drop(_worker);
    if entry.directory.try_exists()? {
        ensure!(
            canonical(&entry.directory)? == entry.directory,
            "partition storage must not be redirected"
        );
        fs::remove_dir_all(&entry.directory)?;
    }
    let tx = db.transaction()?;
    tx.execute("DELETE FROM sources WHERE source_id=?1", [id])?;
    tx.execute(
        "DELETE FROM knowledge_state WHERE key=?1",
        [format!("large-source:{id}")],
    )?;
    tx.commit()?;
    Ok(())
}

pub(crate) fn leaves(ws: &Workspace, id: Option<&str>) -> Result<Vec<PathBuf>> {
    Ok(published_origins(ws,id)?.into_iter().map(|(path,_)|path).collect())
}

pub(crate) fn published_origins(ws: &Workspace, id:Option<&str>) -> Result<Vec<(PathBuf,String)>> {
    let mut paths = Vec::new();
    for entry in registrations(ws, id)?
        .into_iter()
        .filter(|entry| entry.enabled)
    {
        let Some(db) = plan_db(&entry.directory, false)? else {
            continue;
        };
        let mut query = db.prepare(
            "SELECT id FROM partitions WHERE generation IS NOT NULL AND files>0 ORDER BY id",
        )?;
        for id in query.query_map([], |row| row.get::<_, i64>(0))? {
            let path = partition(&entry.directory, id?);
            ensure!(canonical(&path)? == path, "invalid partition directory");
            paths.push((path,entry.id.clone()));
        }
    }
    Ok(paths)
}

pub(crate) fn evidence_leaf(ws: &Workspace, id: &str) -> Result<Option<PathBuf>> {
    Ok(evidence_origin(ws, id)?.map(|entry| entry.0))
}

pub(crate) fn evidence_origin(ws: &Workspace, id: &str) -> Result<Option<(PathBuf,String)>> {
    for entry in registrations(ws, None)?
        .into_iter()
        .filter(|entry| entry.enabled)
    {
        let Some(db) = plan_db(&entry.directory, false)? else {
            continue;
        };
        if let Some(part) = db
            .query_row("SELECT part FROM routes WHERE object_id=?1", [id], |row| {
                row.get::<_, i64>(0)
            })
            .optional()?
        {
            let path = partition(&entry.directory, part);
            ensure!(canonical(&path)? == path, "invalid partition directory");
            return Ok(Some((path,entry.id)));
        }
    }
    Ok(None)
}

pub(crate) mod filter;
