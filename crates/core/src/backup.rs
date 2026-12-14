//! A backup is a portable, hash-checked directory with one published workspace.
use crate::{
    ingestion::{canonical, is_link},
    store::Workspace,
    workspace,
};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    fs,
    path::{Component, Path, PathBuf},
};

pub(crate) const VISUAL_INDEXES: [&str; 2] = [
    "siglip2-vision-v1.sqlite3",
    "siglip2-naflex-int8-p576.sqlite3",
];

#[derive(Serialize, Deserialize)]
pub struct Manifest {
    pub format: u32,
    pub generation: i64,
    pub files: BTreeMap<String, String>,
}

fn new_destination(path: &Path, protected: &Path) -> Result<PathBuf> {
    let absolute = std::path::absolute(path)?;
    let parent = canonical(
        absolute
            .parent()
            .context("destination needs a parent directory")?,
    )?;
    let dest = parent.join(absolute.file_name().context("destination needs a name")?);
    ensure!(
        !dest.exists() && !dest.starts_with(protected) && !protected.starts_with(&dest),
        "choose a new destination outside the input directory"
    );
    Ok(dest)
}

fn copy_object(
    root: &Path,
    src: &Path,
    out: &Path,
    manifest: &mut Manifest,
    verify: bool,
) -> Result<()> {
    let meta = fs::symlink_metadata(src)?;
    ensure!(
        !is_link(&meta) && canonical(src)?.starts_with(root),
        "linked backup inputs are unsupported"
    );
    let relative = src.strip_prefix(root)?;
    let dest = out.join(relative);
    if meta.is_dir() {
        fs::create_dir_all(&dest)?;
        for entry in fs::read_dir(src)? {
            let entry = entry?;
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if !["-wal", "-shm", "-journal"].iter().any(|suffix| {
                name.strip_suffix(suffix)
                    .is_some_and(|s| s.ends_with(".db") || s.ends_with(".sqlite3"))
            }) {
                copy_object(root, &entry.path(), out, manifest, verify)?;
            }
        }
    } else {
        ensure!(meta.is_file(), "backup expects regular files");
        fs::create_dir_all(dest.parent().context("missing parent")?)?;
        let sqlite = matches!(
            src.extension().and_then(|e| e.to_str()),
            Some("db" | "sqlite3")
        );
        if sqlite {
            let db = Connection::open_with_flags(src, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
            db.execute(
                "VACUUM INTO ?1",
                [dest.to_str().context("invalid output path")?],
            )?;
        } else {
            fs::copy(src, &dest)?;
        }
        let checksum = crate::model::file_sha256(&dest)?;
        if verify && !sqlite {
            ensure!(
                checksum == crate::model::file_sha256(src)?,
                "copied index checksum mismatch"
            );
        }
        manifest.files.insert(
            relative
                .to_str()
                .context("invalid backup path")?
                .replace('\\', "/"),
            checksum,
        );
    }
    Ok(())
}

pub fn backup(data: &Path, to: &Path) -> Result<Manifest> {
    copy_published(data, to, false)
}

/// Stage a usable copy at the destination. The caller switches its active
/// location only after success and can retain the original as a rollback copy.
pub fn migrate(data: &Path, to: &Path) -> Result<Manifest> {
    copy_published(data, to, true)
}

fn copy_published(data: &Path, to: &Path, migrate: bool) -> Result<Manifest> {
    let ws = Workspace::open(data, None, false)?;
    let _writer = ws.lock()?;
    let _reader = ws.reader()?;
    ensure!(
        ws.pending()?.is_empty(),
        "finish pending index repair before copying the workspace"
    );
    let sources = workspace::source_list(&ws)?;
    let _scans = crate::large_source::snapshot_locks(&ws)?;
    let partitions = crate::large_source::snapshot_files(&ws)?;
    let generation = ws.active()?.unwrap_or(0);
    ensure!(
        generation > 0 || !partitions.is_empty(),
        "no published generation"
    );
    let dest = new_destination(to, &ws.root)?;
    for source in sources {
        ensure!(
            !dest.starts_with(source.root),
            "backup destination is inside a source"
        )
    }
    let tmp = tempfile::Builder::new()
        .prefix(".kb-copy-")
        .tempdir_in(dest.parent().context("destination needs a parent")?)?;
    let mut manifest = Manifest {
        format: if !partitions.is_empty() { 2 } else { 1 },
        generation,
        files: Default::default(),
    };
    for name in [
        ".knowledge-workspace",
        "catalog.db",
        "agent-records.sqlite3",
        crate::agent_context::FILE,
        "cross-graph.sqlite3",
    ]
    .into_iter()
    .chain(VISUAL_INDEXES)
    {
        let file = ws.root.join(name);
        if matches!(name, ".knowledge-workspace" | "catalog.db") || file.exists() {
            copy_object(&ws.root, &file, tmp.path(), &mut manifest, migrate)?;
        }
    }
    if generation > 0 {
        copy_object(
            &ws.root,
            &ws.generation_dir(generation),
            tmp.path(),
            &mut manifest,
            migrate,
        )?;
    }
    for path in partitions {
        copy_object(&ws.root, &path, tmp.path(), &mut manifest, migrate)?;
    }
    if migrate {
        validate_workspace(tmp.path(), &dest, generation)?;
        for name in ["catalog.db", "agent-records.sqlite3"] {
            let path = tmp.path().join(name);
            if path.is_file() {
                let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
                let result: String = db.query_row("PRAGMA quick_check", [], |row| row.get(0))?;
                ensure!(result == "ok", "copied database is invalid: {name}");
            }
        }
    } else {
        let bytes = serde_json::to_vec_pretty(&manifest)?;
        ensure!(
            bytes.len() <= 128 * 1024 * 1024,
            "backup manifest exceeds limit"
        );
        fs::write(tmp.path().join("backup-manifest.json"), bytes)?;
    }
    fs::rename(tmp.path(), dest)?;
    Ok(manifest)
}

pub fn restore(from: &Path, to: &Path) -> Result<Manifest> {
    let root = canonical(from)?;
    let manifest_path = root.join("backup-manifest.json");
    ensure!(
        fs::metadata(&manifest_path)?.len() <= 128 * 1024 * 1024
            && !is_link(&fs::symlink_metadata(&manifest_path)?),
        "invalid backup manifest"
    );
    let manifest: Manifest = serde_json::from_slice(&fs::read(manifest_path)?)?;
    ensure!(
        ((manifest.format == 1 && manifest.generation > 0)
            || (manifest.format == 2
                && manifest.generation >= 0
                && manifest
                    .files
                    .keys()
                    .any(|name| name.ends_with("/inventory.db"))))
            && manifest.files.contains_key("catalog.db")
            && manifest.files.contains_key(".knowledge-workspace"),
        "unsupported or incomplete backup"
    );
    let dest = new_destination(to, &root)?;
    let catalog_file = root.join("catalog.db");
    ensure!(
        canonical(&catalog_file)?.starts_with(&root)
            && !is_link(&fs::symlink_metadata(&catalog_file)?)
            && crate::model::file_sha256(&catalog_file)? == manifest.files["catalog.db"],
        "invalid backup catalog"
    );
    {
        let catalog = Connection::open_with_flags(&catalog_file, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        let mut query = catalog.prepare(
            "SELECT root_uri FROM sources WHERE kind IN ('filesystem','filesystem_file','sharded')",
        )?;
        for source in query.query_map([], |r| r.get::<_, String>(0))? {
            ensure!(
                !dest.starts_with(Path::new(&source?)),
                "restore destination is inside a source"
            );
        }
    }
    let tmp = tempfile::Builder::new()
        .prefix(".kb-copy-")
        .tempdir_in(dest.parent().context("destination needs a parent")?)?;
    let generation = PathBuf::from("generations").join(format!("g{}", manifest.generation));
    for (name, expected) in &manifest.files {
        let path = Path::new(name);
        ensure!(
            !name.contains(['\\', ':'])
                && path.components().all(|c| matches!(c, Component::Normal(_)))
                && ((manifest.generation > 0 && path.starts_with(&generation))
                    || (manifest.format == 2 && partition_entry(name))
                    || VISUAL_INDEXES.contains(&name.as_str())
                    || name == "cross-graph.sqlite3"
                    || matches!(
                        name.as_str(),
                        ".knowledge-workspace"
                            | "catalog.db"
                            | "agent-records.sqlite3"
                            | crate::agent_context::FILE
                    )),
            "invalid backup entry"
        );
        let src = root.join(path);
        ensure!(
            canonical(&src)?.starts_with(&root)
                && !is_link(&fs::symlink_metadata(&src)?)
                && src.is_file(),
            "invalid backup input"
        );
        let output = tmp.path().join(path);
        fs::create_dir_all(output.parent().context("invalid output path")?)?;
        fs::copy(src, &output)?;
        ensure!(
            crate::model::file_sha256(&output)? == *expected,
            "backup checksum mismatch: {name}"
        );
    }
    validate_workspace(tmp.path(), &dest, manifest.generation)?;
    fs::rename(tmp.path(), dest)?;
    Ok(manifest)
}

fn partition_entry(name: &str) -> bool {
    let parts: Vec<_> = name.split('/').collect();
    let ["partitioned-sources", source, tail @ ..] = parts.as_slice() else {
        return false;
    };
    if !source
        .strip_prefix("source-")
        .is_some_and(|s| uuid::Uuid::parse_str(s).is_ok())
    {
        return false;
    }
    if tail == ["inventory.db"] {
        return true;
    }
    let [part, rest @ ..] = tail else {
        return false;
    };
    if !part
        .strip_prefix("part-")
        .is_some_and(|n| n.len() >= 6 && n.bytes().all(|b| b.is_ascii_digit()))
    {
        return false;
    }
    match rest {
        ["catalog.db" | ".knowledge-workspace"] => true,
        [file] => VISUAL_INDEXES.contains(file),
        ["generations", g, _, ..] => g
            .strip_prefix('g')
            .is_some_and(|n| n.parse::<u64>().is_ok()),
        _ => false,
    }
}

fn validate_workspace(path: &Path, dest: &Path, generation: i64) -> Result<()> {
    let ws = Workspace::open(path, None, false)?;
    ensure!(
        ws.active()?.unwrap_or(0) == generation
            && (generation == 0
                || (ws.generation_dir(generation).join("graph.lbdb").exists()
                    && ws.generation_dir(generation).join("vectors").is_dir())),
        "workspace generation mismatch"
    );
    let partitions = crate::large_source::snapshot_files(&ws)?;
    ensure!(
        generation > 0 || !partitions.is_empty(),
        "missing partitions"
    );
    for source in workspace::source_list(&ws)? {
        ensure!(
            !dest.starts_with(source.root),
            "restore destination is inside a source"
        )
    }
    Ok(())
}

#[derive(Serialize)]
pub struct DiskUsage {
    pub total_bytes: u64,
    pub catalog_bytes: u64,
    pub vector_bytes: u64,
    pub graph_bytes: u64,
    pub lexical_bytes: u64,
    pub active_generation: Option<i64>,
}

fn logical_size(path: &Path) -> Result<u64> {
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(0),
        Err(error) => return Err(error.into()),
    };
    if is_link(&meta) {
        return Ok(0);
    }
    if meta.is_file() {
        return Ok(meta.len());
    }
    fs::read_dir(path)?.try_fold(0, |size, entry| Ok(size + logical_size(&entry?.path())?))
}

pub fn disk_usage(data: &Path) -> Result<DiskUsage> {
    let ws = Workspace::open(data, None, false)?;
    let _reader = ws.reader()?;
    let active_generation = ws.active()?;
    let measured = |name: &str| {
        active_generation.map_or(Ok(0), |id| logical_size(&ws.generation_dir(id).join(name)))
    };
    Ok(DiskUsage {
        total_bytes: logical_size(&ws.root)?,
        catalog_bytes: logical_size(&ws.root.join("catalog.db"))?,
        vector_bytes: measured("vectors")?,
        graph_bytes: measured("graph.lbdb")?,
        lexical_bytes: measured(crate::lexical::INDEX)?,
        active_generation,
    })
}
