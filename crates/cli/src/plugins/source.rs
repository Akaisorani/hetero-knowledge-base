use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};
use kb_engine_sdk::source::{self as sdk, Object, Operation, Output, Request, Response};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use super::{Home, Installed, component, distribution::hash, read_bounded};

#[derive(Deserialize, Serialize)]
struct Checkpoint {
    plugin: String,
    source: String,
    snapshot: String,
    binding: String,
    files: BTreeMap<String, Exported>,
}

#[derive(Deserialize, Serialize)]
struct Exported {
    object: Object,
    sha256: String,
}

fn save_checkpoint(stage: &Path, checkpoint: &Checkpoint) -> Result<()> {
    let mut file =
        tempfile::NamedTempFile::new_in(stage.parent().context("snapshot stage needs a parent")?)?;
    serde_json::to_writer(&mut file, checkpoint)?;
    file.as_file().sync_all()?;
    file.persist(stage.join(".heterokb-source.json"))?;
    Ok(())
}

struct Source<'a> {
    installed: &'a Installed,
    directory: PathBuf,
    name: &'a str,
    deadline: Instant,
}

fn valid_text(value: &str, limit: usize) -> bool {
    !value.is_empty() && value.len() <= limit && value.chars().all(|c| !c.is_control())
}

fn validate(object: &Object) -> Result<()> {
    ensure!(
        valid_text(&object.id, 256)
            && valid_text(&object.revision, 256)
            && valid_text(&object.title, 1024)
            && valid_text(&object.locator, 2048)
            && matches!(object.media_type.as_str(), "text/plain" | "text/markdown"),
        "invalid virtual source object or unsupported media type"
    );
    Ok(())
}

impl<'a> Source<'a> {
    fn new(home: &'a Home, plugin: &str, workspace: &Path, name: &'a str) -> Result<Self> {
        ensure!(component(name), "invalid virtual source name");
        let (installed, directory) = home.current(plugin, workspace)?;
        anyhow::ensure!(
            installed.model_auth_protocol.is_none(),
            "expected a source plugin"
        );
        Ok(Self {
            installed,
            directory,
            name,
            deadline: Instant::now() + Duration::from_secs(120),
        })
    }

    async fn call(&self, operation: Operation) -> Result<Output> {
        let request = serde_json::to_vec(&Request {
            version: sdk::VERSION,
            source: self.name.into(),
            operation,
        })?;
        let executable = self.directory.join(&self.installed.executable);
        let digest = self
            .installed
            .files
            .get(&self.installed.executable)
            .context("executable digest missing")?;
        let remaining = self.deadline.saturating_duration_since(Instant::now());
        ensure!(!remaining.is_zero(), "virtual source operation timed out");
        let bytes = tokio::time::timeout(
            Duration::from_secs(15).min(remaining),
            kb_core::plugin_process::exchange(
                &executable,
                &self.directory,
                &[],
                digest,
                &request,
                sdk::REQUEST_LIMIT,
                sdk::RESPONSE_LIMIT,
            ),
        )
        .await
        .context("source plugin timed out")??;
        let response: Response = serde_json::from_slice(&bytes)
            .map_err(|_| anyhow::anyhow!("invalid source plugin response"))?;
        ensure!(
            response.version == sdk::VERSION,
            "unsupported source response version"
        );
        Ok(response.result)
    }

    async fn enumerate(&self) -> Result<(String, BTreeMap<String, Object>)> {
        let mut pinned: Option<String> = None;
        let mut cursor = None;
        let mut cursors = BTreeSet::new();
        let mut objects = BTreeMap::new();
        for _ in 0..256 {
            let page = self
                .call(Operation::Enumerate {
                    snapshot: pinned.clone(),
                    cursor,
                    limit: sdk::PAGE_LIMIT,
                })
                .await?;
            let Output::Page {
                snapshot,
                next,
                objects: page,
            } = page
            else {
                bail!("source did not provide a consistent snapshot page");
            };
            ensure!(
                valid_text(&snapshot, 256)
                    && pinned.as_ref().is_none_or(|id| id == &snapshot)
                    && page.len() <= sdk::PAGE_LIMIT,
                "inconsistent virtual snapshot"
            );
            for object in page {
                validate(&object)?;
                ensure!(
                    objects.insert(object.id.clone(), object).is_none(),
                    "duplicate virtual object ID"
                );
            }
            ensure!(
                objects.len() <= 4096,
                "virtual snapshot exceeds object limit"
            );
            let Some(next) = next else {
                return Ok((snapshot, objects));
            };
            ensure!(
                valid_text(&next, 256) && cursors.insert(next.clone()),
                "invalid or repeating virtual source cursor"
            );
            pinned = Some(snapshot);
            cursor = Some(next);
        }
        bail!("virtual snapshot exceeds page limit")
    }

