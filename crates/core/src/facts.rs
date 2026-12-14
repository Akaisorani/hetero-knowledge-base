//! Evidence-backed extraction results for a published knowledge generation.
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};

use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags, params};
use serde::{Deserialize, Serialize};

use crate::{
    ingestion::{canonical, is_link, verify_file},
    model::{Object, Snapshot, SourceRef, hash, id},
    store::Workspace,
};

const MAX_BATCH_BYTES: usize = 32 * 1024;
const MAX_STORE_BYTES: i64 = 32 * 1024 * 1024;
const MAX_STORE_ROWS: i64 = 100_000;

#[derive(Debug, Serialize)]
pub struct FactInput {
    pub object_id: String,
    pub text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message_date: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speaker: Option<String>,
}

impl From<&Object> for FactInput {
    fn from(object: &Object) -> Self {
        let message = object.message.as_ref();
        Self {
            object_id: object.id.clone(),
            text: object.text.clone(),
            message_date: message
                .and_then(crate::proactive::message_date)
                .map(|day| day.to_string()),
            speaker: message.map(|item| {
                item.details
                    .author_id
                    .as_ref()
                    .unwrap_or(&item.role)
                    .clone()
            }),
        }
    }
}

#[derive(Debug)]
pub struct ExtractionBatch {
    workspace: PathBuf,
    source_id: String,
    source_root: PathBuf,
    proactive: bool,
    pub generation: i64,
    pub inputs: Vec<FactInput>,
    pub remaining: usize,
}

impl ExtractionBatch {
    /// Preserve the exact prepared inputs and authorization when publishing in
    /// smaller model requests. A retry can select the still-pending objects.
    pub fn into_batches(self, size: std::num::NonZeroUsize) -> Vec<Self> {
        let mut pending = self.inputs.into_iter();
        let mut batches = Vec::new();
        while pending.len() > 0 {
            let inputs = pending.by_ref().take(size.get()).collect();
            batches.push(Self {
                workspace: self.workspace.clone(),
                source_id: self.source_id.clone(),
                source_root: self.source_root.clone(),
                proactive: self.proactive,
                generation: self.generation,
                inputs,
                remaining: self.remaining + pending.len(),
            });
        }
        batches
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ObjectDraft {
    pub object_id: String,
    pub entities: Vec<EntityDraft>,
    pub relations: Vec<RelationDraft>,
    #[serde(default)]
    pub claims: Vec<crate::proactive::ClaimDraft>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EntityDraft {
    pub name: String,
    pub kind: String,
    pub quote: String,
    pub confidence: f64,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RelationDraft {
    pub subject: String,
    pub predicate: String,
    pub object: String,
    pub quote: String,
    pub confidence: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FactEvidence {
    pub evidence_id: String,
    pub source: SourceRef,
    pub quote: String,
    /// UTF-8 byte offsets within the cited object's text.
    pub quote_start: usize,
    pub quote_end: usize,
    pub confidence: f64,
    pub model: String,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct EntityFact {
    pub entity_id: String,
    pub name: String,
    pub kind: String,
    pub evidence: FactEvidence,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct RelationFact {
    pub subject_id: String,
    pub predicate: String,
    pub object_id: String,
    pub evidence: FactEvidence,
}

#[derive(Debug, Default, Serialize, Deserialize)]
struct ObjectFacts {
    entities: Vec<EntityFact>,
    relations: Vec<RelationFact>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    claims: Option<Vec<crate::proactive::Claim>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    claim_schema: Option<i64>,
}

const CLAIM_SCHEMA: i64 = 2;

#[derive(Debug, Serialize)]
pub struct PublishedFacts {
    pub generation: i64,
    pub entities: Vec<EntityFact>,
    pub relations: Vec<RelationFact>,
}

#[derive(Debug, Default, Serialize)]
pub struct PublishReport {
    pub generation: i64,
    pub objects: usize,
    pub entities: usize,
    pub relations: usize,
    pub claims: usize,
}

fn store_path(workspace: &Workspace, generation: i64) -> Result<PathBuf> {
    let directory = workspace.generation_dir(generation);
    ensure!(
        canonical(&directory)? == directory,
        "invalid facts directory"
    );
    let path = directory.join("facts.db");
    for name in [
        "facts.db",
        "facts.db-journal",
        "facts.db-wal",
        "facts.db-shm",
    ] {
        match fs::symlink_metadata(directory.join(name)) {
            Ok(metadata) => ensure!(
                metadata.is_file() && !is_link(&metadata),
                "invalid facts file"
            ),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(e.into()),
        }
    }
    Ok(path)
}

pub(crate) fn read_store(workspace: &Workspace, generation: i64) -> Result<Option<Connection>> {
    if !workspace.generation_dir(generation).try_exists()? {
        return Ok(None);
    }
    let path = store_path(workspace, generation)?;
    if !path.try_exists()? {
        return Ok(None);
    }
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    // During first publication the file can be visible before schema creation commits.
    let ready = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='extractions')",
        [],
        |row| row.get::<_, bool>(0),
    )?;
    Ok(ready.then_some(db))
}

pub(crate) fn write_store(workspace: &Workspace, generation: i64) -> Result<Connection> {
    let db = Connection::open(store_path(workspace, generation)?)?;
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS extractions (
        object_id TEXT PRIMARY KEY, file_id TEXT NOT NULL, revision TEXT NOT NULL,
        fact_count INTEGER NOT NULL, payload BLOB NOT NULL
    ); CREATE INDEX IF NOT EXISTS extractions_by_file ON extractions(file_id) WHERE fact_count>0;
    CREATE TABLE IF NOT EXISTS proactive_view (singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL)",
    )?;
    Ok(db)
}

fn index_schema(tx: &rusqlite::Transaction<'_>) -> Result<()> {
    if indexed(tx)? {
        return Ok(());
    }
    tx.execute_batch(
        "CREATE TABLE fact_keys(kind INTEGER,key TEXT,object_id TEXT,
                       PRIMARY KEY(kind,key,object_id)) WITHOUT ROWID",
    )?;
    let mut statement =
        tx.prepare("SELECT object_id,payload FROM extractions WHERE fact_count>0")?;
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        index_object(
            tx,
            row.get_ref(0)?.as_str()?,
            &serde_json::from_slice(row.get_ref(1)?.as_blob()?)?,
        )?;
    }
    Ok(())
}

fn indexed(db: &Connection) -> Result<bool> {
    Ok(db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='fact_keys')",
        [],
        |r| r.get(0),
    )?)
}

