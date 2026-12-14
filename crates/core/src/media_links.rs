//! Indexed, source-backed links from documents and chat to media, and within video timelines.
use std::{
    collections::BTreeSet,
    path::{Component, Path, PathBuf},
    sync::LazyLock,
};

use anyhow::Result;
use regex::Regex;
use rusqlite::{Transaction, params};

use crate::{
    Evidence,
    guided::PathStep,
    model::{Object, VisualLocation},
    multimodal_search::TargetKind,
    store::Workspace,
};

pub(super) const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS media_generations(origin TEXT PRIMARY KEY,generation INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS media_objects(id TEXT PRIMARY KEY REFERENCES nodes ON DELETE CASCADE,
 path TEXT NOT NULL,kind TEXT NOT NULL,start INTEGER NOT NULL,end INTEGER NOT NULL,mid INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS media_path ON media_objects(path,kind,start);
CREATE TABLE IF NOT EXISTS media_refs(id TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE,path TEXT NOT NULL,
 PRIMARY KEY(id,path));
CREATE INDEX IF NOT EXISTS media_ref_path ON media_refs(path);";

pub(crate) fn initialize(parent: &Workspace) -> Result<()> {
    let ready = if let Some(db) = super::connect(parent, false)? {
        db.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='media_generations')",
            [],
            |row| row.get::<_, bool>(0),
        )?
    } else {
        false
    };
    if !ready {
        super::refresh(&parent.root)?;
    }
    Ok(())
}

fn path_key(path: &Path) -> String {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::ParentDir => {
                out.pop();
            }
            Component::CurDir => {}
            _ => out.push(part),
        }
    }
    let key = out.to_string_lossy().replace('\\', "/");
    if cfg!(windows) {
        key.to_lowercase()
    } else {
        key
    }
}

fn reference(parent: &Path, href: &str) -> Option<String> {
    let href = href.trim().trim_matches(['<', '>']).replace("%20", " ");
    let href_path = Path::new(&href);
    if href.is_empty()
        || href.len() > 1024
        || href.contains([':', '#', '?', '\0'])
        || href_path.has_root()
        || crate::media::format(href_path).is_none()
    {
        return None;
    }
    Some(path_key(&parent.join(href_path)))
}

pub(super) fn write(tx: &Transaction<'_>, object: &Object) -> Result<()> {
    const INSERT: &str = "INSERT OR IGNORE INTO media_objects VALUES (?1,?2,?3,?4,?5,?6)";
    let path = Path::new(&object.source.path);
    if let Some(visual) = &object.source.visual {
        let (kind, start, end, mid) = match visual {
            VisualLocation::Image { tile: None, .. } => ("image", 0, 0, 0),
            VisualLocation::Image { .. } => ("tile", 0, 0, 0),
            VisualLocation::VideoFrame {
                timestamp_ms, shot, ..
            } => {
                let [start, end] = shot.unwrap_or([*timestamp_ms, *timestamp_ms]);
                ("frame", start, end, *timestamp_ms)
            }
            VisualLocation::Transcript {
                start_ms,
                end_ms,
                audio_only: true,
                ..
            } => ("audio", *start_ms, *end_ms, *start_ms),
            VisualLocation::Transcript {
                start_ms, end_ms, ..
            }
            | VisualLocation::VideoSubtitle {
                start_ms, end_ms, ..
            }
            | VisualLocation::ExternalSubtitle {
                start_ms, end_ms, ..
            } => (
                "caption",
                *start_ms,
                *end_ms,
                start_ms.saturating_add(end_ms.saturating_sub(*start_ms) / 2),
            ),
        };
        tx.execute(
            INSERT,
            params![
                object.id,
                path_key(path),
                kind,
                i64::try_from(start)?,
                i64::try_from(end)?,
                i64::try_from(mid)?
            ],
        )?;
        return Ok(());
    }
    let Some(parent) = path.parent() else {
        return Ok(());
    };
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\]\(\s*(<[^>\r\n]+>|[^\s)]+)(?:\s+[^\r\n)]*)?\)").unwrap());
    let markdown = path
        .extension()
        .and_then(|name| name.to_str())
        .is_some_and(|name| {
            name.eq_ignore_ascii_case("md") || name.eq_ignore_ascii_case("markdown")
        });
    let links = LINK
        .captures_iter(if markdown { &object.text } else { "" })
        .map(|item| item.get(1).expect("link target").as_str());
    let attachments = object
        .message
        .iter()
        .flat_map(|item| &item.details.attachments)
        .map(|item| item.export_relative_path.as_str());
    for key in attachments
        .chain(links)
        .take(32)
        .filter_map(|href| reference(parent, href))
    {
        tx.execute(
            "INSERT OR IGNORE INTO media_refs VALUES (?1,?2)",
            params![object.id, key],
        )?;
    }
    Ok(())
}

