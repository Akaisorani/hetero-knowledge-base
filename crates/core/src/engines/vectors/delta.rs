//! Fork only immutable Lance fragments. Manifests, transaction state and
//! deletion masks always belong to the unpublished generation.
use super::*;
use crate::ingestion::is_link;
use std::{fs, path::Path};

const VERSION_LIMIT: u64 = 16;
const MAX_CHANGES: usize = 512;
pub(super) type Rows = Vec<(usize, String)>;

pub(super) struct Delta {
    stage: tempfile::TempDir,
    remove: Vec<String>,
    pub rows: Rows,
    pub reuse: BTreeSet<String>,
    total: usize,
    pub linked_bytes: u64,
}

fn fork(previous: &Path, to: &Path) -> Result<u64> {
    let src = previous.join("chunks.lance");
    let dst = to.join("chunks.lance");
    for path in [previous, src.as_path()] {
        let info = fs::symlink_metadata(path)?;
        ensure!(info.is_dir() && !is_link(&info), "invalid Lance directory");
    }
    fs::create_dir(&dst)?;
    let mut bytes = 0;
    for entry in fs::read_dir(&src)? {
        let entry = entry?;
        let name = entry.file_name();
        let info = fs::symlink_metadata(entry.path())?;
        ensure!(
            info.is_dir()
                && !is_link(&info)
                && matches!(
                    name.to_str(),
                    Some("data" | "_versions" | "_transactions" | "_deletions")
                ),
            "unsupported Lance layout"
        );
        let target = dst.join(&name);
        fs::create_dir(&target)?;
        for file in fs::read_dir(entry.path())? {
            let file = file?;
            let info = fs::symlink_metadata(file.path())?;
            ensure!(info.is_file() && !is_link(&info), "invalid Lance fragment");
            let out = target.join(file.file_name());
            if name == "data" {
                ensure!(
                    file.path().extension().is_some_and(|ext| ext == "lance"),
                    "unknown fragment"
                );
                fs::hard_link(file.path(), out)?;
                bytes += info.len();
            } else {
                fs::copy(file.path(), out)?;
            }
        }
    }
    ensure!(bytes > 0, "empty Lance table");
    Ok(bytes)
}

fn literal(id: &str) -> Result<String> {
    ensure!(
        !id.is_empty()
            && id.len() <= 160
            && id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_'),
        "unexpected index key"
    );
    Ok(format!("'{id}'"))
}
pub(super) fn predicate(column: &str, ids: impl IntoIterator<Item = String>) -> Result<String> {
    let keys = ids
        .into_iter()
        .map(|id| literal(&id))
        .collect::<Result<Vec<_>>>()?;
    ensure!(
        !keys.is_empty() && keys.len() <= MAX_CHANGES,
        "invalid delta size"
    );
    Ok(format!("{column} IN ({})", keys.join(",")))
}

pub(super) async fn plan(
    previous: &Path,
    path: &Path,
    snapshot: &Snapshot,
    rows: &Rows,
) -> Result<Option<Delta>> {
    // Scoped views, IM history and small tables use a clean physical generation.
    if rows.len() < 32
        || !snapshot.im_scopes.is_empty()
        || snapshot.objects().any(|o| o.message.is_some())
    {
        return Ok(None);
    }
    let db = lancedb::connect(previous.to_str().context("vector path")?)
        .execute()
        .await?;
    let table = db.open_table("chunks").execute().await?;
    if table.version().await? >= VERSION_LIMIT {
        return Ok(None);
    }
    let mut stream = table
        .query()
        .select(lancedb::query::Select::columns(&[
            "object_id",
            "source_id",
            "content_hash",
            "embedding_model",
        ]))
        .execute()
        .await?;
    let mut old = BTreeMap::new();
    let mut existing = BTreeSet::new();
    let mut sources = BTreeSet::new();
    while let Some(batch) = stream.try_next().await? {
        let ids = text_column(&batch, "object_id")?;
        let owners = text_column(&batch, "source_id")?;
        let keys = text_column(&batch, "content_hash")?;
        let models = text_column(&batch, "embedding_model")?;
        for (i, id) in ids.into_iter().enumerate() {
            ensure!(models[i] == snapshot.model, "incompatible model");
            sources.insert(owners[i].clone());
            existing.insert(keys[i].clone());
            ensure!(
                old.insert(id, (owners[i].clone(), keys[i].clone()))
                    .is_none(),
                "duplicate vector id"
            );
        }
    }
    let mut changed = Vec::new();
    let mut reuse = BTreeSet::new();
    let mut remove = Vec::new();
    let limit = (rows.len() / 4).min(MAX_CHANGES);
    for (object, (index, key)) in snapshot.objects().filter(|o| o.searchable()).zip(rows) {
        sources.remove(&object.source.source_id);
        if let Some((owner, hash)) = old.remove(&object.id) {
            if owner != object.source.source_id {
                return Ok(None);
            }
            if hash == *key {
                continue;
            }
            remove.push(object.id.clone());
        }
        if existing.contains(key) {
            reuse.insert(key.clone());
        }
        changed.push((*index, key.clone()));
        if changed.len() > limit {
            return Ok(None);
        }
    }
    // Never carry removed sources into a new generation.
    if !sources.is_empty() || remove.len() + old.len() > limit {
        return Ok(None);
    }
    remove.extend(old.into_keys());
    let stage = tempfile::Builder::new()
        .prefix(".vector-stage-")
        .tempdir_in(path.parent().context("generation path")?)?;
    let linked_bytes = fork(previous, stage.path())?;
    Ok(Some(Delta {
        stage,
        remove,
        rows: changed,
        reuse,
        total: rows.len(),
        linked_bytes,
    }))
}

impl Delta {
    pub async fn commit(self, path: &Path, batch: RecordBatch) -> Result<()> {
        {
            let db = lancedb::connect(self.stage.path().to_str().context("staging path")?)
                .execute()
                .await?;
            let table = db.open_table("chunks").execute().await?;
            if !self.remove.is_empty() {
                let filter = predicate("object_id", self.remove)?;
                table.delete(filter.as_str()).await?;
            }
            if batch.num_rows() > 0 {
                table.add(batch).execute().await?;
            }
            ensure!(
                table.count_rows(None).await? == self.total,
                "invalid delta cardinality"
            );
        }
        fs::rename(self.stage.path(), path)?;
        Ok(())
    }
}