fn index_object(tx: &rusqlite::Transaction<'_>, object: &str, facts: &ObjectFacts) -> Result<()> {
    let mut insert = tx.prepare_cached("INSERT OR IGNORE INTO fact_keys VALUES (?1,?2,?3)")?;
    for entity in &facts.entities {
        let phrase = crate::lexical::index_terms(&entity.name);
        if let Some(first) = phrase.split_whitespace().next() {
            insert.execute(params![0, first, object])?;
        }
    }
    for relation in &facts.relations {
        insert.execute(params![1, relation.subject_id, object])?;
        insert.execute(params![2, relation.object_id, object])?;
    }
    Ok(())
}

pub(crate) fn retrieval_facts(
    workspace: &Workspace,
    generation: i64,
    query: &str,
    source: Option<&str>,
) -> Result<PublishedFacts> {
    let mut result = PublishedFacts {
        generation,
        entities: vec![],
        relations: vec![],
    };
    let Some(db) = read_store(workspace, generation)? else {
        return Ok(result);
    };
    if !indexed(&db)? {
        return read_generation(workspace, generation);
    }
    let mut terms = Vec::new();
    crate::lexical::tokenize(query, |term| terms.push(term.to_owned()));
    let phrase = format!(" {} ", terms.join(" "));
    let mut seeds = BTreeSet::new();
    let mut seen = BTreeSet::new();
    let mut select = db.prepare("SELECT k.object_id,e.payload FROM fact_keys k JOIN extractions e USING(object_id)
        WHERE k.kind=?1 AND k.key=?2
        AND (?3 IS NULL OR json_extract(CAST(e.payload AS TEXT),'$.entities[0].evidence.source.source_id')=?3)
        ORDER BY k.object_id LIMIT 48")?;
    let mut load = |kind, key: &str| -> Result<Vec<ObjectFacts>> {
        let mut matches = select.query(params![kind, key, source])?;
        let mut output = Vec::new();
        while let Some(row) = matches.next()? {
            if seen.insert(row.get::<_, String>(0)?) {
                output.push(serde_json::from_slice(row.get_ref(1)?.as_blob()?)?);
            }
        }
        Ok(output)
    };
    for term in terms.iter().collect::<BTreeSet<_>>().into_iter().take(48) {
        for facts in load(0, term)? {
            for entity in &facts.entities {
                let name = crate::lexical::index_terms(&entity.name);
                if !name.is_empty() && phrase.contains(&format!(" {} ", name.trim())) {
                    seeds.insert(entity.entity_id.clone());
                }
            }
            result.entities.extend(facts.entities);
            result.relations.extend(facts.relations);
        }
    }
    for seed in seeds.iter().take(12) {
        for kind in [1, 2] {
            for facts in load(kind, seed)? {
                result.entities.extend(facts.entities);
                result.relations.extend(facts.relations);
            }
        }
    }
    let mut second = BTreeMap::<String, f64>::new();
    for edge in &result.relations {
        if edge.evidence.confidence < 0.5 {
            continue;
        }
        for (start, end, factor) in [
            (&edge.subject_id, &edge.object_id, 1.0),
            (&edge.object_id, &edge.subject_id, 0.7),
        ] {
            if seeds.contains(start) && !seeds.contains(end) {
                let weight = edge.evidence.confidence * factor;
                let best = second.entry(end.clone()).or_default();
                *best = best.max(weight);
            }
        }
    }
    let mut second: Vec<_> = second.into_iter().collect();
    second.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    for (seed, _) in second.iter().take(24) {
        for kind in [1, 2] {
            for facts in load(kind, seed)? {
                result.entities.extend(facts.entities);
                result.relations.extend(facts.relations);
            }
        }
    }
    Ok(result)
}

/// Preserve an unreadable derived index during an explicit repair. Permission
/// errors and other I/O failures still abort publication.
fn preserve_if_corrupt(workspace: &Workspace, generation: i64) -> Result<bool> {
    let directory = workspace.generation_dir(generation);
    if !directory.try_exists()? {
        return Ok(false);
    }
    let path = store_path(workspace, generation)?;
    if !path.try_exists()? {
        return Ok(false);
    }
    let check = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .and_then(|db| db.query_row("PRAGMA quick_check(1)", [], |row| row.get::<_, String>(0)));
    match check {
        Ok(message) if message == "ok" => return Ok(false),
        Ok(_) => {}
        Err(error)
            if matches!(
                error.sqlite_error_code(),
                Some(rusqlite::ErrorCode::DatabaseCorrupt | rusqlite::ErrorCode::NotADatabase)
            ) => {}
        Err(error) => return Err(error.into()),
    }
    let backup_name = format!("facts-recovery-g{generation}-{}", uuid::Uuid::new_v4());
    let backup = workspace.root.join(&backup_name);
    fs::create_dir(&backup)?;
    for name in [
        "facts.db",
        "facts.db-journal",
        "facts.db-wal",
        "facts.db-shm",
    ] {
        let source = directory.join(name);
        if source.try_exists()? {
            let mut input = fs::File::open(source)?;
            let mut output = fs::File::create_new(backup.join(name))?;
            std::io::copy(&mut input, &mut output)?;
            output.sync_all()?;
        }
    }
    eprintln!(
        "Corrupt extraction index preserved in workspace/{backup_name}; run extraction again for the repaired generation."
    );
    Ok(true)
}

/// Select whole pending chunks from this registered root. No provider call or
/// writer lock is needed while the caller obtains extraction proposals.
pub fn prepare(data: &Path, root: &Path, limit: usize) -> Result<ExtractionBatch> {
    prepare_version(data, root, limit, false)
}

pub fn prepare_proactive(data: &Path, root: &Path, limit: usize) -> Result<ExtractionBatch> {
    prepare_version(data, root, limit, true)
}

fn prepare_version(
    data: &Path,
    root: &Path,
    limit: usize,
    proactive: bool,
) -> Result<ExtractionBatch> {
    ensure!((1..=32).contains(&limit), "extraction limit must be 1..32");
    let workspace = Workspace::open(data, None, false)?;
    let _reader = workspace.reader()?;
    let generation = workspace
        .active()?
        .context("no published generation; ingest first")?;
    let source_root = canonical(root)?;
    let source_id = workspace
        .roots()?
        .into_iter()
        .find_map(|(id, path)| (path == source_root).then_some(id))
        .context("extraction requires an enabled, indexed source root")?;
    let mut done = BTreeMap::new();
    if let Some(db) = read_store(&workspace, generation)? {
        done = db
            .prepare("SELECT object_id, coalesce(json_extract(CAST(payload AS TEXT),'$.claim_schema'),
                     CASE WHEN json_type(CAST(payload AS TEXT),'$.claims') IS NULL THEN 0 ELSE 1 END) FROM extractions")?
            .query_map([], |row| Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)?)))?
            .collect::<rusqlite::Result<_>>()?;
    }
    let mut inputs = Vec::new();
    let mut bytes = 0;
    let mut remaining = 0;
    for file in workspace
        .snapshot(generation)?
        .files
        .into_iter()
        .filter(|f| f.source_id == source_id)
    {
        let mut checked = false;
        for object in file.objects.iter().filter(|o| {
            o.searchable()
                && !matches!(o.source.visual,Some(crate::model::VisualLocation::Transcript {..}))
                && done.get(&o.id).is_none_or(|version| {
                    proactive
                        && (*version == 0
                            || *version < CLAIM_SCHEMA && crate::personal::needs_new_claim_types(o))
                })
        }) {
            ensure!(
                object.text.len() <= MAX_BATCH_BYTES,
                "indexed object exceeds extraction request budget"
            );
            if inputs.len() == limit || bytes + object.text.len() > MAX_BATCH_BYTES {
                remaining += 1;
                continue;
            }
            if !checked {
                verify_file(&file, &source_root)
                    .context("source changed; rescan before extraction")?;
                checked = true;
            }
            bytes += object.text.len();
            inputs.push(FactInput::from(object));
        }
    }
    Ok(ExtractionBatch {
        workspace: workspace.root,
        source_root,
        source_id,
        proactive,
        generation,
        inputs,
        remaining,
    })
}

