//! Bounded inverted links for explicit business keys and structured row exports.
//! A co-occurrence is a retrieval hint, never a truth or equivalence assertion.
use super::*;
use crate::model::VisualLocation;
use regex::Regex;
use std::sync::LazyLock;

pub(crate) fn modality(o: &Object) -> &'static str {
    match &o.source.visual {
        Some(VisualLocation::Image { .. }) => "image",
        Some(VisualLocation::VideoFrame { .. }) => "frame",
        Some(VisualLocation::Transcript {
            audio_only: true, ..
        }) => "audio",
        Some(VisualLocation::Transcript { .. }) => "speech",
        Some(_) => "subtitle",
        None if o.message.is_some() => "message",
        None if o.source.page.is_some() => "page",
        None => match std::path::Path::new(&o.source.path)
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_ascii_lowercase()
            .as_str()
        {
            "csv" | "xlsx" | "tsv" => "table",
            "htm" | "html" => "web",
            _ => "text",
        },
    }
}
fn extract(text: &str) -> Vec<String> {
    static KEY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)\b([a-z][a-z0-9_]{1,23}_id|[a-z]{2,12})\s*([:=#-])\s*([0-9]{1,15})\b")
            .unwrap()
    });
    let mut out = Vec::new();
    for hit in KEY.captures_iter(text).take(16) {
        let name = hit[1].to_ascii_lowercase();
        if !name.ends_with("_id") && (&hit[2] != "-" || hit[3].len() < 2) {
            continue;
        }
        let v = format!("{}-{}", name, &hit[3]);
        if !out.contains(&v) {
            out.push(v)
        }
        if out.len() == 4 {
            break;
        }
    }
    out
}
pub(crate) fn keys(o: &Object) -> Vec<String> {
    if !o.searchable() {
        return vec![];
    }
    let mut found = extract(&o.text);
    if found.is_empty()
        && o.source.visual.is_some()
        && let Some(name) = std::path::Path::new(&o.source.path)
            .file_name()
            .and_then(|s| s.to_str())
    {
        found = extract(name);
    }
    found
}
pub(super) fn build(tx: &Transaction<'_>, objects: &BTreeMap<&str, &Object>) -> Result<()> {
    tx.execute_batch("CREATE TABLE evidence_units(key TEXT,anchor TEXT,source TEXT,PRIMARY KEY(key,anchor)) WITHOUT ROWID;
      CREATE INDEX unit_anchor ON evidence_units(anchor,key); CREATE TABLE evidence_spans(anchor TEXT, start INTEGER, end INTEGER, PRIMARY KEY(anchor,start)) WITHOUT ROWID")?;
    let groups: BTreeSet<_> = objects
        .values()
        .filter(|o| {
            o.source.start_offset == 0
                && o.kind == "chunk"
                && o.source.path.to_ascii_lowercase().ends_with(".txt")
                && o.text.matches(" | ").count() >= 2
                && o.text.matches(" = ").count() >= 2
        })
        .map(|o| o.source.file_id.as_str())
        .collect();
    let mut insert = tx.prepare("INSERT OR IGNORE INTO evidence_units VALUES(?,?,?)")?;
    let mut span = tx.prepare("INSERT INTO evidence_spans VALUES(?,?,?)")?;
    for o in objects.values() {
        let mut ids = keys(o);
        if groups.contains(o.source.file_id.as_str()) {
            ids.push(format!("row:{}", o.source.file_id));
        }
        if !ids.is_empty() {
            let mut at = 0;
            for line in o.text.split_inclusive('\n').take(32) {
                let clean = line.trim();
                let offset = at + line.len() - line.trim_start().len();
                if !clean.is_empty() {
                    span.execute(params![o.id, offset as i64, (offset + clean.len()) as i64])?;
                }
                at += line.len();
            }
        }
        for k in ids {
            insert.execute(params![k, o.id, o.source.source_id])?;
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn attach(
    view: &SearchView,
    clean: &mut Verified<'_>,
    question: &str,
    source: Option<&str>,
    seeds: &[String],
    graph: bool,
    matches: &mut BTreeMap<String, Match>,
) -> Result<()> {
    if std::env::var("KB_EVIDENCE_LINKS").as_deref() == Ok("off") {
        return Ok(());
    }
    let db = lexical::reader(&view.workspace.generation_dir(view.generation))?;
    if !db.table_exists(None, "evidence_units")? {
        return Ok(());
    }
    let query = words(question);
    let explicit = extract(question);
    let mut linked =
        db.prepare("SELECT key FROM evidence_units WHERE anchor=? ORDER BY key LIMIT 5")?;
    let mut peers=db.prepare("SELECT anchor FROM evidence_units WHERE key=? AND (? IS NULL OR source=?) ORDER BY anchor LIMIT 17")?;
    let mut spans =
        db.prepare("SELECT start,end FROM evidence_spans WHERE anchor=? ORDER BY start")?;
    for seed in seeds {
        if matches.get(seed).is_some_and(|m| {
            !m.preparation.relation_steps.is_empty() || m.preparation.summary_quotes.len() > 1
        }) {
            continue;
        }
        let Some(o) = clean.get(seed) else { continue };
        if source.is_some_and(|s| s != o.source.source_id) {
            continue;
        }
        let original = o.source.file_id.clone();
        let kind = modality(o);
        let mut ids = BTreeSet::new();
        let mut row = false;
        for k in linked.query_map([seed], |r| r.get::<_, String>(0))? {
            let k = k?;
            let record = k.starts_with("row:");
            if !record && (!graph || (!explicit.is_empty() && !explicit.contains(&k))) {
                continue;
            }
            let group = peers
                .query_map(params![k, source, source], |r| r.get::<_, String>(0))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            if group.len() > 16 {
                continue;
            }
            row |= record;
            ids.extend(group);
        }
        if !row {
            ids.remove(seed);
        }
        if ids.is_empty() {
            continue;
        }
        clean.load(ids.clone())?;
        let mut scored = vec![];
        for id in &ids {
            let Some(peer) = clean.get(id) else { continue };
            let same = original == peer.source.file_id;
            if source.is_some_and(|s| s != peer.source.source_id) || (!graph && !same) {
                continue;
            }
            for range in spans.query_map([id], |r| {
                Ok((r.get::<_, i64>(0)? as usize, r.get::<_, i64>(1)? as usize))
            })? {
                let (start, end) = range?;
                let Some(text) = peer.text.get(start..end) else {
                    continue;
                };
                let first = row && same && peer.source.start_offset == 0 && start == 0;
                let overlap = words(text).intersection(&query).count();
                if !first
                    && overlap == 0
                    && (!graph || explicit.is_empty() || modality(peer) == kind)
                {
                    continue;
                }
                let score =
                    overlap * 3 + usize::from(first) * 3 + usize::from(kind != modality(peer)) * 2;
                scored.push((score, peer, text, start));
            }
        }
        scored.sort_by_key(|(s, _, _, _)| std::cmp::Reverse(*s));
        if scored.is_empty() {
            continue;
        }
        let root = clean.get(seed).unwrap();
        let mut quotes = vec![quote(root, lead(&root.text, 260))];
        for (_, peer, text, start) in scored {
            let end = text.char_indices().nth(480).map_or(text.len(), |(n, _)| n);
            if peer.id == *seed && quotes[0].excerpt.contains(&text[..end]) {
                continue;
            }
            let mut q = quote(peer, &text[..end]);
            if q.start_byte != start {
                continue;
            }
            q.end_byte = start + end;
            quotes.push(q);
            if quotes.len() == 3 {
                break;
            }
        }
        if quotes.len() < 2 {
            continue;
        }
        let score = matches.get(seed).map_or(0.0, |m| m.score);
        matches.insert(
            seed.clone(),
            Match {
                score,
                preparation: Preparation {
                    kind: if row { "linked_row" } else { "shared_key" },
                    summary_quotes: quotes,
                    relation_steps: vec![],
                },
            },
        );
    }
    Ok(())
}
#[test]
fn key_precision() {
    assert_eq!(
        extract("region_id = 008, ACME-42. ACME-42"),
        vec!["region_id-008", "acme-42"]
    );
    assert!(extract("2025-07-01, page:42, amount=30").is_empty());
}
