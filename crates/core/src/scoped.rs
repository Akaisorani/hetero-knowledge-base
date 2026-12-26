//! Local read views for native tools. The host owns grant selection and the
//! lifetime of the private temporary directory. A view cannot index sources.
use anyhow::{Context, Result, ensure};
use rusqlite::params;
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Component, Path, PathBuf},
};

use crate::{
    engines, facts,
    ingestion::{canonical, is_link, verify_file, verify_source_bytes},
    lexical,
    model::{Message, Snapshot, new_id},
    store::Workspace,
};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeReadGrant {
    pub source_id: String,
    /// None grants the entire source. Entries are namespaced im-preview selection IDs.
    pub conversation_ids: Option<Vec<String>>,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Origin {
    parent: PathBuf,
    generation: i64,
}

const ORIGIN: &str = ".scope-origin.json";

impl Origin {
    pub(crate) fn load(root: &Path) -> Result<Option<Self>> {
        let path = root.join(ORIGIN);
        match fs::symlink_metadata(&path) {
            Ok(meta) => {
                ensure!(
                    meta.is_file() && !is_link(&meta) && meta.len() <= 65536,
                    "invalid read-view origin"
                );
                Ok(Some(serde_json::from_slice(&fs::read(path)?)?))
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(e.into()),
        }
    }

    pub(crate) fn current(&self) -> Result<Workspace> {
        let parent = Workspace::open_parent(&self.parent)?;
        ensure!(
            parent.active()? == Some(self.generation),
            "read-view origin generation has changed"
        );
        Ok(parent)
    }

    pub(crate) fn model_directory(&self) -> Result<String> {
        Ok(self.current()?.catalog()?.query_row(
            "SELECT json_extract(snapshot,'$.local_model.directory') FROM knowledge_generations WHERE generation=?1",
            [self.generation], |row| row.get(0),
        )?)
    }

    pub(crate) fn verify(&self, source: &str, file: &str, version: i64, hash: &str, location:Option<&crate::model::VisualLocation>) -> Result<()> {
        let db = self.current()?.catalog()?;
        let (path, root): (String, String) = db.query_row(
            "SELECT f.path,s.root_uri FROM files f JOIN sources s USING(source_id)
             WHERE f.file_id=?1 AND s.source_id=?2 AND f.version=?3 AND f.content_hash=?4 AND s.enabled=1
             AND EXISTS(SELECT 1 FROM knowledge_state WHERE key='active_generation' AND CAST(value AS INTEGER)=?5)",
            params![file, source, version, hash, self.generation], |row| Ok((row.get(0)?,row.get(1)?)),
        )?;
        let path=Path::new(&path);
        let root=Path::new(&root);
        verify_source_bytes(path, hash, root)?;
        crate::media::verify_companion(path,root,location)
    }
}

type Scope = BTreeMap<String, Option<BTreeSet<String>>>;

fn scopes(
    grants: &[NativeReadGrant],
    roots: &BTreeMap<String, PathBuf>,
    snapshot: &Snapshot,
) -> Result<Scope> {
    let mut scope = Scope::new();
    for grant in grants {
        ensure!(
            roots.contains_key(&grant.source_id),
            "source grant is unavailable"
        );
        let conversations = if let Some(ids) = &grant.conversation_ids {
            let ids: BTreeSet<_> = ids.iter().cloned().collect();
            let known: BTreeSet<_> = snapshot
                .files
                .iter()
                .filter(|f| f.source_id == grant.source_id)
                .flat_map(|f| f.im_conversations.iter().cloned())
                .collect();
            ensure!(
                !ids.is_empty() && ids.is_subset(&known),
                "conversation grant is unavailable"
            );
            Some(ids)
        } else {
            None
        };
        ensure!(
            scope
                .insert(grant.source_id.clone(), conversations)
                .is_none(),
            "duplicate source grant"
        );
    }
    Ok(scope)
}

fn allowed(message: &Message, ids: &BTreeSet<String>) -> bool {
    message
        .details
        .logical_conversation_id
        .as_ref()
        .is_some_and(|id| ids.contains(id))
}

fn virtual_root(source: &str) -> PathBuf {
    Path::new("scoped-sources").join(source)
}

fn safe_id(value: &str) -> Result<()> {
    ensure!(
        matches!(
            Path::new(value).components().collect::<Vec<_>>().as_slice(),
            [Component::Normal(_)]
        ),
        "invalid workspace ID"
    );
    Ok(())
}

fn project(
    snapshot: &Snapshot,
    scope: &Scope,
    roots: &BTreeMap<String, PathBuf>,
) -> Result<Snapshot> {
    let mut output = Snapshot {
        model: snapshot.model.clone(),
        local_model: snapshot.local_model.clone(),
        ..Snapshot::empty()
    };
    let mut verified_exports = BTreeMap::new();
    let mut incomplete = snapshot.im_scopes.keys().cloned().collect::<BTreeSet<_>>();
    let mut attachment_owners = BTreeMap::<(String, PathBuf), bool>::new();
    for file in snapshot
        .files
        .iter()
        .filter(|f| scope.contains_key(&f.source_id))
    {
        safe_id(&file.source_id)?;
        safe_id(&file.id)?;
        let Some(ids) = &scope[&file.source_id] else {
            continue;
        };
        if file.im_conversations.is_empty() && file.objects.iter().all(|o| o.message.is_none()) {
            continue;
        }
        let valid = verify_file(file, &roots[&file.source_id]).is_ok();
        verified_exports.insert(&file.id, valid);
        if !valid {
            incomplete.insert(file.source_id.clone());
        }
        let directory = Path::new(&file.path)
            .parent()
            .context("invalid export path")?;
        for message in file.objects.iter().filter_map(|o| o.message.as_ref()) {
            for att in &message.details.attachments {
                if let Ok(path) = canonical(&directory.join(&att.export_relative_path)) {
                    let permitted = attachment_owners
                        .entry((file.source_id.clone(), path))
                        .or_insert(true);
                    *permitted &= allowed(message, ids);
                }
            }
        }
    }
    let mut retained_paths = BTreeMap::new();
    for file in snapshot
        .files
        .iter()
        .filter(|f| scope.contains_key(&f.source_id))
    {
        let mut filtered = file.clone();
        if let Some(ids) = &scope[&file.source_id] {
            let permit_attachment = file.im_conversations.is_empty()
                && !file.relative_path.to_ascii_lowercase().ends_with(".json")
                && !incomplete.contains(&file.source_id)
                && attachment_owners.get(&(file.source_id.clone(), PathBuf::from(&file.path)))
                    == Some(&true);
            if !permit_attachment {
                filtered
                    .objects
                    .retain(|o| o.message.as_ref().is_some_and(|m| allowed(m, ids)));
            }
        }
        if !filtered.objects.is_empty()
            && verified_exports
                .get(&file.id)
                .copied()
                .unwrap_or_else(|| verify_file(file, &roots[&file.source_id]).is_ok())
        {
            if filtered.objects.iter().any(|o| o.id == file.id) {
                retained_paths.insert(
                    (file.source_id.clone(), PathBuf::from(&file.path)),
                    file.id.clone(),
                );
            }
            output.files.push(filtered);
        }
    }
    for file in &mut output.files {
        let directory = PathBuf::from(&file.path);
        let directory = directory.parent().context("invalid export path")?;
        let old_title = Path::new(&file.path)
            .file_name()
            .and_then(|name| name.to_str());
        let path = virtual_root(&file.source_id)
            .join(&file.id)
            .to_string_lossy()
            .into_owned();
        for object in &mut file.objects {
            object.source.path.clone_from(&path);
            // Keep the language and indexed symbol trail usable for change
            // review without retaining the original basename in the title.
            if object.kind == "chunk"
                && let Some(name) = old_title
                && let Some(ext) = Path::new(name).extension().and_then(|s| s.to_str())
                && matches!(ext.to_ascii_lowercase().as_str(),
                    "c" | "cc" | "cpp" | "cxx" | "h" | "hpp" | "sql" | "spec" | "out" | "md" | "txt" | "diff" | "patch")
            {
                let trail = object.title.strip_prefix(name)
                    .filter(|s| s.starts_with(" › ")).unwrap_or("");
                object.title = format!("{}.{ext}{trail}", file.id);
            } else if Some(object.title.as_str()) == old_title || object.title == file.relative_path {
                object.title.clone_from(&file.id);
            }
            if let Some(message) = &mut object.message {
                message.details.attachments.retain_mut(|att| {
                    let Some(id) = canonical(&directory.join(&att.export_relative_path))
                        .ok()
                        .and_then(|p| retained_paths.get(&(file.source_id.clone(), p)))
                    else {
                        return false;
                    };
                    att.export_relative_path.clone_from(id);
                    true
                });
            }
        }
        file.path = path;
        file.relative_path.clone_from(&file.id);
        file.im_heads.clear();
        file.im_revisions.clear();
        file.im_conversations.clear();
    }
    // Preserve only published edges whose endpoints and evidence all survived.
    // In particular a mixed conversation export is never a traversable container.
    let object_ids: BTreeSet<_> = output.objects().map(|o| o.id.as_str()).collect();
    output.edges = snapshot
        .edges
        .iter()
        .filter(|e| {
            [e.from.as_str(), e.to.as_str(), e.evidence.as_str()]
                .into_iter()
                .all(|id| object_ids.contains(id))
        })
        .cloned()
        .collect();
    Ok(output)
}

/// Materialize the active generation into a new, application-private destination.
/// The caller must re-evaluate its grants before returning a result to a remote client.
pub async fn create_read_view(
    parent: &Path,
    dest: &Path,
    grants: &[NativeReadGrant],
) -> Result<i64> {
    create_read_view_with_claims(parent, dest, grants, false).await
}

pub async fn create_read_view_with_claims(
    parent: &Path,
    dest: &Path,
    grants: &[NativeReadGrant],
    include_claims: bool,
) -> Result<i64> {
    let parent = Workspace::open_parent(parent)?;
    let _lease = parent.reader()?;
    let generation = parent.active()?.context("no published generation")?;
    let absolute = std::path::absolute(dest)?;
    let base = canonical(
        absolute
            .parent()
            .context("read view needs a parent directory")?,
    )?;
    let dest = base.join(
        absolute
            .file_name()
            .context("read view needs a directory name")?,
    );
    ensure!(
        matches!(fs::symlink_metadata(&dest), Err(ref e) if e.kind()==std::io::ErrorKind::NotFound),
        "read view destination must be new"
    );
    let db = parent.catalog()?;
    let mut query =
        db.prepare("SELECT root_uri FROM sources WHERE kind IN ('filesystem','filesystem_file')")?;
    let mut protected = query
        .query_map([], |row| row.get::<_, String>(0))?
        .map(|s| s.map(PathBuf::from))
        .collect::<rusqlite::Result<Vec<_>>>()?;
    protected.push(parent.root.clone());
    ensure!(
        protected
            .iter()
            .all(|p| !dest.starts_with(p) && !p.starts_with(&dest)),
        "read view overlaps a workspace or source"
    );
    drop(query);
    drop(db);

    let roots = parent.roots()?;
    let snapshot = parent.snapshot(generation)?;
    let scope = scopes(grants, &roots, &snapshot)?;
    let visible = std::sync::Arc::new(project(&snapshot, &scope, &roots)?);
    let mut builder = tempfile::Builder::new();
    builder.prefix(".kb-scope-");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        builder.permissions(fs::Permissions::from_mode(0o700));
    }
    let stage = builder.tempdir_in(&base)?;
    let view = Workspace::open(stage.path(), None, true)?;
    let dir = view.generation_dir(generation);
    fs::create_dir_all(&dir)?;
    let metrics = engines::write_vectors(
        &dir.join("vectors"),
        &visible,
        Some(&parent.generation_dir(generation).join("vectors")),
    )
    .await?;
    ensure!(
        metrics.encoded == 0 && !metrics.previous_index_unavailable,
        "parent vector index needs repair"
    );
    fs::write(dir.join("vector-build.json"), serde_json::to_vec(&metrics)?)?;
    engines::write_graph(&dir.join("graph.lbdb"), &visible)?;
    lexical::build(&dir, &visible)?;
    facts::copy_read_view(
        &parent,
        &view,
        generation,
        &snapshot,
        &visible,
        include_claims,
    )?;
    let mut visible = std::sync::Arc::unwrap_or_clone(visible);
    if let Some(model) = &mut visible.local_model {
        model.directory.clear();
    }
    {
        let mut db = view.catalog()?;
        let tx = db.transaction()?;
        for id in scope.keys() {
            tx.execute("INSERT INTO sources(source_id,kind,root_uri,enabled) VALUES (?1,'filesystem',?2,1)", params![id,virtual_root(id).to_str().context("invalid source ID")?])?;
        }
        tx.execute(
            "INSERT INTO knowledge_generations VALUES (?1,'building',?2,NULL)",
            params![generation, serde_json::to_string(&visible)?],
        )?;
        for engine in ["lance", "ladybug"] {
            tx.execute("INSERT INTO index_jobs(job_id,object_id,target_engine,operation,version,state) VALUES (?1,?2,?3,'upsert',?4,'succeeded')", params![new_id("job"),format!("generation:{generation}"),engine,generation])?;
        }
        tx.commit()?;
    }
    view.publish(generation, &visible)?;
    let origin = Origin {
        parent: parent.root.clone(),
        generation,
    };
    fs::write(stage.path().join(ORIGIN), serde_json::to_vec(&origin)?)?;
    origin.current()?;
    // Claim the new output directory exclusively. Install the workspace marker
    // last so a concurrent reader can only open a fully published view.
    let mut directory = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        directory.mode(0o700);
    }
    directory.recursive(false).create(&dest)?;
    for entry in fs::read_dir(stage.path())? {
        let entry = entry?;
        if entry.file_name() != ".knowledge-workspace" {
            fs::rename(entry.path(), dest.join(entry.file_name()))?;
        }
    }
    fs::rename(
        stage.path().join(".knowledge-workspace"),
        dest.join(".knowledge-workspace"),
    )?;
    Ok(generation)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{SearchOptions, ingest, ingestion::ScanOptions, search, unified, workspace};
    use serde_json::json;

    #[tokio::test]
    async fn one_export_isolates_sql_vectors_paths_facts_and_citations_across_revocation()
    -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let root = tmp.path().join("private-host-directory");
        fs::create_dir(&root)?;
        let data = tmp.path().join("knowledge");
        let dest = tmp.path().join("view");
        let export = root.join("private-host-export.json");
        let attachment = |name: &str| json!({"attachment_id":name,"export_relative_path":name});
        let events = json!({"provider":"local","tenant_id":"x","account_id":"viewer","conversations":[
            {"conv_id":"team","title":"meeting","messages":[
                {"message_id":"one","role":"member","content":"PUBLIC decision","attachments":[attachment("unique.md"),attachment("shared.md")]},
                {"message_id":"two","role":"member","reply_to_id":"one","content":"public followup"}]},
            {"conv_id":"dm","title":"meeting","messages":[
                {"message_id":"one","role":"member","content":"SECRET-DM","attachments":[attachment("shared.md")]}]}
        ]});
        let bytes = serde_json::to_vec(&events)?;
        fs::write(&export, &bytes)?;
        for (name, body) in [
            ("unique.md", "EXCLUSIVE note"),
            ("shared.md", "SHARED-BODY"),
            ("outside.md", "UNCLAIMED"),
        ] {
            fs::write(root.join(name), body)?;
        }
        let ingest = ingest(&data, &root, ScanOptions::default()).await?;
        let gen_id = ingest.generation.unwrap();
        let batch = facts::prepare(&data, &root, 16)?;
        let drafts = batch
            .inputs
            .iter()
            .map(|i| {
                let entities = ["PUBLIC", "SECRET-DM"]
                    .into_iter()
                    .filter(|s| i.text.contains(s))
                    .map(|s| json!({"name":s,"kind":"marker","quote":s,"confidence":1}))
                    .collect::<Vec<_>>();
                serde_json::from_value(
                    json!({"object_id":i.object_id,"entities":entities,"relations":[]}),
                )
            })
            .collect::<serde_json::Result<Vec<_>>>()?;
        facts::publish(&data, &batch, "mock", &drafts)?;
        let scope = NativeReadGrant {
            source_id: ingest.source_id.clone(),
            conversation_ids: Some(vec![crate::model::id(
                "im-conversation",
                &["local", "x", "viewer", "team"],
            )]),
        };
        let original = Workspace::open_parent(&data)?.snapshot(gen_id)?;
        let private = original.objects().find(|o| o.text == "SECRET-DM").unwrap();
        let group = original
            .objects()
            .find(|o| o.text == "PUBLIC decision")
            .unwrap();
        let reply = original
            .objects()
            .find(|o| o.text == "public followup")
            .unwrap();
        let grant = std::slice::from_ref(&scope);
        let unknown = NativeReadGrant {
            source_id: scope.source_id.clone(),
            conversation_ids: Some(vec!["absent".into()]),
        };
        assert!(
            create_read_view(&data, &tmp.path().join("unknown"), &[unknown])
                .await
                .is_err()
        );
        assert!(
            create_read_view(&data, &root.join("nested"), grant)
                .await
                .is_err()
        );
        assert!(
            create_read_view(&data, &data.join("nested"), grant)
                .await
                .is_err()
        );
        assert_eq!(create_read_view(&data, &dest, grant).await?, gen_id);
        assert!(create_read_view(&data, &dest, grant).await.is_err());
        let ws = Workspace::open(&dest, None, false)?;
        let snapshot = ws.snapshot(gen_id)?;
        let visible: BTreeSet<_> = snapshot.objects().map(|o| o.id.as_str()).collect();
        assert!(
            visible.contains(group.id.as_str())
                && !visible.contains(private.id.as_str())
                && !visible.contains(group.source.file_id.as_str())
        );
        let raw = serde_json::to_string(&snapshot)?;
        for secret in [
            "private-host",
            "SECRET-DM",
            "SHARED-BODY",
            "UNCLAIMED",
            "shared.md",
            "im_revisions",
            "im_heads",
            "im_history",
        ] {
            assert!(
                !raw.contains(secret),
                "unexpected scoped metadata: {secret}"
            );
        }
        assert!(raw.contains("EXCLUSIVE"));
        let sql = unified::query(
            &dest,
            None,
            "SELECT COUNT(*) AS n FROM knowledge.messages",
            20_000,
        )
        .await?;
        assert_eq!(sql.rows, json!([{"n":2}]));
        let dir = ws.generation_dir(gen_id);
        let costs: engines::VectorBuild =
            serde_json::from_slice(&fs::read(dir.join("vector-build.json"))?)?;
        assert_eq!((costs.encoded, costs.reused), (0, 3));
        let found = search(
            &dest,
            "SECRET-DM",
            SearchOptions {
                top_k: 10,
                hops: 0,
                ..Default::default()
            },
        )
        .await?;
        assert_eq!(found.evidence.len(), 3);
        assert!(
            found
                .evidence
                .iter()
                .all(|e| visible.contains(e.object_id.as_str()))
        );
        assert!(lexical::search(&dir, "SECRET", 20, None)?.is_empty());
        let graph = engines::expand(
            &dir.join("graph.lbdb"),
            std::slice::from_ref(&reply.id),
            3,
            50,
            || Ok(5000),
        )?;
        assert!(
            graph
                .links
                .iter()
                .any(|l| l.related == group.id && l.relation == "REPLIES_TO")
        );
        assert!(graph.links.iter().any(|l| l.relation == "HAS_ATTACHMENT"));
        assert!(
            graph
                .links
                .iter()
                .all(|l| visible.contains(l.related.as_str())
                    && visible.contains(l.evidence.as_str()))
        );
        let proof = workspace::evidence(&dest, &group.id, Some(group.source.version))?;
        assert_eq!((proof.status, proof.generation), ("current", gen_id));
        assert_eq!(proof.source.unwrap().file_hash, group.source.file_hash);
        assert_eq!(
            workspace::evidence(&dest, &private.id, None)?.status,
            "missing"
        );
        let extracted = facts::read(&dest)?;
        assert_eq!(extracted.entities.len(), 1);
        assert_eq!(extracted.entities[0].name, "PUBLIC");
        assert!(
            !extracted.entities[0]
                .evidence
                .source
                .path
                .contains("private-host")
        );
        let empty = tmp.path().join("after-grant-removal");
        let full = tmp.path().join("explicit-entire-source");
        create_read_view(
            &data,
            &full,
            &[NativeReadGrant {
                source_id: scope.source_id.clone(),
                conversation_ids: None,
            }],
        )
        .await?;
        assert_eq!(
            workspace::evidence(&full, &private.id, None)?.status,
            "current"
        );
        create_read_view(&data, &empty, &[]).await?;
        assert_eq!(
            workspace::evidence(&empty, &group.id, None)?.status,
            "missing"
        );
        fs::write(&export, b"changed")?;
        assert_eq!(workspace::evidence(&dest, &group.id, None)?.status, "stale");
        assert!(facts::read(&dest)?.entities.is_empty());
        fs::write(&export, &bytes)?;
        workspace::change_source(&data, &ingest.source_id, Some(false)).await?;
        assert!(workspace::evidence(&dest, &group.id, None).is_err());
        assert!(
            create_read_view(&data, &tmp.path().join("revoked"), grant)
                .await
                .is_err()
        );
        Ok(())
    }
}
