use crate::{
    Fault, Profile,
    backend::worker,
    records,
    snapshots::{MAX_BINARY, binary_ext, hash},
};
use anyhow::{Context, Result, ensure};
use rusqlite::params;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
};

const OWNER: &str = ".heterokb-snapshot-cache";
const MANIFEST: &str = ".heterokb-generated-manifest";
#[derive(Serialize, Deserialize, PartialEq, Eq)]
struct Manifest {
    owner: String,
    revision: i64,
    files: BTreeMap<String, String>,
}

fn plain(path: &Path) -> Result<fs::Metadata> {
    let meta = fs::symlink_metadata(path)?;
    ensure!(!meta.is_symlink(), "linked cache entry");
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        ensure!(meta.file_attributes() & 0x400 == 0, "cache reparse point");
    }
    Ok(meta)
}
fn small(path: &Path, max: usize) -> Result<Vec<u8>> {
    ensure!(plain(path)?.is_file(), "expected a regular cache file");
    let mut bytes = Vec::new();
    fs::File::open(path)?
        .take(max as u64 + 1)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= max, "unexpected cache file size");
    Ok(bytes)
}
fn write_new(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new().create_new(true).write(true).open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}
fn verify_tree(dir: &Path, owner: &str) -> Result<Manifest> {
    ensure!(plain(dir)?.is_dir(), "invalid published cache");
    let manifest: Manifest = serde_json::from_slice(&small(&dir.join(MANIFEST), 512 * 1024)?)?;
    ensure!(manifest.owner == owner, "cache ownership mismatch");
    let dirs = manifest
        .files
        .keys()
        .filter_map(|path| path.split_once('/').map(|p| p.0))
        .collect::<BTreeSet<_>>();
    let mut seen = BTreeSet::new();
    for folder in fs::read_dir(dir)? {
        let folder = folder?;
        let key = folder
            .file_name()
            .into_string()
            .map_err(|_| Fault("cache_modified"))?;
        if key == MANIFEST {
            continue;
        }
        ensure!(
            dirs.contains(key.as_str()) && plain(&folder.path())?.is_dir(),
            "unexpected cache directory"
        );
        for file in fs::read_dir(folder.path())? {
            let file = file?;
            let name = file
                .file_name()
                .into_string()
                .map_err(|_| Fault("cache_modified"))?;
            let relative = format!("{key}/{name}");
            let expected = manifest
                .files
                .get(&relative)
                .context("unexpected cache file")?;
            ensure!(
                hash(&small(&file.path(), MAX_BINARY)?) == *expected,
                "cache file changed"
            );
            seen.insert(relative);
        }
    }
    ensure!(seen.len() == manifest.files.len(), "missing cache files");
    Ok(manifest)
}
fn retire(prior: &Path, parent: &Path, owner: &str) -> Result<()> {
    ensure!(
        prior.canonicalize()? == parent.canonicalize()?.join("previous"),
        "invalid cache destination"
    );
    verify_tree(prior, owner)?;
    // The validated tree contains only files and directories we generated.
    fs::remove_dir_all(prior)?;
    Ok(())
}
fn target(
    cache: &Path,
    p: &Profile,
    source: &str,
    registered: &Value,
) -> Result<(PathBuf, String)> {
    let parent = cache
        .parent()
        .context("cache requires a parent")?
        .canonicalize()?;
    let cache = parent.join(
        cache
            .file_name()
            .context("cache requires a directory name")?,
    );
    ensure!(
        !cache.starts_with(&p.data_dir) && !p.data_dir.starts_with(&cache),
        "cache overlaps workspace"
    );
    let owner = hash(&serde_json::to_vec(&json!([p.workspace_id, p.data_dir]))?);
    let marker = cache.join(OWNER);
    let owned = marker.try_exists()? && small(&marker, 128)? == owner.as_bytes();
    for item in registered["sources"]
        .as_array()
        .context("invalid source list")?
    {
        let registered = Path::new(item["root"].as_str().context("invalid registered source")?);
        let root = registered
            .canonicalize()
            .unwrap_or_else(|_| registered.to_owned());
        ensure!(
            !cache.starts_with(&root) && (owned || !root.starts_with(&cache)),
            "cache overlaps original source"
        );
    }
    if !cache.exists() {
        fs::create_dir(&cache)?;
    }
    ensure!(plain(&cache)?.is_dir(), "invalid cache root");
    if !owned {
        ensure!(
            fs::read_dir(&cache)?.next().is_none(),
            "choose an empty snapshot cache"
        );
        write_new(&marker, owner.as_bytes())?;
    }
    let scope = hash(&serde_json::to_vec(&json!([owner, p.scope_id, source]))?);
    let dir = cache.join(&scope);
    if !dir.exists() {
        fs::create_dir(&dir)?;
    }
    ensure!(plain(&dir)?.is_dir(), "invalid source cache");
    Ok((dir, scope))
}
fn materialize(
    dir: &Path,
    owner: &str,
    p: &Profile,
    source: &str,
    revision: i64,
) -> Result<PathBuf> {
    let current = dir.join("indexed");
    let previous = dir.join("previous");
    if previous.exists() {
        verify_tree(&previous, owner)?;
        if current.exists() {
            verify_tree(&current, owner)?;
            retire(&previous, dir, owner)?;
        } else {
            fs::rename(&previous, &current)?;
        }
    }
    let prior = if current.exists() {
        Some(verify_tree(&current, owner)?)
    } else {
        None
    };
    let c = records::reader(p)?.context("missing snapshot store")?;
    let stage = tempfile::Builder::new().prefix("build-").tempdir_in(dir)?;
    let mut manifest = Manifest {
        owner: owner.into(),
        revision,
        files: BTreeMap::new(),
    };
    let mut stmt=c.prepare("SELECT object_id,path,body,digest FROM snapshot_files WHERE workspace=?1 AND scope=?2 AND source_id=?3 AND body IS NOT NULL ORDER BY object_id")?;
    let mut rows = stmt.query(params![p.workspace_id, p.scope_id, source])?;
    while let Some(row) = rows.next()? {
        let (id, name, sha): (String, String, String) = (row.get(0)?, row.get(1)?, row.get(3)?);
        let value = row.get_ref(2)?;
        let body = value.as_bytes()?;
        ensure!(
            id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit()) && hash(body) == sha,
            "invalid snapshot store"
        );
        let ext = Path::new(&name)
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or("txt")
            .to_ascii_lowercase();
        let ext = match value {
            rusqlite::types::ValueRef::Blob(_) => {
                binary_ext(&name).context("invalid binary snapshot type")?
            }
            _ => match ext.as_str() {
                "rs" | "py" | "md" | "markdown" | "sql" | "tex" | "c" | "cpp" | "cc" | "h"
                | "hpp" | "java" | "js" | "ts" => ext.as_str(),
                _ => "txt",
            },
        };
        let relative = format!("{id}/content.{ext}");
        fs::create_dir(stage.path().join(&id))?;
        write_new(&stage.path().join(&relative), body)?;
        manifest.files.insert(relative, sha);
    }
    if prior.as_ref() == Some(&manifest) {
        return Ok(current);
    }
    write_new(
        &stage.path().join(MANIFEST),
        &serde_json::to_vec(&manifest)?,
    )?;
    if prior.is_some() {
        fs::rename(&current, &previous)?;
    }
    if let Err(e) = fs::rename(stage.path(), &current) {
        if previous.exists() {
            fs::rename(&previous, &current)?;
        }
        return Err(e.into());
    }
    if previous.exists() {
        retire(&previous, dir, owner)?;
    }
    Ok(current)
}
async fn index(p: &Profile, kb: Option<&Path>, receipt: &Value) -> Result<Value> {
    let job = receipt["job_id"].as_str().context("invalid receipt")?;
    let source = receipt["source_id"].as_str().context("missing source")?;
    let revision = receipt["revision"]
        .as_i64()
        .context("invalid source revision")?;
    ensure!(
        p.snapshot_sources.iter().any(|s| s == source),
        "source grant changed"
    );
    if let Some(peer) = &p.peer {
        peer.check_source(p, source)?;
    }
    let cache = p
        .snapshot_index_root
        .as_ref()
        .context("snapshot index not configured")?;
    let data = p.data_dir.to_string_lossy().into_owned();
    let roots = worker(
        p,
        kb,
        vec!["sources".into(), "--data-dir".into(), data.clone()],
        None,
    )
    .await?;
    let (dir, owner) = target(cache, p, source, &roots)?;
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(dir.join("publish.lock"))?;
    lock.try_lock().map_err(|_| Fault("workspace_busy"))?;
    let recorded = records::job(p, job)?;
    if recorded["status"] == "published" {
        return Ok(recorded);
    }
    p.check_grant()?;
    let indexed = dir.join("indexed");
    for item in roots["sources"].as_array().context("invalid source list")? {
        if item["enabled"] != true
            && item["root"]
                .as_str()
                .and_then(|path| Path::new(path).canonicalize().ok())
                .is_some_and(|root| root == indexed)
        {
            return Err(Fault("source_disabled").into());
        }
    }
    let content = materialize(&dir, &owner, p, source, revision)?;
    let report = worker(
        p,
        kb,
        vec![
            "ingest".into(),
            "--root".into(),
            content.to_string_lossy().into_owned(),
            "--data-dir".into(),
            data,
        ],
        None,
    )
    .await?;
    let generation = report["generation"]
        .as_i64()
        .context("native index was not published")?;
    let mut published = receipt.clone();
    published["status"] = json!("published");
    published["index_status"] = json!("indexed");
    published["generation"] = json!(generation);
    published["native_source_id"] = report["source_id"].clone();
    published.as_object_mut().unwrap().remove("retryable");
    let writer = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(p.data_dir.join("writer.lock"))?;
    writer.try_lock().map_err(|_| Fault("workspace_busy"))?;
    let mut c = records::writer(p)?;
    let tx = c.transaction()?;
    let n = tx.execute(
        "DELETE FROM snapshot_index_queue WHERE workspace=?1 AND scope=?2 AND source=?3 AND job=?4",
        params![p.workspace_id, p.scope_id, source, job],
    )?;
    ensure!(n == 1, "pending index receipt changed");
    tx.execute(
        "UPDATE receipts SET receipt=?1 WHERE job=?2",
        params![published.to_string(), job],
    )?;
    tx.commit()?;
    Ok(published)
}
pub(crate) async fn finish(p: &Profile, kb: Option<&Path>, mut receipt: Value) -> Result<Value> {
    if receipt["status"] != "pending_index" {
        return Ok(receipt);
    }
    match index(p, kb, &receipt).await {
        Ok(done) => Ok(done),
        Err(e) => {
            eprintln!("Snapshot index pending: {e}");
            receipt["retryable"] = json!(true);
            Ok(receipt)
        }
    }
}