    async fn open(&self, id: &str, revision: &str) -> Result<(Object, String)> {
        ensure!(
            valid_text(id, 256) && valid_text(revision, 256),
            "invalid object ID or revision"
        );
        let result = self
            .call(Operation::Open {
                object_id: id.into(),
                revision: revision.into(),
            })
            .await?;
        match result {
            Output::Document { object, text } => {
                validate(&object)?;
                ensure!(
                    object.id == id && object.revision == revision && text.len() <= 1024 * 1024,
                    "source returned a different version or oversized text"
                );
                Ok((object, text))
            }
            Output::Missing => bail!("virtual source revision is unavailable"),
            _ => bail!("unexpected virtual source response"),
        }
    }
}

pub(super) async fn enumerate(
    home: &Home,
    id: &str,
    workspace: &Path,
    name: &str,
) -> Result<Value> {
    let source = Source::new(home, id, workspace, name)?;
    let (snapshot, objects) = source.enumerate().await?;
    Ok(json!({"snapshot":snapshot,"objects":objects.into_values().collect::<Vec<_>>()}))
}

pub(super) async fn open(
    home: &Home,
    id: &str,
    workspace: &Path,
    name: &str,
    object: &str,
    revision: &str,
) -> Result<Value> {
    let source = Source::new(home, id, workspace, name)?;
    let (object, text) = source.open(object, revision).await?;
    Ok(json!({"object":object,"text":text}))
}

pub(super) async fn changes(
    home: &Home,
    id: &str,
    workspace: &Path,
    name: &str,
    since: &str,
) -> Result<Value> {
    ensure!(valid_text(since, 256), "invalid virtual source checkpoint");
    let source = Source::new(home, id, workspace, name)?;
    let mut cursor = None;
    let mut snapshot = None;
    let mut cursors = BTreeSet::new();
    let mut touched = BTreeSet::new();
    let mut upserts = Vec::new();
    let mut removed = Vec::new();
    for _ in 0..256 {
        let response = source
            .call(Operation::Changes {
                since: since.into(),
                cursor,
                limit: sdk::PAGE_LIMIT,
            })
            .await?;
        let Output::ChangePage {
            snapshot: revision,
            next,
            upserts: added,
            removed: deleted,
        } = response
        else {
            return Ok(json!({"status":"snapshot_required"}));
        };
        ensure!(
            valid_text(&revision, 256)
                && snapshot.as_ref().is_none_or(|id| id == &revision)
                && added.len() + deleted.len() <= sdk::PAGE_LIMIT,
            "invalid change page"
        );
        for item in added {
            validate(&item)?;
            ensure!(touched.insert(item.id.clone()), "duplicate change object");
            upserts.push(item);
        }
        for item in deleted {
            ensure!(
                valid_text(&item, 256) && touched.insert(item.clone()),
                "invalid removed object"
            );
            removed.push(item);
        }
        ensure!(touched.len() <= 4096, "virtual changes exceed object limit");
        let Some(next) = next else {
            return Ok(
                json!({"status":"ok","snapshot":revision,"upserts":upserts,"removed":removed}),
            );
        };
        ensure!(
            valid_text(&next, 256) && cursors.insert(next.clone()),
            "invalid or repeating change cursor"
        );
        snapshot = Some(revision);
        cursor = Some(next);
    }
    bail!("virtual changes exceed page limit")
}