const NEIGHBORS: &str = "
SELECT target,kind,proof FROM (
 SELECT m.id AS target,'REFERENCES_MEDIA' AS kind,r.id AS proof,0 AS priority,m.start AS distance
 FROM media_refs r JOIN media_objects m USING(path) WHERE r.id=?1 AND m.kind<>'tile'
 UNION ALL
 SELECT r.id,'REFERENCED_BY',r.id,0,0
 FROM media_objects m JOIN media_refs r USING(path) WHERE m.id=?1
 UNION ALL
 SELECT b.id,'ALIGNED_MEDIA',b.id,1,abs(a.mid-b.mid)
 FROM media_objects a JOIN media_objects b ON a.path=b.path
 WHERE a.id=?1 AND ((a.kind='frame' AND b.kind='caption') OR (a.kind='caption' AND b.kind='frame'))
 AND a.start<=b.end AND b.start<=a.end
) JOIN nodes n ON n.id=target
WHERE (?2 IS NULL OR n.source=?2)
ORDER BY priority,distance,target LIMIT 8";

// Filter by evidence kind and scope before LIMIT. Text attached to each
// recording or image is part of the searchable proof of that relationship.
pub(crate) fn targeted(
    parent: &Workspace,
    scope: Option<&str>,
    question: &str,
    kind: TargetKind,
    linked: bool,
) -> Result<Vec<Evidence>> {
    let terms = super::terms(question);
    if terms.is_empty() {
        return Ok(Vec::new());
    }
    let Some(db) = super::connect(parent, false)? else {
        return Ok(Vec::new());
    };
    let mut routes = super::routes(parent, scope)?;
    if scope.is_some_and(|scope| parent.roots().is_ok_and(|roots| roots.contains_key(scope))) {
        routes.insert(String::new(), parent.root.clone());
    }
    let mut words = terms
        .iter()
        .map(|term| format!("\"{term}\""))
        .collect::<BTreeSet<_>>();
    for term in &terms {
        if term.is_ascii() {
            let stem = ["ing", "ed"]
                .into_iter()
                .find_map(|suffix| term.strip_suffix(suffix));
            if let Some(stem) = stem.filter(|stem| stem.len() >= 4) {
                words.insert(format!("\"{stem}\"*"));
            }
        }
    }
    let search = words.into_iter().collect::<Vec<_>>().join(" OR ");
    let role = kind.role();
    let mut candidates = Vec::new();
    let mut ids = BTreeSet::new();
    let mut files = BTreeSet::new();
    let mut proof = |id: String, rank: f64, reference: Option<String>| -> Result<()> {
        if ids.contains(&id) {
            return Ok(());
        }
        let Some(object) = super::proof(&db, &routes, &id)? else {
            return Ok(());
        };
        if files.contains(&object.source.file_id) {
            return Ok(());
        }
        let version = object.source.version;
        let origin = if let Some(ref_id) = reference {
            let Some(anchor) = super::proof(&db, &routes, &ref_id)? else {
                return Ok(());
            };
            Some((ref_id, anchor.source.version))
        } else {
            None
        };
        ids.insert(id.clone());
        files.insert(object.source.file_id.clone());
        let (root, root_version) = origin
            .as_ref()
            .map_or((id.as_str(), version), |(root, v)| (root.as_str(), *v));
        let relation = if origin.is_some() {
            "REFERENCES_MEDIA"
        } else {
            "TARGET_MATCH"
        };
        let mut item = super::evidence(
            root,
            root_version,
            object,
            relation,
            1.0,
            usize::from(origin.is_some()),
        );
        item.score = rank as f32;
        item.method = "targeted-evidence".into();
        if let Some((root, root_version)) = origin {
            item.relation_evidence_id = root.clone();
            item.relation_evidence_version = root_version;
            item.path.push(PathStep {
                from: root.clone(),
                from_version: root_version,
                to: id,
                to_version: version,
                relation: relation.into(),
                evidence_id: root,
                evidence_version: root_version,
            });
        }
        candidates.push(item);
        Ok(())
    };
    // Direct transcript/caption matches are useful even when no chat attachment
    // exists. For frames and images the referencing utterance is the text signal.
    if !kind.visual() {
        let mut stmt = db.prepare(
            "SELECT n.id,bm25(term_index) FROM term_index
            JOIN nodes n ON n.rowid=term_index.rowid LEFT JOIN media_objects m ON m.id=n.id
            WHERE term_index MATCH ?1 AND coalesce(m.kind,'text')=?2
            AND (?3 IS NULL OR n.source=?3) ORDER BY bm25(term_index),n.id LIMIT 20",
        )?;
        let mut rows = stmt.query(params![search, role, scope])?;
        for rank in 0..12 {
            let Some(row) = rows.next()? else { break };
            proof(row.get(0)?, 1.0 / (1 + rank) as f64, None)?;
        }
    }
    if linked && kind != TargetKind::Text {
        let mut stmt = db.prepare(
            "SELECT target.id,r.id FROM term_index
            JOIN nodes anchor ON anchor.rowid=term_index.rowid JOIN media_refs r ON r.id=anchor.id
            JOIN media_objects m ON m.path=r.path AND m.kind=?2 JOIN nodes target ON target.id=m.id
            WHERE term_index MATCH ?1 AND (?3 IS NULL OR anchor.source=?3 AND target.source=?3)
            ORDER BY bm25(term_index),m.path,m.start LIMIT 24",
        )?;
        let mut rows = stmt.query(params![search, role, scope])?;
        for rank in 0..12 {
            let Some(row) = rows.next()? else { break };
            proof(row.get(0)?, 0.88 / (1 + rank) as f64, Some(row.get(1)?))?;
        }
    }
    candidates.sort_by(|a, b| {
        b.score
            .total_cmp(&a.score)
            .then_with(|| a.object_id.cmp(&b.object_id))
    });
    if kind == TargetKind::Audio
        && let Some(first) = candidates.first()
    {
        let mut stmt = db.prepare(
            "SELECT candidate.id FROM media_objects anchor JOIN media_objects candidate
             ON candidate.path=anchor.path AND candidate.kind='audio'
             JOIN nodes n ON n.id=candidate.id
             WHERE anchor.id=?1 AND candidate.id<>anchor.id
             AND candidate.start BETWEEN anchor.start-4000 AND anchor.end+4000
             AND (?2 IS NULL OR n.source=?2)
             ORDER BY abs(candidate.start-anchor.end),candidate.start LIMIT 4",
        )?;
        let rows = stmt.query_map(params![first.object_id, scope], |row| {
            row.get::<_, String>(0)
        })?;
        let mut context = None;
        for row in rows {
            let id = row?;
            let Some(object) = super::proof(&db, &routes, &id)? else {
                continue;
            };
            let body = super::terms(&object.text);
            let overlap = terms.intersection(&body).count();
            if context.as_ref().is_none_or(|(best, _)| overlap > *best) {
                context = Some((overlap, object));
            }
        }
        if let Some((_, object)) = context {
            let id = object.id.clone();
            let version = object.source.version;
            let from = first.object_id.clone();
            let from_version = first.source.version;
            let mut item =
                super::evidence(&from, from_version, object, "ADJACENT_TRANSCRIPT", 0.85, 1);
            item.method = "targeted-evidence".into();
            item.relation_evidence_id = from.clone();
            item.relation_evidence_version = from_version;
            item.path.push(PathStep {
                from: from.clone(),
                from_version,
                to: id,
                to_version: version,
                relation: "ADJACENT_TRANSCRIPT".into(),
                evidence_id: from,
                evidence_version: from_version,
            });
            candidates.insert(1, item);
        }
    }
    candidates.truncate(3);
    Ok(candidates)
}