/// Reopen the selected host-model inputs from one current registered source.
pub fn prepare_selected(data: &Path, refs: &BTreeMap<String, i64>) -> Result<ExtractionBatch> {
    ensure!((1..=8).contains(&refs.len()), "select 1..8 current objects");
    let workspace = Workspace::open(data, None, false)?;
    let _reader = workspace.reader()?;
    let generation = workspace.active()?.context("no published generation")?;
    let roots = workspace.roots()?;
    let snapshot = workspace.snapshot(generation)?;
    let mut inputs = Vec::new();
    let mut source_id = None;
    let mut bytes = 0;
    for file in &snapshot.files {
        let Some(root) = roots.get(&file.source_id) else {
            continue;
        };
        let mut checked = false;
        for object in &file.objects {
            let Some(version) = refs.get(&object.id) else {
                continue;
            };
            ensure!(
                object.searchable() && *version == object.source.version,
                "selected object version is stale"
            );
            ensure!(!matches!(object.source.visual,Some(crate::model::VisualLocation::Transcript {..})),
                "automatic speech transcription requires original audio review before recording a fact");
            ensure!(
                source_id.is_none_or(|source| source == &file.source_id),
                "select objects from one source"
            );
            source_id = Some(&file.source_id);
            if !checked {
                verify_file(file, root).context("selected source changed")?;
                checked = true;
            }
            bytes += object.text.len();
            ensure!(
                bytes <= MAX_BATCH_BYTES,
                "selected objects exceed extraction request budget"
            );
            inputs.push(FactInput::from(object));
        }
    }
    ensure!(inputs.len() == refs.len(), "selected object unavailable");
    let source_id = source_id.context("selected source unavailable")?;
    Ok(ExtractionBatch {
        workspace: workspace.root,
        source_id: source_id.clone(),
        source_root: roots[source_id].clone(),
        proactive: false,
        generation,
        inputs,
        remaining: 0,
    })
}

fn label(value: &str) -> Result<()> {
    ensure!(
        !value.is_empty()
            && value.len() <= 128
            && value.trim() == value
            && !value.chars().any(char::is_control),
        "fact label must contain 1..128 bytes without surrounding whitespace or control characters"
    );
    Ok(())
}

