//! Bounded follow-up for explicit document numbers in hybrid search. An
//! identifier is a search key, never proof of approval or of document status.
use crate::{Workspace, engines::Hit, lexical, model::hash};
use anyhow::{Result, ensure};
use rusqlite::params;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::PathBuf,
};

type Candidate = (PathBuf, i64, Hit);

fn numbers(text: &str) -> impl Iterator<Item = String> + '_ {
    text.split(|c: char| !c.is_ascii_alphanumeric() && c != '-' && c != '_')
        .filter(|s| {
            let Some((prefix, serial)) = s.split_once('-') else {
                return false;
            };
            (2..=16).contains(&prefix.len())
                && prefix.bytes().all(|b| b.is_ascii_alphabetic())
                && (2..=20).contains(&serial.len())
                && serial.bytes().all(|b| b.is_ascii_digit())
        })
        .take(12)
        .map(str::to_ascii_uppercase)
}

pub(super) fn anchors(question: &str) -> Vec<String> {
    numbers(question).take(4).collect()
}

pub(super) fn trace(
    mut candidates: Vec<Candidate>,
    targets: Vec<(PathBuf, i64)>,
    mut frontier: Vec<String>,
    source: Option<String>,
) -> Result<Vec<Candidate>> {
    // Keep the extra work bounded independently of library size. Only the
    // leaves that actually participated in this query can contribute.
    if frontier.is_empty() || targets.len() > 64 {
        return Ok(candidates);
    }
    let single = frontier.len() == 1;
    let mut verified_numbers = BTreeSet::new();
    let mut visited = BTreeSet::new();
    let mut linked = BTreeMap::new();
    let mut bodies = BTreeSet::new();
    let mut checks = 0;
    let base = candidates.first().map_or(0.033, |r| r.2.score);
    for level in 0..=2 {
        frontier.retain(|s| visited.len() < 10 && visited.insert(s.clone()));
        if frontier.is_empty() || checks >= 24 {
            break;
        }
        // FTS tokenizes the hyphen as a separator. Match the phrase, then
        // require the original, unsplit identifier on a verified source.
        let query = frontier
            .iter()
            .map(|s| format!("\"{s}\""))
            .collect::<Vec<_>>()
            .join(" OR ");
        let mut next = Vec::new();
        for (path, generation) in &targets {
            let ws = Workspace::open(path, None, false)?;
            let _lease = ws.reader()?;
            ensure!(
                ws.active()? == Some(*generation),
                "generation changed during reference lookup"
            );
            let db = lexical::reader(&ws.generation_dir(*generation))?;
            let mut stmt = db.prepare("SELECT id FROM chunks WHERE chunks MATCH ?1 AND (?2 IS NULL OR source=?2) ORDER BY rank,id LIMIT 16")?;
            let ids = stmt
                .query_map(params![query, source], |r| r.get::<_, String>(0))?
                .collect::<rusqlite::Result<BTreeSet<_>>>()?;
            if ids.is_empty() {
                continue;
            }
            let roots = ws.roots()?;
            for obj in ws.lookup(*generation, &ids)? {
                if checks >= 24 {
                    break;
                }
                let key = (path.clone(), obj.id.clone());
                if linked.contains_key(&key)
                    || source.as_ref().is_some_and(|s| s != &obj.source.source_id)
                {
                    continue;
                }
                let refs = numbers(&obj.text).collect::<BTreeSet<_>>();
                if !frontier.iter().any(|s| refs.contains(s)) {
                    continue;
                }
                let Some(root) = roots.get(&obj.source.source_id) else {
                    continue;
                };
                checks += 1;
                if ws.verify_source(&obj.source, root).is_err()
                    || !bodies.insert(hash(obj.text.as_bytes()))
                {
                    continue;
                }
                verified_numbers.extend(refs.iter().cloned());
                let mut bridges = false;
                // Large registers and lists of competing orders are not reliable bridges.
                if refs.len() <= 4 {
                    for id in &refs {
                        if !visited.contains(id)
                            && !refs.iter().any(|r| {
                                r != id
                                    && r.split_once('-').map(|p| p.0)
                                        == id.split_once('-').map(|p| p.0)
                            })
                        {
                            bridges = true;
                            next.push(id.clone());
                        }
                    }
                }
                linked.insert(key, (*generation, level, bridges));
            }
            if checks >= 24 {
                break;
            }
        }
        frontier = next;
    }
    // For one verified chain keep competing serials in reserve. Keep
    // evidence mentioning both numbers. File type never proves authority.
    if single && linked.values().any(|&(_, level, _)| level > 0) {
        let mut groups = BTreeMap::<_, BTreeSet<_>>::new();
        for (path, generation, hit) in &candidates {
            if !linked.contains_key(&(path.clone(), hit.id.clone())) {
                groups
                    .entry((path.clone(), *generation))
                    .or_default()
                    .insert(hit.id.clone());
            }
        }
        let mut reserve = BTreeSet::new();
        for ((path, generation), ids) in groups {
            let ws = Workspace::open(&path, None, false)?;
            let _lease = ws.reader()?;
            ensure!(
                ws.active()? == Some(generation),
                "generation changed during reference ranking"
            );
            for obj in ws.lookup(generation, &ids)? {
                if competes(&obj.text, &verified_numbers) {
                    reserve.insert((path.clone(), obj.id));
                }
            }
        }
        for (path, _, hit) in &mut candidates {
            if reserve.contains(&(path.clone(), hit.id.clone())) {
                hit.score *= 0.25;
            }
        }
    }
    // Anchor first, followed by related documents. Preserve the original
    // hybrid order within each tier, including policy and contextual matches.
    for (path, _, hit) in &mut candidates {
        if let Some((_, level, bridges)) = linked.remove(&(path.clone(), hit.id.clone())) {
            hit.score = base + bonus(level, bridges) + hit.score * 0.01;
        }
    }
    for ((path, id), (generation, level, bridges)) in linked {
        candidates.push((
            path,
            generation,
            Hit {
                id,
                score: base + bonus(level, bridges),
            },
        ));
    }
    candidates.sort_by(|a, b| b.2.score.total_cmp(&a.2.score));
    Ok(candidates)
}

fn bonus(level: usize, bridges: bool) -> f32 {
    0.003 * (3 - level) as f32 + if bridges { 0.001 } else { 0.0 }
}

fn competes(text: &str, known: &BTreeSet<String>) -> bool {
    let mut same_series = false;
    for number in numbers(text) {
        if known.contains(&number) {
            return false;
        }
        let prefix = number.split_once('-').unwrap().0;
        same_series |= known.iter().any(|s| s.split_once('-').unwrap().0 == prefix);
    }
    same_series
}

#[test]
fn competing_serials_are_distinct_from_joint_evidence() {
    let known = BTreeSet::from(["DOC-0003".to_owned(), "LOG-12".to_owned()]);
    assert!(competes("DOC-003", &known));
    assert!(competes("LOG-120", &known));
    assert!(!competes("DOC-003 plus LOG-12", &known));
    assert!(!competes("standard STD-12", &known));
}

#[test]
fn require_complete_business_numbers() {
    assert_eq!(
        anchors("查询 po-0004？附上 ABC-25 的手续"),
        ["PO-0004", "ABC-25"]
    );
    assert!(anchors("2026-01-04 A-1 X-42 _PO-14 PO-134a RG-120-4 v1").is_empty());
}
