//! Versioned workspace-level links between independently published indexes.
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use chrono::NaiveDate;
use rusqlite::{Connection, OpenFlags, OptionalExtension, Transaction, params};

use crate::{
    Evidence, EvidenceBundle, RetrievalMode, SearchOptions, decisions,
    ingestion::{canonical, is_link},
    model::Object,
    preparation,
    store::Workspace,
};

const STORE: &str = "cross-graph.sqlite3";
#[path = "cross_natural.rs"]
mod natural;
#[path = "media_links.rs"]
pub(crate) mod media_links;
const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS generations(origin TEXT PRIMARY KEY,generation INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS nodes(id TEXT PRIMARY KEY,origin TEXT NOT NULL,source TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,terms TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS nodes_origin ON nodes(origin);
CREATE VIRTUAL TABLE IF NOT EXISTS term_index USING fts5(terms,tokenize='unicode61');
CREATE TABLE IF NOT EXISTS decisions(subject TEXT NOT NULL,effective TEXT NOT NULL,value TEXT NOT NULL,state TEXT NOT NULL,id TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE,
 PRIMARY KEY(subject,effective,value,state,id));
CREATE INDEX IF NOT EXISTS decisions_id ON decisions(id);
CREATE TABLE IF NOT EXISTS links(a TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE,b TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE,kind TEXT NOT NULL,confidence REAL NOT NULL,
 PRIMARY KEY(a,b,kind));
CREATE INDEX IF NOT EXISTS links_target ON links(b);";

fn connect(parent: &Workspace, write: bool) -> Result<Option<Connection>> {
    let file = parent.root.join(STORE);
    if file.try_exists()? {
        ensure!(
            !is_link(&fs::symlink_metadata(&file)?),
            "cross graph must be a local workspace file"
        );
    } else if !write {
        return Ok(None);
    }
    let db = if write {
        Connection::open(&file)?
    } else {
        Connection::open_with_flags(&file, OpenFlags::SQLITE_OPEN_READ_ONLY)?
    };
    db.busy_timeout(Duration::from_secs(8))?;
    if write {
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.pragma_update(None, "foreign_keys", true)?;
        db.execute_batch(SCHEMA)?;
        db.execute_batch(natural::SCHEMA)?;
        db.execute_batch(media_links::SCHEMA)?;
    }
    Ok(Some(db))
}

pub(crate) fn refresh_base(parent: &Workspace) -> Result<()> {
    if parent.root.join(STORE).is_file() {
        sync(parent, parent, None)?;
    }
    Ok(())
}

pub(crate) fn forget_partitioned(parent: &Workspace, source: &str, dir: &Path) -> Result<()> {
    if !parent.root.join(STORE).try_exists()? {
        return Ok(());
    }
    let mut db = connect(parent, true)?.context("cross graph unavailable")?;
    let prefix = format!(
        "{}{}",
        dir.strip_prefix(&parent.root)?
            .to_str()
            .context("invalid partition path")?,
        std::path::MAIN_SEPARATOR,
    );
    let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    tx.execute("DELETE FROM term_index WHERE rowid IN (SELECT rowid FROM nodes WHERE source=?1 AND origin<>'')", [source])?;
    tx.execute("DELETE FROM nodes WHERE source=?1 AND origin<>''", [source])?;
    tx.execute(
        "DELETE FROM generations WHERE substr(origin,1,length(?1))=?1",
        [&prefix],
    )?;
    tx.execute(
        "DELETE FROM natural_v2_generations WHERE substr(origin,1,length(?1))=?1",
        [&prefix],
    )?;
    tx.execute(
        "DELETE FROM media_generations WHERE substr(origin,1,length(?1))=?1",
        [&prefix],
    )?;
    tx.commit()?;
    Ok(())
}

pub fn refresh(data: &Path) -> Result<usize> {
    let parent = Workspace::open(data, None, false)?;
    let _lease = parent.reader()?;
    let mut changes = sync(&parent, &parent, None)?;
    for (path, source) in crate::large_source::published_origins(&parent, None)? {
        let leaf = Workspace::open(&path, None, false)?;
        changes += sync(&parent, &leaf, Some(&source))?;
    }
    Ok(changes)
}

pub(crate) fn sync(
    parent: &Workspace,
    workspace: &Workspace,
    source: Option<&str>,
) -> Result<usize> {
    let _reader = workspace.reader()?;
    let Some(generation) = workspace.active()? else {
        return Ok(0);
    };
    let origin = workspace
        .root
        .strip_prefix(&parent.root)?
        .to_str()
        .context("invalid partition path")?;
    let mut db = connect(parent, true)?.context("cross graph unavailable")?;
    let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    let natural_generation = tx
        .query_row(
            "SELECT generation FROM natural_v2_generations WHERE origin=?1",
            [origin],
            |r| r.get::<_, i64>(0),
        )
        .optional()?;
    let natural_ready = natural_generation == Some(generation);
    let graph_ready = tx
        .query_row(
            "SELECT generation FROM generations WHERE origin=?1",
            [origin],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
        == Some(generation);
    let media_ready = tx.query_row(
        "SELECT generation FROM media_generations WHERE origin=?1", [origin],
        |r| r.get::<_, i64>(0),
    ).optional()? == Some(generation);
    if graph_ready && natural_ready && media_ready {
        return Ok(0);
    }
    tx.execute_batch("CREATE TEMP TABLE seen(id TEXT PRIMARY KEY); CREATE TEMP TABLE changes(id TEXT PRIMARY KEY);")?;
    let roots = workspace.roots()?;
    let catalog = workspace.catalog()?;
    {
        let mut objects = catalog.prepare(
            "SELECT object_json FROM knowledge_objects WHERE generation=?1 ORDER BY object_id",
        )?;
        let mut rows = objects.query([generation])?;
        let mut seen = tx.prepare("INSERT INTO seen VALUES (?1)")?;
        let mut previous =
            tx.prepare("SELECT version,digest FROM nodes WHERE id=?1 AND origin=?2")?;
        while let Some(row) = rows.next()? {
            let object: Object = serde_json::from_str(row.get_ref(0)?.as_str()?)?;
            if !object.searchable() || !roots.contains_key(&object.source.source_id) {
                continue;
            }
            seen.execute([&object.id])?;
            if previous
                .query_row(params![object.id, origin], |r| {
                    Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
                })
                .optional()?
                .is_some_and(|(version, digest)| {
                    version == object.source.version && digest == object.source.file_hash
                })
            {
                if !media_ready {
                    media_links::write(&tx, &object)?;
                }
                if natural_generation.is_none() && natural::write(&tx, &object)? {
                    tx.execute("INSERT OR IGNORE INTO changes VALUES (?1)", [&object.id])?;
                }
                continue;
            }
            write_entry(
                &tx,
                origin,
                source.unwrap_or(&object.source.source_id),
                &object,
            )?;
            natural::write(&tx, &object)?;
            media_links::write(&tx, &object)?;
        }
    }
    tx.execute("DELETE FROM term_index WHERE rowid IN (SELECT rowid FROM nodes WHERE origin=?1 AND id NOT IN (SELECT id FROM seen))",[origin])?;
    tx.execute(
        "DELETE FROM nodes WHERE origin=?1 AND id NOT IN (SELECT id FROM seen)",
        [origin],
    )?;
    let changed: Vec<String> = {
        let mut q = tx.prepare("SELECT id FROM changes ORDER BY id")?;
        q.query_map([], |r| r.get(0))?
            .collect::<rusqlite::Result<_>>()?
    };
    for id in &changed {
        connect_entry(&tx, origin, id)?;
        natural::connect(&tx, origin, id)?;
    }
    tx.execute("INSERT INTO generations VALUES (?1,?2) ON CONFLICT(origin) DO UPDATE SET generation=excluded.generation",params![origin,generation])?;
    tx.execute("INSERT INTO natural_v2_generations VALUES (?1,?2) ON CONFLICT(origin) DO UPDATE SET generation=excluded.generation",params![origin,generation])?;
    tx.execute("INSERT INTO media_generations VALUES (?1,?2) ON CONFLICT(origin) DO UPDATE SET generation=excluded.generation",params![origin,generation])?;
    tx.commit()?;
    Ok(changed.len())
}

fn terms(text: &str) -> BTreeSet<String> {
    let mut tokens = BTreeSet::new();
    crate::lexical::tokenize(text, |word| {
        if tokens.len() < 128
            && word.len() <= 64
            && crate::lexical::significant(word)
            && (word.chars().count() >= 4
                || word.chars().count() >= 2 && word.chars().all(crate::lexical::han))
            && word.chars().any(char::is_alphabetic)
        {
            tokens.insert(word.to_owned());
        }
    });
    tokens
}

fn write_entry(tx: &Transaction<'_>, origin: &str, source: &str, object: &Object) -> Result<()> {
    let terms = terms(&object.text)
        .into_iter()
        .collect::<Vec<_>>()
        .join(" ");
    tx.execute(
        "DELETE FROM term_index WHERE rowid=(SELECT rowid FROM nodes WHERE id=?1)",
        [&object.id],
    )?;
    tx.execute("DELETE FROM nodes WHERE id=?1", [&object.id])?;
    tx.execute(
        "INSERT INTO nodes VALUES (?1,?2,?3,?4,?5,?6)",
        params![
            object.id,
            origin,
            source,
            object.source.version,
            object.source.file_hash,
            terms
        ],
    )?;
    tx.execute(
        "INSERT INTO term_index(rowid,terms) SELECT rowid,terms FROM nodes WHERE id=?1",
        [&object.id],
    )?;
    tx.execute("INSERT INTO changes VALUES (?1)", [&object.id])?;
    // File names, OCR and visual captions are useful for recall. They do not register decisions.
    for decision in object
        .text
        .lines()
        .filter(|_| object.source.visual.is_none())
        .filter_map(|line| decisions::entry(line.trim()))
        .take(32)
    {
        let state = match decision.state {
            decisions::State::Confirmed => "confirmed",
            decisions::State::Withdrawn => "withdrawn",
            decisions::State::Proposed => continue,
        };
        tx.execute(
            "INSERT OR IGNORE INTO decisions VALUES (?1,?2,?3,?4,?5)",
            params![
                decision.key.to_ascii_lowercase(),
                decision.effective.to_string(),
                decision.value,
                state,
                object.id
            ],
        )?;
    }
    Ok(())
}

fn connect_entry(tx: &Transaction<'_>, origin: &str, id: &str) -> Result<()> {
    let raw: String = tx.query_row("SELECT terms FROM nodes WHERE id=?1", [id], |r| r.get(0))?;
    let terms = raw.split_whitespace().collect::<BTreeSet<_>>();
    if terms.len() >= 3 {
        let matches = terms
            .iter()
            .map(|word| format!("\"{word}\""))
            .collect::<Vec<_>>()
            // A link needs three shared terms. For exactly three, avoid
            // enumerating every record with just one common template word.
            .join(if terms.len() == 3 { " AND " } else { " OR " });
        let mut q=tx.prepare("SELECT n.id,n.terms FROM term_index JOIN nodes n ON n.rowid=term_index.rowid WHERE term_index MATCH ?1 AND n.origin<>?2 ORDER BY bm25(term_index),n.id LIMIT 32")?;
        let mut related = Vec::new();
        for row in q.query_map(params![matches, origin], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
        })? {
            let (other, words) = row?;
            let other_terms = words.split_whitespace().collect::<BTreeSet<_>>();
            let intersection = terms.intersection(&other_terms).count();
            let score = intersection as f64 / (terms.len().min(other_terms.len()).max(1) as f64);
            if intersection >= 3 && score >= 0.30 {
                related.push((other, score));
            }
        }
        related.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
        for (other, score) in related.into_iter().take(4) {
            tx.execute(
                "INSERT OR IGNORE INTO links VALUES (?1,?2,'RELATED_TO',?3)",
                params![id, other, score.min(0.85)],
            )?;
        }
    }
    let mut q=tx.prepare("SELECT a.effective,a.value,a.state,b.effective,b.value,b.state,b.id FROM decisions a JOIN decisions b USING(subject)
        JOIN nodes n ON n.id=b.id WHERE a.id=?1 AND n.origin<>?2 ORDER BY b.effective DESC,b.id LIMIT 32")?;
    let mut rows = q.query(params![id, origin])?;
    while let Some(row) = rows.next()? {
        let date = row.get_ref(0)?.as_str()?;
        let value = row.get_ref(1)?.as_str()?;
        let state = row.get_ref(2)?.as_str()?;
        let old_date = row.get_ref(3)?.as_str()?;
        let old_value = row.get_ref(4)?.as_str()?;
        let old_state = row.get_ref(5)?.as_str()?;
        let other = row.get_ref(6)?.as_str()?;
        if value == old_value && state == old_state {
            continue;
        }
        let (a, b, kind) = if date == old_date {
            if id < other {
                (id, other, "CONFLICTS_WITH")
            } else {
                (other, id, "CONFLICTS_WITH")
            }
        } else if date > old_date {
            (
                id,
                other,
                if state == "withdrawn" {
                    "WITHDRAWS"
                } else {
                    "SUPERSEDES"
                },
            )
        } else {
            (
                other,
                id,
                if old_state == "withdrawn" {
                    "WITHDRAWS"
                } else {
                    "SUPERSEDES"
                },
            )
        };
        tx.execute(
            "INSERT OR IGNORE INTO links VALUES (?1,?2,?3,1.0)",
            params![a, b, kind],
        )?;
    }
    Ok(())
}

fn routes(parent: &Workspace, scope: Option<&str>) -> Result<BTreeMap<String, PathBuf>> {
    let mut map = BTreeMap::new();
    for (path, _) in crate::large_source::published_origins(parent, scope)? {
        map.insert(
            path.strip_prefix(&parent.root)?
                .to_str()
                .context("invalid partition path")?
                .into(),
            path,
        );
    }
    if scope.is_none() {
        map.insert(String::new(), parent.root.clone());
    }
    Ok(map)
}

fn proof(db: &Connection, routes: &BTreeMap<String, PathBuf>, id: &str) -> Result<Option<Object>> {
    let entry = db
        .query_row(
            "SELECT origin,version,digest FROM nodes WHERE id=?1",
            [id],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?,
                ))
            },
        )
        .optional()?;
    let Some((origin, version, digest)) = entry else {
        return Ok(None);
    };
    let Some(path) = routes.get(&origin) else {
        return Ok(None);
    };
    ensure!(canonical(path)? == *path, "invalid partition directory");
    let ws = Workspace::open(path, None, false)?;
    let _reader = ws.reader()?;
    let Some(generation) = ws.active()? else {
        return Ok(None);
    };
    let Some(object) = ws.lookup(generation, &BTreeSet::from([id.into()]))?.pop() else {
        return Ok(None);
    };
    let roots = ws.roots()?;
    let Some(root) = roots.get(&object.source.source_id) else {
        return Ok(None);
    };
    if object.source.version == version
        && object.source.file_hash == digest
        && ws.verify_source(&object.source, root).is_ok()
    {
        Ok(Some(object))
    } else {
        Ok(None)
    }
}