pub(crate) fn expand(
    parent: &Workspace,
    scope: Option<&str>,
    seeds: &[&Evidence],
    budget: usize,
) -> Result<Vec<Evidence>> {
    let Some(db) = super::connect(parent, false)? else {
        return Ok(Vec::new());
    };
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='media_objects')",
        [],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(Vec::new());
    }
    let mut routes = super::routes(parent, scope)?;
    if scope.is_some_and(|scope| parent.roots().is_ok_and(|roots| roots.contains_key(scope))) {
        routes.insert(String::new(), parent.root.clone());
    }
    let mut seen = seeds
        .iter()
        .map(|seed| seed.object_id.clone())
        .collect::<BTreeSet<_>>();
    let mut query = db.prepare(NEIGHBORS)?;
    let mut results = Vec::new();
    for seed in seeds.iter().take(8) {
        if results.len() >= budget {
            break;
        }
        let id = &seed.object_id;
        let version = seed.source.version;
        // Recheck the current original for both ends. The link database is derived.
        let Some(anchor) = super::proof(&db, &routes, id)? else {
            continue;
        };
        if anchor.source.version != version {
            continue;
        }
        let mut rows = query.query(params![id, scope])?;
        let mut additions = 0;
        while let Some(row) = rows.next()? {
            let target = row.get::<_, String>(0)?;
            if seen.contains(&target) {
                continue;
            }
            let Some(object) = super::proof(&db, &routes, &target)? else {
                continue;
            };
            let relation = row.get_ref(1)?.as_str()?;
            let proof = row.get::<_, String>(2)?;
            let proof_version = if &proof == id {
                version
            } else {
                object.source.version
            };
            let mut steps = if seed.method == "versioned-media-link" {
                seed.path.clone()
            } else {
                Vec::new()
            };
            if steps.iter().any(|step| step.from == target) {
                continue;
            }
            steps.push(PathStep {
                from: id.clone(),
                from_version: version,
                to: target.clone(),
                to_version: object.source.version,
                relation: relation.into(),
                evidence_id: proof.clone(),
                evidence_version: proof_version,
            });
            let first = &steps[0];
            let mut result = super::evidence(
                &first.from,
                first.from_version,
                object,
                relation,
                if relation == "ALIGNED_MEDIA" {
                    0.92
                } else {
                    1.0
                },
                steps.len(),
            );
            result.relation_evidence_id = proof;
            result.relation_evidence_version = proof_version;
            result.method = "versioned-media-link".into();
            result.path = steps;
            seen.insert(target);
            results.push(result);
            additions += 1;
            if additions == 3 || results.len() >= budget {
                break;
            }
        }
    }
    Ok(results)
}
