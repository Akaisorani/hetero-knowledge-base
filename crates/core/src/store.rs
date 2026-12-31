use std::{
    collections::BTreeSet,
    fs::{self, File, OpenOptions},
    path::{Component, Path, PathBuf},
};

use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OptionalExtension, params, params_from_iter};
use serde::Serialize;

use crate::{
    ingestion::{canonical, is_link},
    model::*,
};

pub struct Workspace {
    pub root: PathBuf,
    read_only: bool,
    pub(crate) origin: Option<crate::scoped::Origin>,
    archive: Option<crate::archive::ArchiveReader>,
}

pub(crate) fn destination(path: &Path) -> Result<PathBuf> {
    let absolute = if path.is_absolute() {
        path.to_owned()
    } else {
        std::env::current_dir()?.join(path)
    };
    let mut normalized = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                normalized.pop();
            }
            _ => normalized.push(component),
        }
    }
    let mut existing = normalized.as_path();
    let mut suffix = vec![];
    while !existing.exists() {
        suffix.push(
            existing
                .file_name()
                .context("invalid workspace path")?
                .to_owned(),
        );
        existing = existing
            .parent()
            .context("no existing workspace ancestor")?;
    }
    let mut resolved = canonical(existing)?;
    for part in suffix.into_iter().rev() {
        resolved.push(part);
    }
    Ok(resolved)
}

impl Workspace {
    pub fn open(path: &Path, source: Option<&Path>, create: bool) -> Result<Self> {
        Self::open_mode(path, source, create, false)
    }

    pub(crate) fn open_parent(path: &Path) -> Result<Self> {
        Self::open_mode(path, None, false, true)
    }