pub(crate) fn evidence(
    object: &Object,
    model: &str,
    quote: &str,
    confidence: f64,
) -> Result<FactEvidence> {
    ensure!(
        !quote.trim().is_empty() && quote.len() <= 512,
        "fact evidence quote must be 1..512 bytes"
    );
    ensure!(
        (0.0..=1.0).contains(&confidence),
        "fact confidence must be 0..1"
    );
    let start = object
        .text
        .find(quote)
        .context("fact quote is absent from its source object")?;
    Ok(FactEvidence {
        evidence_id: object.id.clone(),
        source: object.source.clone(),
        model: model.into(),
        quote: quote.into(),
        quote_start: start,
        quote_end: start + quote.len(),
        confidence,
    })
}

fn validate(
    object: &Object,
    draft: &ObjectDraft,
    model: &str,
    proactive: bool,
) -> Result<ObjectFacts> {
    ensure!(
        draft.entities.len() <= 32 && draft.relations.len() <= 32,
        "object exceeds entity/relation budget"
    );
    let mut names = BTreeMap::new();
    let mut mentions = BTreeSet::new();
    let mut links = BTreeSet::new();
    let mut facts = ObjectFacts::default();
    for entity in &draft.entities {
        label(&entity.name)?;
        label(&entity.kind)?;
        ensure!(
            entity.quote.contains(&entity.name),
            "entity quote must contain its name"
        );
        let evidence = evidence(object, model, &entity.quote, entity.confidence)?;
        let entity_id = id("entity", &[&entity.kind, &entity.name]);
        ensure!(
            names
                .insert(&entity.name, entity_id.clone())
                .is_none_or(|old| old == entity_id),
            "ambiguous entity name in source object"
        );
        if mentions.insert((entity_id.clone(), evidence.quote_start, evidence.quote_end)) {
            facts.entities.push(EntityFact {
                entity_id,
                name: entity.name.clone(),
                kind: entity.kind.clone(),
                evidence,
            });
        }
    }
    for relation in &draft.relations {
        label(&relation.predicate)?;
        let subject_id = names
            .get(&relation.subject)
            .context("undeclared relation subject")?;
        let object_id = names
            .get(&relation.object)
            .context("undeclared relation object")?;
        ensure!(
            subject_id != object_id,
            "relation requires distinct endpoints"
        );
        ensure!(
            relation.quote.contains(&relation.subject) && relation.quote.contains(&relation.object),
            "relation quote must contain both endpoint names"
        );
        let evidence = evidence(object, model, &relation.quote, relation.confidence)?;
        if links.insert((
            subject_id,
            &relation.predicate,
            object_id,
            evidence.quote_start,
            evidence.quote_end,
        )) {
            facts.relations.push(RelationFact {
                subject_id: subject_id.clone(),
                predicate: relation.predicate.clone(),
                object_id: object_id.clone(),
                evidence,
            });
        }
    }
    ensure!(
        draft.claims.len() <= 8,
        "object exceeds temporal claim budget"
    );
    if proactive || !draft.claims.is_empty() {
        facts.claim_schema = proactive.then_some(CLAIM_SCHEMA);
        facts.claims = Some(
            draft
                .claims
                .iter()
                .filter_map(|claim| crate::proactive::validate(object, model, claim).ok())
                .collect(),
        );
    }
    Ok(facts)
}

fn revision(object: &Object) -> Result<String> {
    Ok(hash(&serde_json::to_vec(&(&object.source, &object.text))?))
}