pub(super) async fn snapshot(
    home: &Home,
    id: &str,
    workspace: &Path,
    name: &str,
    output: &Path,
) -> Result<Value> {
    let source = Source::new(home, id, workspace, name)?;
    let (snapshot, objects) = source.enumerate().await?;
    let file_name = output
        .file_name()
        .context("snapshot needs a destination name")?;
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let parent = fs::canonicalize(parent)?;
    let output = parent.join(file_name);
    let workspace = fs::canonicalize(workspace)?;
    ensure!(
        !output.try_exists()?
            && !output.starts_with(&workspace)
            && !workspace.starts_with(&output)
            && !output.starts_with(&source.directory),
        "choose a new snapshot folder outside the workspace and plugin package"
    );
    let key = hash(&serde_json::to_vec(&output)?);
    let stage = parent.join(format!(".kb-source-{}.partial", &key[..24]));
    let binding = hash(&serde_json::to_vec(&(
        workspace,
        &source.installed.source.sha256,
        id,
        name,
        &snapshot,
    ))?);
    let mut checkpoint = if stage.try_exists()? {
        let metadata = fs::symlink_metadata(&stage)?;
        ensure!(
            metadata.is_dir() && !kb_core::ingestion::is_link(&metadata),
            "invalid snapshot stage"
        );
        let saved: Checkpoint = serde_json::from_slice(&read_bounded(
            &stage.join(".heterokb-source.json"),
            20 * 1024 * 1024,
        )?)?;
        ensure!(
            saved.binding == binding
                && saved.plugin == id
                && saved.source == name
                && saved.snapshot == snapshot,
            "partial export belongs to a different plugin, workspace or source snapshot; choose a new destination"
        );
        saved
    } else {
        let temporary = tempfile::Builder::new()
            .prefix(".kb-stage-")
            .tempdir_in(&parent)?;
        let checkpoint = Checkpoint {
            plugin: id.into(),
            source: name.into(),
            snapshot,
            binding,
            files: BTreeMap::new(),
        };
        save_checkpoint(temporary.path(), &checkpoint)?;
        fs::rename(temporary.path(), &stage)?;
        checkpoint
    };
    let mut size = 0;
    let count = objects.len();
    for (i, (id, expected)) in objects.into_iter().enumerate() {
        let kind = if expected.media_type == "text/markdown" {
            "md"
        } else {
            "txt"
        };
        let name = format!("{}.{kind}", hash(id.as_bytes()));
        let path = stage.join(&name);
        if let Some(entry) = checkpoint.files.get(&name) {
            let bytes = read_bounded(&path, 1024 * 1024)?;
            ensure!(
                entry.object == expected && hash(&bytes) == entry.sha256,
                "partial snapshot checksum or metadata mismatch"
            );
            size += bytes.len();
        } else {
            let (object, text) = source.open(&id, &expected.revision).await?;
            ensure!(
                object == expected,
                "object metadata changed during snapshot"
            );
            size += text.len();
            let mut payload = tempfile::NamedTempFile::new_in(&parent)?;
            std::io::Write::write_all(&mut payload, text.as_bytes())?;
            payload.as_file().sync_all()?;
            payload.persist(path)?;
            checkpoint.files.insert(
                name,
                Exported {
                    object,
                    sha256: hash(text.as_bytes()),
                },
            );
        }
        ensure!(
            size <= 64 * 1024 * 1024,
            "virtual snapshot exceeds text budget"
        );
        if (i + 1).is_multiple_of(8) {
            save_checkpoint(&stage, &checkpoint)?;
        }
    }
    ensure!(
        checkpoint.files.len() == count,
        "partial snapshot contains unexpected objects"
    );
    let expected_names = checkpoint
        .files
        .keys()
        .map(String::as_str)
        .collect::<BTreeSet<_>>();
    for entry in fs::read_dir(&stage)? {
        let entry = entry?;
        let name = entry.file_name();
        ensure!(
            name.to_str()
                .is_some_and(|n| n == ".heterokb-source.json" || expected_names.contains(n)),
            "partial snapshot contains unexpected files"
        );
    }
    save_checkpoint(&stage, &checkpoint)?;
    ensure!(
        !output.exists(),
        "snapshot destination was created during export"
    );
    fs::rename(stage, output)?;
    Ok(serde_json::to_value(checkpoint)?)
}