fn evidence(
    root: &str,
    version: i64,
    target: Object,
    relation: &str,
    confidence: f64,
    depth: usize,
) -> Evidence {
    let id = target.id.clone();
    let excerpt = target.text.chars().take(500).collect::<String>();
    Evidence {
        summary_title: crate::headings::label(&target),
        domain_fields: Vec::new(),
        root_id: root.into(),
        root_version: version,
        object_id: id.clone(),
        kind: target.kind.clone(),
        score: confidence as f32 / (1.0 + depth as f32),
        relation: relation.into(),
        relation_evidence_id: id,
        relation_evidence_version: target.source.version,
        method: "cross-partition-v1".into(),
        confidence,
        depth,
        source: target.source.clone(),
        excerpt_end_byte: Some(excerpt.len()),
        excerpt_start_byte: Some(0),
        excerpt,
        path: Vec::new(),
        preparation: None,
        message: preparation::chat_context(&target),
    }
}

fn decision(
    db: &Connection,
    routes: &BTreeMap<String, PathBuf>,
    base_sources: &BTreeSet<String>,
    query: &str,
) -> Result<(decisions::Selection, Vec<Evidence>)> {
    let mut selection = decisions::Selection::default();
    let mut evidence_rows = Vec::new();
    let words = query
        .split(|c| !decisions::key_char(c))
        .filter(|word| !word.is_empty())
        .take(64)
        .collect::<Vec<_>>();
    let keys = words
        .iter()
        .map(|s| s.trim_matches('.').to_ascii_lowercase())
        .filter(|s| s.contains('.'))
        .collect::<BTreeSet<_>>();
    if keys.len() != 1 {
        return Ok((selection, evidence_rows));
    }
    let key = keys.first().unwrap();
    let dates = words
        .iter()
        .filter_map(|s| s.trim_end_matches('.').parse::<NaiveDate>().ok())
        .collect::<BTreeSet<_>>();
    if dates.len() > 1 {
        return Ok((selection, evidence_rows));
    }
    let as_of = dates
        .first()
        .copied()
        .unwrap_or_else(crate::proactive::today);
    let mut q=db.prepare("SELECT d.effective,d.value,d.state,d.id,n.origin,n.source FROM decisions d JOIN nodes n ON n.id=d.id
        WHERE d.subject=?1 ORDER BY d.effective DESC,d.id LIMIT 257")?;
    let mut rows = q.query([key])?;
    let mut active = BTreeMap::new();
    let mut latest = None;
    while let Some(row) = rows.next()? {
        let origin = row.get_ref(4)?.as_str()?;
        if !routes.contains_key(origin)
            || (origin.is_empty() && !base_sources.contains(row.get_ref(5)?.as_str()?))
        {
            continue;
        }
        let id = row.get::<_, String>(3)?;
        selection.excluded.insert(id.clone());
        let effective: NaiveDate = row.get_ref(0)?.as_str()?.parse()?;
        if effective > as_of || latest.is_some_and(|latest| effective < latest) {
            continue;
        }
        latest = Some(effective);
        active
            .entry(row.get::<_, String>(1)?)
            .or_insert((id, row.get::<_, String>(2)?));
    }
    let Some(effective) = latest else {
        return Ok((selection, evidence_rows));
    };
    let state = if active.len() > 1 {
        "conflict"
    } else if active.contains_key("-") {
        "withdrawn"
    } else {
        "confirmed"
    };
    for (value, (id, kind)) in active.into_iter().take(6) {
        let Some(object) = proof(db, routes, &id)? else {
            selection.proofs.clear();
            evidence_rows.clear();
            return Ok((selection, evidence_rows));
        };
        let line = object.text.lines().map(str::trim).find(|line| {
            decisions::entry(line).is_some_and(|entry| {
                entry.key.eq_ignore_ascii_case(key)
                    && entry.effective == effective
                    && entry.value == value
            })
        });
        let Some(line) = line else {
            continue;
        };
        let quote = preparation::quote(&object, line);
        let mut row = evidence(&id, object.source.version, object, "MATCH", 1.0, 0);
        row.excerpt.clone_from(&quote.excerpt);
        row.excerpt_start_byte = Some(quote.start_byte);
        row.excerpt_end_byte = Some(quote.end_byte);
        selection.proofs.push((
            quote,
            decisions::Status {
                subject: key.clone(),
                as_of,
                effective: Some(effective),
                state,
                values: if kind == "withdrawn" {
                    vec![]
                } else {
                    vec![value]
                },
            },
        ));
        evidence_rows.push(row);
    }
    for item in &evidence_rows {
        selection.excluded.remove(&item.object_id);
    }
    Ok((selection, evidence_rows))
}

pub(crate) fn enrich(
    parent: &Workspace,
    question: &str,
    options: &SearchOptions,
    mut bundle: EvidenceBundle,
) -> Result<EvidenceBundle> {
    let Some(db) = connect(parent, false)? else {
        return Ok(bundle);
    };
    let routes = routes(parent, options.source_id.as_deref())?;
    let base_sources = parent.roots()?.into_keys().collect();
    let (mut selection, mut current) = if options.focus_object.is_none() {
        decision(&db, &routes, &base_sources, question)?
    } else {
        Default::default()
    };
    if options.focus_object.is_none()
        && selection.proofs.is_empty()
        && selection.excluded.is_empty()
    {
        (selection, current) = natural::select(&db, &routes, &base_sources, question)?;
    }
    if !selection.excluded.is_empty() || !current.is_empty() {
        let current_ids = current
            .iter()
            .map(|item| item.object_id.clone())
            .collect::<BTreeSet<_>>();
        bundle.evidence.retain(|item| {
            !selection.excluded.contains(&item.object_id)
                && !selection.excluded.contains(&item.root_id)
                && !current_ids.contains(&item.object_id)
        });
        current.append(&mut bundle.evidence);
        bundle.evidence = current;
    }
    if options.hops > 0 {
        let mut additions = Vec::new();
        let mut seen = bundle
            .evidence
            .iter()
            .map(|item| item.object_id.clone())
            .collect::<BTreeSet<_>>();
        let mut q=db.prepare("SELECT other,kind,confidence FROM (
            SELECT b other,kind,confidence FROM links WHERE a=?1 UNION ALL
            SELECT a,CASE kind WHEN 'SUPERSEDES' THEN 'SUPERSEDED_BY' WHEN 'WITHDRAWS' THEN 'WITHDRAWN_BY' ELSE kind END,confidence FROM links WHERE b=?1)
            ORDER BY confidence DESC,other LIMIT 12")?;
        let mut seeds = bundle
            .evidence
            .iter()
            .filter(|item| item.depth == 0)
            .take(8)
            .map(|item| (item.object_id.as_str(), item.source.version))
            .collect::<Vec<_>>();
        if let Some(focus) = &options.focus_object {
            seeds.clear();
            if let Some(object) = proof(&db, &routes, focus)? {
                seen.insert(focus.clone());
                seeds.push((focus, object.source.version));
            }
        }
        for (seed, version) in seeds {
            if options.per_root_budget == 0 {
                break;
            }
            let mut per_root = 0;
            let mut rows = q.query([seed])?;
            while let Some(row) = rows.next()? {
                let target = row.get::<_, String>(0)?;
                if seen.contains(&target) || selection.excluded.contains(&target) {
                    continue;
                }
                if let Some(object) = proof(&db, &routes, &target)? {
                    seen.insert(target);
                    additions.push(evidence(
                        seed,
                        version,
                        object,
                        row.get_ref(1)?.as_str()?,
                        row.get(2)?,
                        1,
                    ));
                    per_root += 1;
                    if additions.len() >= 8 || per_root >= options.per_root_budget {
                        break;
                    }
                }
            }
            if additions.len() >= 8 {
                break;
            }
        }
        if !additions.is_empty() {
            // A related result uses space only after the direct roots.
            bundle.graph_candidates += additions.len();
            let (mut direct, related): (Vec<_>, Vec<_>) = bundle
                .evidence
                .into_iter()
                .partition(|item| item.depth == 0);
            direct.extend(additions);
            direct.extend(related);
            bundle.evidence = direct;
        }
    }
    bundle.evidence_truncated |= bundle.evidence.len() > options.limit;
    bundle.evidence.truncate(options.limit);
    if !selection.proofs.is_empty()
        || !selection.excluded.is_empty()
        || options.retrieval_mode == RetrievalMode::Prepared
    {
        bundle.context = Some(crate::compiled_context::compile(
            bundle.generation,
            &bundle.evidence,
            &BTreeMap::new(),
            selection,
            &[],
        ));
    }
    Ok(bundle)
}