    fn open_mode(
        path: &Path,
        source: Option<&Path>,
        create: bool,
        read_only: bool,
    ) -> Result<Self> {
        let root = destination(path)?;
        if let Some(source) = source {
            ensure!(
                !root.starts_with(source) && !source.starts_with(&root),
                "workspace and source directory must not overlap; no source files were written"
            );
        }
        let marker = root.join(".knowledge-workspace");
        if !marker.exists() {
            ensure!(
                create,
                "knowledge workspace does not exist; run ingest first"
            );
            if root.exists() {
                ensure!(
                    fs::read_dir(&root)?.next().is_none(),
                    "refusing to use a nonempty directory without a knowledge workspace marker"
                );
            }
            fs::create_dir_all(&root)?;
            use std::io::Write;
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&marker)?;
            file.write_all(b"hetero-knowledge-base/workspace-v1\n")?;
            file.sync_all()?;
        }
        ensure!(
            !is_link(&fs::symlink_metadata(&marker)?),
            "workspace marker must not be a link"
        );
        ensure!(
            fs::read_to_string(&marker)? == "hetero-knowledge-base/workspace-v1\n",
            "unrecognized workspace format"
        );
        let origin = crate::scoped::Origin::load(&root)?;
        ensure!(
            !(read_only && origin.is_some()),
            "nested read views are unsupported"
        );
        let archive = if let Some(path) = std::env::var_os("HETEROKB_ARCHIVE_VIEW") {
            ensure!(
                !create && origin.is_none() && crate::archive::authorized(&root, Path::new(&path))?,
                "invalid archive view"
            );
            Some(crate::archive::ArchiveReader::default())
        } else {None};
        let workspace = Self {
            root,
            read_only: read_only || archive.is_some(),
            archive,
            origin,
        };
        if !create {
            ensure!(
                workspace.root.join("catalog.db").is_file(),
                "workspace catalog is missing"
            );
        }
        let _ = workspace.catalog()?;
        if let Some(origin) = &workspace.origin {
            ensure!(!create, "scoped workspaces are read-only");
            origin.current()?;
        }
        Ok(workspace)
    }
    pub fn catalog(&self) -> Result<Connection> {
        ensure!(
            canonical(&self.root)? == self.root,
            "workspace root changed during operation"
        );
        let path = self.root.join("catalog.db");
        if path.exists() {
            ensure!(
                !is_link(&fs::symlink_metadata(&path)?)
                    && canonical(&path)?.starts_with(&self.root),
                "catalog must be an ordinary workspace file"
            );
        }
        if self.read_only {
            Ok(Connection::open_with_flags(
                path,
                rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
            )?)
        } else {
            kb_catalog::open(&path)
        }
    }
    pub fn lock(&self) -> Result<File> {
        ensure!(
            !self.read_only && self.origin.is_none(),
            "scoped workspaces are read-only"
        );
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(self.root.join("writer.lock"))?;
        file.try_lock()
            .context("another indexing/repair process is using this workspace")?;
        Ok(file)
    }
    pub fn reader(&self) -> Result<File> {
        if self.read_only {
            let file = File::open(self.root.join("readers.lock"))?;
            file.lock_shared()?;
            return Ok(file);
        }
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(self.root.join("readers.lock"))?;
        file.lock_shared()?;
        Ok(file)
    }
    pub fn purge_inactive(&self) -> Result<()> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(self.root.join("readers.lock"))?;
        file.lock()?;
        let Some(active) = self.active()? else {
            return Ok(());
        };
        let mut connection = self.catalog()?;
        let old = {
            let mut statement = connection
                .prepare("SELECT generation FROM knowledge_generations WHERE generation<?1")?;
            statement
                .query_map([active], |r| r.get::<_, i64>(0))?
                .collect::<rusqlite::Result<Vec<_>>>()?
        };
        for generation in old {
            let path = self.generation_dir(generation);
            if path.exists() {
                ensure!(
                    !is_link(&fs::symlink_metadata(&path)?)
                        && canonical(&path)?.starts_with(&self.root),
                    "unsafe generation cleanup path"
                );
                fs::remove_dir_all(path)?;
            }
            let tx = connection.transaction()?;
            tx.execute(
                "DELETE FROM knowledge_objects WHERE generation=?1",
                [generation],
            )?;
            tx.execute(
                "DELETE FROM knowledge_generations WHERE generation=?1",
                [generation],
            )?;
            tx.execute(
                "DELETE FROM knowledge_state WHERE key=?1",
                [format!("search-header:{generation}")],
            )?;
            tx.commit()?;
        }
        Ok(())
    }
    pub fn generation_dir(&self, generation: i64) -> PathBuf {
        self.root.join("generations").join(format!("g{generation}"))
    }
    pub fn reset_unpublished(&self, generation: i64) -> Result<()> {
        ensure!(
            self.active()? != Some(generation),
            "cannot reset a published generation"
        );
        let path = self.generation_dir(generation);
        ensure!(
            destination(&path)?.starts_with(&self.root),
            "generation parent escaped workspace"
        );
        if path.exists() {
            ensure!(
                !is_link(&fs::symlink_metadata(&path)?),
                "refusing to remove linked generation"
            );
            ensure!(
                canonical(&path)?.starts_with(&self.root),
                "generation escaped workspace"
            );
            fs::remove_dir_all(&path)?;
        }
        fs::create_dir_all(&path)?;
        Ok(())
    }
    pub fn source(&self, root: &Path, file: bool) -> Result<String> {
        self.source_kind(
            root,
            if file {
                "filesystem_file"
            } else {
                "filesystem"
            },
            None,
        )
    }
    pub(crate) fn source_kind(
        &self,
        root: &Path,
        kind: &str,
        configuration: Option<&str>,
    ) -> Result<String> {
        let mut connection = self.catalog()?;
        let sources = crate::workspace::source_list(self)?;
        let tx = connection.transaction()?;
        let uri = root.to_str().context("non-Unicode root")?;
        if let Some(id) = tx
            .query_row(
                "SELECT source_id FROM sources WHERE root_uri=?1 AND kind=?2",
                params![uri, kind],
                |r| r.get(0),
            )
            .optional()?
        {
            return Ok(id);
        }
        for source in sources {
            let existing = &source.root;
            if root.starts_with(existing) || existing.starts_with(root) {
                let removed = tx.execute(
                    "DELETE FROM sources WHERE source_id=?1
                     AND EXISTS (SELECT 1 FROM source_activity WHERE source_id=?1 AND phase='failed'
                        AND last_success_generation IS NULL AND pending_generation IS NULL)
                     AND NOT EXISTS (SELECT 1 FROM knowledge_objects WHERE source_id=?1)",
                    [&source.source_id],
                )?;
                ensure!(
                    removed == 1,
                    "authorized source roots must not overlap; already registered: {}. Reuse the registered folder or choose a separate workspace",
                    existing.display()
                );
            }
        }
        let id = new_id("source");
        tx.execute(
            "INSERT INTO sources(source_id,kind,root_uri,enabled) VALUES (?1,?2,?3,1)",
            params![id, kind, uri],
        )?;
        if let Some(configuration) = configuration {
            tx.execute(
                "INSERT INTO knowledge_state(key,value) VALUES (?1,?2)",
                params![format!("large-source:{id}"), configuration],
            )?;
        }
        tx.commit()?;
        Ok(id)
    }
    pub(crate) fn local_files(&self)->bool{ self.origin.is_none() && self.archive.is_none() }
    pub fn roots(&self) -> Result<std::collections::BTreeMap<String, PathBuf>> {
        let connection = self.catalog()?;
        let mut statement = connection.prepare(
            "SELECT source_id,root_uri FROM sources WHERE enabled=1 AND kind IN ('filesystem','filesystem_file')",
        )?;
        Ok(statement
            .query_map([], |r| {
                Ok((r.get(0)?, PathBuf::from(r.get::<_, String>(1)?)))
            })?
            .collect::<rusqlite::Result<_>>()?)
    }
    pub fn active(&self) -> Result<Option<i64>> {
        let connection = self.catalog()?;
        let value: Option<String> = connection
            .query_row(
                "SELECT value FROM knowledge_state WHERE key='active_generation'",
                [],
                |r| r.get(0),
            )
            .optional()?;
        value
            .map(|v| v.parse().context("invalid active generation"))
            .transpose()
    }
    pub fn snapshot(&self, generation: i64) -> Result<Snapshot> {
        let json: String = self.catalog()?.query_row(
            "SELECT snapshot FROM knowledge_generations WHERE generation=?1",
            [generation],
            |r| r.get(0),
        )?;
        let mut snapshot: Snapshot = serde_json::from_str(&json)?;
        if let Some(origin) = &self.origin
            && let Some(model) = &mut snapshot.local_model
        {
            model.directory = origin.model_directory()?;
        }
        Ok(snapshot)
    }

    pub(crate) fn search_header(
        &self,
        generation: i64,
    ) -> Result<(String, Option<crate::embedding::LocalModel>, bool)> {
        let value: Option<String> = self
            .catalog()?
            .query_row(
                "SELECT value FROM knowledge_state WHERE key=?1",
                [format!("search-header:{generation}")],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(value) = value {
            return Ok(serde_json::from_str(&value)?);
        }
        let snapshot = self.snapshot(generation)?;
        let empty = !snapshot.objects().any(Object::searchable);
        Ok((snapshot.model, snapshot.local_model, empty))
    }

    pub(crate) fn verify_source(&self, source: &SourceRef, root: &Path) -> Result<()> {
        if let Some(archive) = &self.archive {
            archive.source(source)
        } else if let Some(origin) = &self.origin {
            origin.verify(
                &source.source_id,
                &source.file_id,
                source.version,
                &source.file_hash,
                source.visual.as_ref(),
            )
        } else {
            let path=Path::new(&source.path);
            crate::ingestion::verify_source_bytes(path, &source.file_hash, root)?;
            crate::media::verify_companion(path,root,source.visual.as_ref())
        }
    }
    pub(crate) fn verify_file(&self, file: &FileRecord, root: &Path) -> Result<()> {
        if let Some(archive) = &self.archive {
            archive.verify(&file.hash)?;
            for item in &file.objects {
                archive.source(&item.source)?;
            }
            Ok(())
        } else if let Some(origin) = &self.origin {
            origin.verify(&file.source_id, &file.id, file.version, &file.hash, None)
        } else {
            crate::ingestion::verify_file(file, root)
        }
    }
    pub fn stage(&self, snapshot: &Snapshot) -> Result<i64> {
        self.stage_change(snapshot, None)
    }
    pub(crate) fn stage_change(
        &self,
        snapshot: &Snapshot,
        change: Option<&crate::workspace::Change>,
    ) -> Result<i64> {
        self.stage_for(snapshot, change, None, None)
    }
    pub(crate) fn stage_for(
        &self,
        snapshot: &Snapshot,
        change: Option<&crate::workspace::Change>,
        source: Option<&str>,
        connector_commit: Option<&str>,
    ) -> Result<i64> {
        let mut connection = self.catalog()?;
        let tx = connection.transaction()?;
        let busy: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM knowledge_state WHERE key GLOB 'source_change:*')",
            [],
            |r| r.get(0),
        )?;
        ensure!(!busy, "an unfinished source change needs repair");
        let generation: i64 = tx.query_row(
            "SELECT coalesce(max(generation),0)+1 FROM knowledge_generations",
            [],
            |r| r.get(0),
        )?;
        tx.execute(
            "INSERT INTO knowledge_generations VALUES (?1,'building',?2,NULL)",
            params![generation, serde_json::to_string(snapshot)?],
        )?;
        tx.execute(
            "INSERT INTO knowledge_state VALUES (?1,?2)",
            params![
                format!("search-header:{generation}"),
                serde_json::to_string(&(
                    &snapshot.model,
                    &snapshot.local_model,
                    !snapshot.objects().any(Object::searchable)
                ))?
            ],
        )?;
        if let Some(change) = change {
            tx.execute(
                "INSERT INTO knowledge_state VALUES (?1,?2)",
                params![
                    format!("source_change:{generation}"),
                    serde_json::to_string(change)?
                ],
            )?;
        }
        if let Some(id) = source {
            if let Some(receipt) = connector_commit {
                tx.execute(
                    "INSERT INTO knowledge_state VALUES (?1,?2)",
                    params![format!("connector-pending:{generation}"), serde_json::to_string(&(id, receipt))?],
                )?;
            }
            tx.execute("UPDATE source_activity SET phase='building',pending_generation=?2 WHERE source_id=?1",params![id,generation])?;
        }
        for engine in ["lance", "ladybug"] {
            tx.execute("INSERT INTO index_jobs(job_id,object_id,target_engine,operation,version,state) VALUES (?1,?2,?3,'upsert',?4,'pending')",
                params![new_id("job"), format!("generation:{generation}"), engine, generation])?;
        }
        tx.commit()?;
        Ok(generation)
    }
    pub fn job(
        &self,
        generation: i64,
        engine: &str,
        state: &str,
        error: Option<&str>,
    ) -> Result<()> {
        let connection = self.catalog()?;
        connection.execute("UPDATE index_jobs SET state=?1,error=?2,retries=retries+CASE WHEN ?1='running' AND state!='pending' THEN 1 ELSE 0 END WHERE object_id=?3 AND target_engine=?4",
            params![state, error, format!("generation:{generation}"), engine])?;
        if engine == "lance" && state == "running" {
            connection.execute("UPDATE source_activity SET phase='building',last_error=NULL WHERE pending_generation=?1",[generation])?;
        }
        Ok(())
    }
    pub fn failed(&self, generation: i64, error: &str) -> Result<()> {
        let mut connection = self.catalog()?;
        let tx = connection.transaction()?;
        tx.execute(
            "UPDATE knowledge_generations SET state='failed',error=?1 WHERE generation=?2",
            params![error, generation],
        )?;
        tx.execute("UPDATE index_jobs SET state='failed',error=?1 WHERE object_id=?2 AND state!='succeeded'", params![error,format!("generation:{generation}")])?;
        tx.execute("UPDATE source_activity SET phase='failed',last_error=substr(?1,1,1000) WHERE pending_generation=?2",params![error,generation])?;
        tx.commit()?;
        Ok(())
    }
    pub fn pending(&self) -> Result<Vec<i64>> {
        let connection = self.catalog()?;
        let mut statement = connection.prepare("SELECT generation FROM knowledge_generations WHERE state!='ready' AND generation>coalesce((SELECT CAST(value AS INTEGER) FROM knowledge_state WHERE key='active_generation'),0) ORDER BY generation DESC")?;
        Ok(statement
            .query_map([], |r| r.get(0))?
            .collect::<rusqlite::Result<_>>()?)
    }
    /// The only publication point. Engine files have already been committed.
    pub fn publish(&self, generation: i64, snapshot: &Snapshot) -> Result<()> {
        let mut connection = self.catalog()?;
        let tx = connection.transaction()?;
        let completed: i64 = tx.query_row(
            "SELECT count(*) FROM index_jobs WHERE object_id=?1 AND state='succeeded'",
            [format!("generation:{generation}")],
            |r| r.get(0),
        )?;
        ensure!(
            completed == 2,
            "both engine jobs must succeed before publication"
        );
        tx.execute("DELETE FROM files WHERE source_id IN (SELECT source_id FROM sources WHERE kind IN ('filesystem','filesystem_file'))", [])?;
        tx.execute_batch("CREATE INDEX IF NOT EXISTS files_by_source_path ON files(source_id,path); CREATE TABLE IF NOT EXISTS indexed_stamps(file_id TEXT PRIMARY KEY, modified TEXT); DELETE FROM indexed_stamps;")?;
        tx.execute_batch("CREATE TABLE IF NOT EXISTS table_views_v2(file_id TEXT PRIMARY KEY, source TEXT NOT NULL, filename TEXT NOT NULL, sheets TEXT NOT NULL); DELETE FROM table_views_v2;")?;
        for file in &snapshot.files {
            let mut sheets = Vec::new();
            let mut last = None;
            for o in &file.objects {
                if matches!(o.source.offset_basis.as_str(), "table-summary-v1"|"office-xlsx-cells-utf8-v2"|"table-records-v2") && last != Some(&o.title) {
                    last=Some(&o.title);
                    sheets.push((&o.id,&o.title,o.source.offset_basis=="table-summary-v1"));
                }
            }
            if !sheets.is_empty(){
                let filename=std::path::Path::new(&file.path).file_name().unwrap_or_default().to_string_lossy();
                tx.execute("INSERT INTO table_views_v2 VALUES (?1,?2,?3,?4)",
                    params![file.id,file.source_id,filename,serde_json::to_string(&sheets)?])?;
            }
            tx.execute("INSERT INTO indexed_stamps VALUES (?1,?2)",params![file.id,file.objects.first().and_then(|o|o.source.file_modified_utc.as_ref())])?;
            tx.execute(
                "INSERT INTO files VALUES (?1,?2,?3,?4,?5,'ready')",
                params![file.id, file.source_id, file.path, file.hash, file.version],
            )?;
            let doc_id = id("doc", &[&file.id]);
            let title = Path::new(&file.path)
                .file_name()
                .unwrap_or_default()
                .to_string_lossy();
            tx.execute(
                "INSERT INTO documents VALUES (?1,?2,'text',?3,?4)",
                params![doc_id, file.id, title, file.version],
            )?;
            let mut ordinal = 0;
            for object in &file.objects {
                tx.execute(
                    "INSERT INTO knowledge_objects VALUES (?1,?2,?3,?4)",
                    params![
                        generation,
                        object.id,
                        object.source.source_id,
                        serde_json::to_string(object)?
                    ],
                )?;
                if object.searchable() {
                    tx.execute(
                        "INSERT INTO chunks VALUES (?1,?2,?3,?4,?5,?6,?7)",
                        params![
                            object.id,
                            doc_id,
                            ordinal,
                            i64::try_from(object.source.start_line)?,
                            i64::try_from(object.source.end_line)?,
                            hash(object.text.as_bytes()),
                            file.version
                        ],
                    )?;
                    ordinal += 1;
                }
                if let Some(message) = &object.message {
                    tx.execute(
                        "INSERT OR IGNORE INTO conversations VALUES (?1,?2,?3)",
                        params![message.conversation_id, file.id, message.conversation_title],
                    )?;
                    tx.execute(
                        "INSERT INTO messages VALUES (?1,?2,?3,?4,?5,?6)",
                        params![
                            object.id,
                            message.conversation_id,
                            message.role,
                            object.text,
                            message.created_at,
                            serde_json::to_string(&object.source)?
                        ],
                    )?;
                }
            }
        }
        tx.execute(
            "UPDATE knowledge_generations SET state='ready',error=NULL WHERE generation=?1",
            [generation],
        )?;
        tx.execute("INSERT INTO knowledge_state VALUES ('active_generation',?1) ON CONFLICT(key) DO UPDATE SET value=excluded.value", [generation.to_string()])?;
        for engine in ["lance", "ladybug"] {
            tx.execute("INSERT INTO index_versions VALUES (?1,?2,'ready') ON CONFLICT(engine) DO UPDATE SET active_generation=excluded.active_generation,status='ready'", params![engine,generation])?;
        }
        crate::workspace::publish_change(&tx, generation)?;
        let owner: Option<String> = tx
            .query_row(
                "SELECT source_id FROM source_activity WHERE pending_generation=?1",
                [generation],
                |r| r.get(0),
            )
            .optional()?;
        if let Some(id) = owner {
            crate::workspace::scan_succeeded(&tx, &id, generation)?;
        }
        tx.execute("UPDATE source_activity SET phase='failed',last_error='Scan interrupted before publication; rescan this source',pending_generation=NULL WHERE pending_generation<?1",[generation])?;
        tx.commit()?;
        Ok(())
    }
    pub fn lookup(&self, generation: i64, ids: &BTreeSet<String>) -> Result<Vec<Object>> {
        let connection = self.catalog()?;
        let ids = ids.iter().collect::<Vec<_>>();
        let mut objects = vec![];
        for batch in ids.chunks(400) {
            let sql = format!(
                "SELECT o.object_json FROM knowledge_objects o JOIN sources s ON s.source_id=o.source_id WHERE o.generation=?1 AND s.enabled=1 AND o.object_id IN ({})",
                vec!["?"; batch.len()].join(",")
            );
            let mut values = vec![rusqlite::types::Value::Integer(generation)];
            values.extend(
                batch
                    .iter()
                    .map(|s| rusqlite::types::Value::Text(s.to_string())),
            );
            let mut statement = connection.prepare(&sql)?;
            for row in statement.query_map(params_from_iter(values), |r| r.get::<_, String>(0))? {
                objects.push(serde_json::from_str(&row?)?);
            }
        }
        Ok(objects)
    }
    pub fn objects_page(&self, generation: i64, after: &str, limit: i64) -> Result<Vec<Object>> {
        let connection = self.catalog()?;
        let mut statement = connection.prepare(
            "SELECT o.object_json FROM knowledge_objects o JOIN sources s ON s.source_id=o.source_id
             WHERE o.generation=?1 AND s.enabled=1 AND o.object_id>?2 ORDER BY o.object_id LIMIT ?3",
        )?;
        let rows = statement.query_map(rusqlite::params![generation, after, limit], |row| {
            row.get::<_, String>(0)
        })?;
        rows.map(|row| Ok(serde_json::from_str(&row?)?)).collect()
    }

    pub fn status(&self) -> Result<WorkspaceStatus> {
        let _reader = self.reader()?;
        let connection = self.catalog()?;
        let active = self.active()?;
        let (files, objects, model, dimensions) = if let Some(g) = active {
            let s = self.snapshot(g)?;
            (
                s.files.len(),
                s.objects().count(),
                s.model.clone(),
                s.dimensions(),
            )
        } else {
            (0, 0, MODEL.into(), crate::model::DIMENSIONS)
        };
        let mut statement = connection
            .prepare("SELECT state,count(*) FROM index_jobs GROUP BY state ORDER BY state")?;
        let jobs = statement
            .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))?
            .collect::<rusqlite::Result<_>>()?;
        Ok(WorkspaceStatus {
            active_generation: active,
            vector_build: active
                .map(|g| self.generation_dir(g).join("vector-build.json"))
                .filter(|p| p.is_file())
                .map(|p| -> Result<_> { Ok(serde_json::from_slice(&fs::read(p)?)?) })
                .transpose()?,
            pending_generation: self.pending()?.first().copied(),
            files,
            objects,
            model,
            dimensions,
            jobs,
        })
    }
}

#[derive(Serialize)]
pub struct WorkspaceStatus {
    pub vector_build: Option<crate::engines::VectorBuild>,
    pub active_generation: Option<i64>,
    pub pending_generation: Option<i64>,
    pub files: usize,
    pub objects: usize,
    pub model: String,
    pub dimensions: usize,
    pub jobs: std::collections::BTreeMap<String, i64>,
}