/// Commit one validated object set. A retry/concurrent publisher preserves
/// the first published result for each object, including empty extractions.
pub fn publish(
    data: &Path,
    batch: &ExtractionBatch,
    model: &str,
    drafts: &[ObjectDraft],
) -> Result<PublishReport> {
    label(model)?;
    let workspace = Workspace::open(data, None, false)?;
    let _reader = workspace.reader()?;
    ensure!(
        batch.workspace == workspace.root && workspace.active()? == Some(batch.generation),
        "extraction generation changed; prepare a new batch"
    );
    ensure!(
        workspace.roots()?.get(&batch.source_id) == Some(&batch.source_root),
        "extraction source is no longer enabled"
    );
    let inputs = batch
        .inputs
        .iter()
        .map(|input| (input.object_id.as_str(), &input.text))
        .collect::<BTreeMap<_, _>>();
    let drafts_by_id = drafts
        .iter()
        .map(|draft| (draft.object_id.as_str(), draft))
        .collect::<BTreeMap<_, _>>();
    ensure!(
        inputs.len() <= 32
            && inputs.len() == batch.inputs.len()
            && drafts_by_id.len() == drafts.len()
            && inputs.keys().eq(drafts_by_id.keys()),
        "provide exactly one extraction for every selected object"
    );
    let snapshot = workspace.snapshot(batch.generation)?;
    let mut report = PublishReport {
        generation: batch.generation,
        ..Default::default()
    };
    if inputs.is_empty() {
        return Ok(report);
    }
    let mut staged = Vec::with_capacity(inputs.len());
    for file in snapshot
        .files
        .iter()
        .filter(|f| f.source_id == batch.source_id)
    {
        let mut checked = false;
        for object in &file.objects {
            let Some(input) = inputs.get(object.id.as_str()) else {
                continue;
            };
            ensure!(
                object.searchable() && **input == object.text,
                "extraction input differs from indexed object"
            );
            if !checked {
                verify_file(file, &batch.source_root)
                    .context("source changed during extraction; rescan first")?;
                checked = true;
            }
            let facts = validate(
                object,
                drafts_by_id[object.id.as_str()],
                model,
                batch.proactive,
            )?;
            staged.push((object, &file.id, revision(object)?, facts));
        }
    }
    ensure!(
        staged.len() == inputs.len(),
        "extraction input is outside the selected source"
    );
    // Hashing original files and validating model output can take much longer
    // than publication. Keep both operations outside the indexing writer lock.
    let _writer = workspace.lock()?;
    ensure!(
        workspace.active()? == Some(batch.generation),
        "extraction generation changed; prepare a new batch"
    );
    ensure!(
        workspace.roots()?.get(&batch.source_id) == Some(&batch.source_root),
        "extraction source is no longer enabled"
    );
    let mut db = write_store(&workspace, batch.generation)?;
    let tx = db.transaction()?;
    index_schema(&tx)?;
    for (object, file, revision, facts) in staged {
        let claims = facts.claims.as_ref().map_or(0, Vec::len);
        let previous: Option<Vec<u8>> = if facts.claims.is_some() {
            rusqlite::OptionalExtension::optional(tx.query_row(
                "SELECT payload FROM extractions WHERE object_id=?1 AND
                 (json_type(CAST(payload AS TEXT),'$.claims') IS NULL OR
                  coalesce(json_extract(CAST(payload AS TEXT),'$.claim_schema'), 0) < ?2)",
                params![object.id, facts.claim_schema.unwrap_or(0)],
                |row| row.get(0),
            ))?
        } else {
            None
        };
        if let Some(previous) = previous {
            let mut old: ObjectFacts = serde_json::from_slice(&previous)?;
            let mut existing = old.claims.take().unwrap_or_default();
            let mut ids: BTreeSet<_> = existing.iter().map(|claim| claim.id.clone()).collect();
            let previous_count = existing.len();
            existing.extend(
                facts
                    .claims
                    .into_iter()
                    .flatten()
                    .filter(|claim| ids.insert(claim.id.clone()))
                    .take(8usize.saturating_sub(previous_count)),
            );
            report.claims += existing.len() - previous_count;
            let total = old.entities.len() + old.relations.len() + existing.len();
            old.claims = Some(existing);
            old.claim_schema = facts.claim_schema;
            tx.execute(
                "UPDATE extractions SET payload=?2,fact_count=?3 WHERE object_id=?1",
                params![object.id, serde_json::to_vec(&old)?, i64::try_from(total)?],
            )?;
            report.objects += 1;
            continue;
        }
        let inserted = tx.execute(
                "INSERT INTO extractions(object_id,file_id,revision,fact_count,payload) VALUES (?1,?2,?3,?4,?5)
                 ON CONFLICT(object_id) DO NOTHING",
                params![object.id, file, revision, i64::try_from(facts.entities.len()+facts.relations.len()+claims)?, serde_json::to_vec(&facts)?],
            )?;
        if inserted == 1 {
            index_object(&tx, &object.id, &facts)?;
            report.objects += 1;
            report.entities += facts.entities.len();
            report.relations += facts.relations.len();
            report.claims += claims;
        }
    }
    let (rows, bytes): (i64, i64) = tx.query_row(
        "SELECT coalesce(sum(fact_count),0), coalesce(sum(length(payload)),0) FROM extractions",
        [],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    ensure!(
        rows <= MAX_STORE_ROWS && bytes <= MAX_STORE_BYTES,
        "generation exceeds facts storage budget"
    );
    if report.claims > 0 {
        tx.execute("DELETE FROM proactive_view", [])?;
    }
    tx.commit()?;
    Ok(report)
}

pub fn read(data: &Path) -> Result<PublishedFacts> {
    let workspace = Workspace::open(data, None, false)?;
    let _reader = workspace.reader()?;
    let generation = workspace
        .active()?
        .context("no published generation; ingest first")?;
    read_generation(&workspace, generation)
}

/// Caller holds the workspace reader lease for this generation.
pub(crate) fn read_generation(workspace: &Workspace, generation: i64) -> Result<PublishedFacts> {
    let mut result = PublishedFacts {
        generation,
        entities: vec![],
        relations: vec![],
    };
    let Some(db) = read_store(workspace, generation)? else {
        return Ok(result);
    };
    let roots = workspace.roots()?;
    let snapshot = workspace.snapshot(generation)?;
    let files = snapshot
        .files
        .iter()
        .map(|f| (f.id.as_str(), f))
        .collect::<BTreeMap<_, _>>();
    let mut verified = BTreeMap::new();
    let mut statement = db.prepare(
        "SELECT file_id,payload FROM extractions WHERE fact_count > 0 ORDER BY object_id",
    )?;
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        let file_id: String = row.get(0)?;
        let Some(file) = files.get(file_id.as_str()) else {
            continue;
        };
        if !*verified.entry(file_id).or_insert_with(|| {
            roots
                .get(&file.source_id)
                .is_some_and(|root| workspace.verify_file(file, root).is_ok())
        }) {
            continue;
        }
        let facts: ObjectFacts = serde_json::from_slice(row.get_ref(1)?.as_blob()?)?;
        result.entities.extend(facts.entities);
        result.relations.extend(facts.relations);
    }
    Ok(result)
}

#[derive(Clone, Copy)]
pub(crate) enum FactKind {
    Entities,
    Relations,
}

/// Select the requested JSON array in SQLite, after checking the original file.
pub(crate) fn scan_facts(
    workspace: &Workspace,
    generation: i64,
    kind: FactKind,
    source: Option<&str>,
    count_only: bool,
) -> Result<(PublishedFacts, usize)> {
    let mut result = PublishedFacts {
        generation,
        entities: vec![],
        relations: vec![],
    };
    let Some(db) = read_store(workspace, generation)? else {
        return Ok((result, 0));
    };
    let roots = workspace.roots()?;
    let snapshot = workspace.snapshot(generation)?;
    let key = match kind {
        FactKind::Entities => "$.entities",
        FactKind::Relations => "$.relations",
    };
    let query = if count_only {
        "SELECT coalesce(sum(json_array_length(CAST(payload AS TEXT),?1)),0) FROM extractions WHERE file_id=?2 AND fact_count>0"
    } else {
        "SELECT json_extract(CAST(payload AS TEXT),?1) FROM extractions WHERE file_id=?2 AND fact_count>0 ORDER BY object_id"
    };
    let mut select = db.prepare(query)?;
    let mut count = 0;
    let mut populated =
        db.prepare("SELECT DISTINCT file_id FROM extractions WHERE fact_count>0")?;
    let populated = populated
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<BTreeSet<_>>>()?;
    for file in &snapshot.files {
        let Some(root) = roots.get(&file.source_id) else {
            continue;
        };
        if !populated.contains(&file.id)
            || source.is_some_and(|s| s != file.source_id)
            || workspace.verify_file(file, root).is_err()
        {
            continue;
        }
        if count_only {
            count += usize::try_from(
                select.query_row(params![key, file.id], |row| row.get::<_, i64>(0))?,
            )?;
        } else {
            let mut rows = select.query(params![key, file.id])?;
            while let Some(row) = rows.next()? {
                let json = row.get_ref(0)?.as_str()?;
                match kind {
                    FactKind::Entities => result
                        .entities
                        .extend(serde_json::from_str::<Vec<EntityFact>>(json)?),
                    FactKind::Relations => result
                        .relations
                        .extend(serde_json::from_str::<Vec<RelationFact>>(json)?),
                }
            }
        }
    }
    Ok((result, count))
}

/// Runs inside the index writer lock before generation publication. Changed
/// source locations or versions must receive new extraction evidence.
pub(crate) fn carry_forward(
    workspace: &Workspace,
    generation: i64,
    snapshot: &Snapshot,
    repair: bool,
) -> Result<()> {
    let Some(old) = workspace.active()? else {
        return Ok(());
    };
    if repair && preserve_if_corrupt(workspace, old)? {
        return Ok(());
    }
    let Some(previous) = read_store(workspace, old)? else {
        return Ok(());
    };
    let objects = snapshot
        .objects()
        .filter(|o| o.searchable())
        .map(|o| (o.id.as_str(), o))
        .collect::<BTreeMap<_, _>>();
    let mut target = write_store(workspace, generation)?;
    let tx = target.transaction()?;
    index_schema(&tx)?;
    let mut statement = previous
        .prepare("SELECT object_id, file_id, revision, fact_count, payload FROM extractions")?;
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        let id = row.get_ref(0)?.as_str()?;
        if let Some(object) = objects.get(id)
            && revision(object)? == row.get_ref(2)?.as_str()?
        {
            tx.execute("INSERT INTO extractions(object_id,file_id,revision,fact_count,payload) VALUES (?1,?2,?3,?4,?5)",
                params![id,row.get_ref(1)?.as_str()?,row.get_ref(2)?.as_str()?,row.get::<_, i64>(3)?,row.get_ref(4)?.as_blob()?])?;
            index_object(
                &tx,
                id,
                &serde_json::from_slice(row.get_ref(4)?.as_blob()?)?,
            )?;
        }
    }
    tx.commit()?;
    Ok(())
}

/// Copy only extractions whose exact parent object revision is visible. Rebind
/// evidence to the opaque source locator before it reaches the derived store.
pub(crate) fn copy_read_view(
    parent: &Workspace,
    target: &Workspace,
    generation: i64,
    original: &Snapshot,
    visible: &Snapshot,
    include_claims: bool,
) -> Result<()> {
    let Some(source) = read_store(parent, generation)? else {
        return Ok(());
    };
    let by_id: BTreeMap<_, _> = original.objects().map(|o| (o.id.as_str(), o)).collect();
    let mut lookup = source.prepare("SELECT revision,payload FROM extractions WHERE object_id=?1 AND file_id=?2 AND fact_count>0")?;
    let mut target = write_store(target, generation)?;
    let tx = target.transaction()?;
    index_schema(&tx)?;
    for object in visible.objects().filter(|o| o.searchable()) {
        let mut rows = lookup.query(params![object.id, object.source.file_id])?;
        let Some(row) = rows.next()? else { continue };
        let parent_object = by_id[object.id.as_str()];
        if row.get_ref(0)?.as_str()? != revision(parent_object)? {
            continue;
        }
        let mut facts: ObjectFacts = serde_json::from_slice(row.get_ref(1)?.as_blob()?)?;
        if !include_claims {
            facts.claims = None;
        }
        if let Some(claims) = &mut facts.claims {
            claims.retain_mut(crate::proactive::Claim::limit_to_evidence);
        }
        let entities: BTreeSet<_> = facts.entities.iter().map(|f| &f.entity_id).collect();
        ensure!(
            facts
                .relations
                .iter()
                .all(|r| entities.contains(&r.subject_id) && entities.contains(&r.object_id)),
            "invalid scoped fact endpoints"
        );
        for proof in facts
            .entities
            .iter_mut()
            .map(|f| &mut f.evidence)
            .chain(facts.relations.iter_mut().map(|f| &mut f.evidence))
            .chain(facts.claims.iter_mut().flatten().map(|f| &mut f.evidence))
        {
            ensure!(
                proof.evidence_id == object.id
                    && proof.source == parent_object.source
                    && object.text.get(proof.quote_start..proof.quote_end) == Some(&proof.quote)
                    && !proof.quote.is_empty(),
                "invalid scoped fact evidence"
            );
            proof.source = object.source.clone();
        }
        tx.execute("INSERT INTO extractions(object_id,file_id,revision,fact_count,payload) VALUES (?1,?2,?3,?4,?5)",
          params![object.id,object.source.file_id,revision(object)?,i64::try_from(facts.entities.len()+facts.relations.len()+facts.claims.as_ref().map_or(0,Vec::len))?,serde_json::to_vec(&facts)?])?;
        index_object(&tx, &object.id, &facts)?;
    }
    if include_claims {
        crate::proactive::project_authorized_claims(&tx)?;
    }
    tx.commit()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ingest, ingestion::ScanOptions};

    fn draft(input: &FactInput) -> Result<ObjectDraft> {
        serde_json::from_value(serde_json::json!({
            "object_id":input.object_id,
            "entities":[
                {"name":"甲","kind":"项目","quote":"甲采用乙","confidence":0.9},
                {"name":"乙","kind":"引擎","quote":"甲采用乙","confidence":0.8},
                {"name":"甲","kind":"项目","quote":"甲采用乙","confidence":0.9}
            ],
            "relations":[{"subject":"甲","predicate":"采用","object":"乙","quote":"甲采用乙","confidence":0.7}]
        })).map_err(Into::into)
    }

    #[tokio::test]
    async fn extraction_is_source_scoped_validated_atomic_and_idempotent() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let data = temp.path().join("知识库");
        let root = temp.path().join("source");
        let private = temp.path().join("other");
        fs::create_dir(&root)?;
        fs::create_dir(&private)?;
        fs::write(root.join("a.md"), "文献一，甲采用乙。")?;
        fs::write(root.join("b.md"), "文献二，甲采用乙。")?;
        fs::write(private.join("c.md"), "other source")?;
        ingest(&data, &root, ScanOptions::default()).await?;
        ingest(&data, &private, ScanOptions::default()).await?;
        let initial = read(&data)?;
        assert!(initial.entities.is_empty() && initial.relations.is_empty());
        assert!(
            !Workspace::open(&data, None, false)?
                .generation_dir(initial.generation)
                .join("facts.db")
                .exists()
        );
        assert!(prepare(&data, temp.path(), 2).is_err());
        let parts = prepare(&data, &root, 2)?.into_batches(std::num::NonZeroUsize::new(1).unwrap());
        assert_eq!(parts.len(), 2);
        assert_eq!(parts[0].remaining, 1);
        assert_eq!(parts[1].remaining, 0);
        let batch = prepare(&data, &root, 2)?;
        assert_eq!(batch.inputs.len(), 2);
        for input in &batch.inputs {
            assert!(input.text.contains("甲采用乙"));
        }
        let mut drafts = batch.inputs.iter().map(draft).collect::<Result<Vec<_>>>()?;
        drafts[1].relations[0].object = "丙".into();
        assert!(publish(&data, &batch, "test-model", &drafts).is_err());
        assert!(read(&data)?.entities.is_empty());
        assert_eq!(prepare(&data, &root, 1)?.remaining, 1);
        drafts[1].relations[0].object = "乙".into();
        drafts[1].relations[0].quote = "甲采用乙但没有证据".into();
        assert!(publish(&data, &batch, "test-model", &drafts).is_err());
        drafts[1].relations[0].quote = "甲采用乙".into();
        let report = publish(&data, &batch, "test-model", &drafts)?;
        assert_eq!(
            (report.objects, report.entities, report.relations),
            (2, 4, 2)
        );
        assert_eq!(publish(&data, &batch, "test-model", &drafts)?.objects, 0);
        assert!(prepare(&data, &root, 2)?.inputs.is_empty());
        assert_eq!(prepare(&data, &private, 2)?.inputs.len(), 1);
        let facts = read(&data)?;
        assert_eq!(facts.relations.len(), 2);
        for relation in &facts.relations {
            let ev = &relation.evidence;
            assert_eq!(
                &fs::read_to_string(&ev.source.path)?[ev.quote_start..ev.quote_end],
                ev.quote
            );
            assert_eq!(ev.model, "test-model");
            assert!(
                facts
                    .entities
                    .iter()
                    .any(|e| e.entity_id == relation.subject_id && e.name == "甲")
            );
            assert!(
                facts
                    .entities
                    .iter()
                    .any(|e| e.entity_id == relation.object_id && e.name == "乙")
            );
        }
        Ok(())
    }

    #[tokio::test]
    async fn new_claim_types_extend_existing_extractions_once() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let data = temp.path().join("data");
        let root = temp.path().join("source");
        fs::create_dir(&root)?;
        let preference = "I enjoy history podcasts during my commute.";
        let event = "I attended the Oslo Film Festival.";
        let original = serde_json::to_vec(&serde_json::json!({"conversations": [{
            "conv_id":"one","messages":[{"message_id":"m","role":"user","author_id":"ada",
                "created_at":"2024-02-19T08:00:00Z","content":format!("{preference} {event}")}]
        }]}))?;
        fs::write(root.join("chat.json"), &original)?;
        ingest(&data, &root, ScanOptions::default()).await?;
        let previous = prepare(&data, &root, 1)?;
        let object = &previous.inputs[0].object_id;
        let old = serde_json::from_value(serde_json::json!({"object_id":object,"relations":[],
            "entities":[{"name":"history podcasts","kind":"media","quote":preference,"confidence":0.9}],
            "claims":[{"kind":"preference","topic":"commute_audio","value":"history podcasts","quote":preference,"confidence":0.9}]
        }))?;
        assert_eq!(publish(&data, &previous, "old", &[old])?.claims, 1);
        let refreshed = prepare_proactive(&data, &root, 1)?;
        assert_eq!(refreshed.inputs[0].object_id, *object);
        let event_draft = serde_json::from_value(serde_json::json!({"object_id":object,
            "entities":[],"relations":[],"claims":[{"kind":"activity","topic":"event_attendance",
                "value":"Oslo Film Festival","quote":event,"confidence":0.9}]
        }))?;
        let updates = [event_draft];
        assert_eq!(publish(&data, &refreshed, "new", &updates)?.claims, 1);
        assert_eq!(publish(&data, &refreshed, "new", &updates)?.objects, 0);
        assert!(prepare_proactive(&data, &root, 1)?.inputs.is_empty());
        let workspace = Workspace::open(&data, None, false)?;
        let db = read_store(&workspace, refreshed.generation)?.expect("published store");
        let payload: Vec<u8> =
            db.query_row("SELECT payload FROM extractions", [], |row| row.get(0))?;
        let stored: ObjectFacts = serde_json::from_slice(&payload)?;
        assert_eq!(stored.entities[0].evidence.model, "old");
        let claims = stored.claims.expect("stored claims");
        assert_eq!(
            claims
                .iter()
                .map(|claim| claim.value.as_str())
                .collect::<Vec<_>>(),
            ["history podcasts", "Oslo Film Festival"]
        );
        assert_eq!(fs::read(root.join("chat.json"))?, original);
        Ok(())
    }

    #[tokio::test]
    async fn stale_facts_are_hidden_and_only_unchanged_evidence_survives_rescan() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let data = temp.path().join("data");
        let root = temp.path().join("source");
        fs::create_dir(&root)?;
        for name in ["changed.md", "same.md", "removed.md"] {
            fs::write(root.join(name), "甲采用乙。")?;
        }
        ingest(&data, &root, ScanOptions::default()).await?;
        let batch = prepare(&data, &root, 3)?;
        let drafts = batch.inputs.iter().map(draft).collect::<Result<Vec<_>>>()?;
        publish(&data, &batch, "test-model", &drafts)?;
        fs::write(root.join("changed.md"), "甲采用乙，并有新内容。")?;
        fs::remove_file(root.join("removed.md"))?;
        assert_eq!(read(&data)?.relations.len(), 1);
        let by_source = "SELECT COUNT(*) AS n FROM knowledge.relations WHERE source_id=$1";
        let original = crate::unified::query_with_params(
            &data,
            None,
            by_source,
            30_000,
            &[serde_json::json!(batch.source_id)],
            1,
        )
        .await?;
        assert_eq!(original.rows[0]["n"], 1);
        let outside = crate::unified::query_with_params(
            &data,
            None,
            by_source,
            30_000,
            &[serde_json::json!("absent")],
            1,
        )
        .await?;
        assert_eq!(outside.rows[0]["n"], 0);
        let quoted = crate::unified::query_with_params(
            &data,
            None,
            "SELECT quote FROM knowledge.entities WHERE source_id=$1",
            30_000,
            &[serde_json::json!(batch.source_id)],
            8,
        )
        .await?;
        assert_eq!(quoted.rows.as_array().unwrap().len(), 2);
        assert_eq!(quoted.rows[0]["quote"], "甲采用乙");
        assert!(publish(&data, &batch, "test-model", &drafts).is_err());
        ingest(&data, &root, ScanOptions::default()).await?;
        assert!(publish(&data, &batch, "test-model", &drafts).is_err());
        let facts = read(&data)?;
        assert!(facts.generation > batch.generation);
        assert_eq!(facts.relations.len(), 1);
        assert!(facts.relations[0].evidence.source.path.ends_with("same.md"));
        let pending = prepare(&data, &root, 3)?;
        assert_eq!(pending.inputs.len(), 1);
        assert!(pending.inputs[0].text.contains("新内容"));
        Ok(())
    }

    #[tokio::test]
    async fn explicit_repair_preserves_physically_corrupt_facts_for_recovery() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let data = temp.path().join("data");
        let root = temp.path().join("source");
        fs::create_dir(&root)?;
        fs::write(root.join("source.md"), "甲采用乙。")?;
        let initial = ingest(&data, &root, ScanOptions::default())
            .await?
            .generation
            .unwrap();
        let workspace = Workspace::open(&data, None, false)?;
        let broken = vec![b'x'; 8192];
        let path = workspace.generation_dir(initial).join("facts.db");
        fs::write(&path, &broken)?;
        assert!(read(&data).is_err());
        fs::write(root.join("another.md"), "另一份文件。")?;
        assert!(ingest(&data, &root, ScanOptions::default()).await.is_err());
        assert_eq!(workspace.active()?, Some(initial));
        assert_eq!(fs::read(&path)?, broken);
        let next = crate::repair(&data).await?;
        assert!(next > initial);
        let restored = read(&data)?;
        assert!(restored.entities.is_empty() && restored.relations.is_empty());
        assert_eq!(prepare(&data, &root, 2)?.inputs.len(), 2);
        let mut backups = Vec::new();
        for entry in fs::read_dir(&data)? {
            let entry = entry?;
            if entry
                .file_name()
                .to_string_lossy()
                .starts_with("facts-recovery-g")
            {
                backups.push(entry.path());
            }
        }
        assert_eq!(backups.len(), 1);
        assert_eq!(fs::read(backups[0].join("facts.db"))?, broken);
        Ok(())
    }
}
