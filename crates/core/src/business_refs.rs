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
                && serial.bytes().any(|b| b.is_ascii_digit())
                && serial.bytes().all(|b| b.is_ascii_alphanumeric())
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
) -> Result<(Vec<Candidate>, bool)> {
    // Keep the extra work bounded independently of library size. Only the
    // leaves that actually participated in this query can contribute.
    if frontier.is_empty() || targets.len() > 64 {
        return Ok((candidates, false));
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
                // One parent may enumerate several children of the same
                // type. Never expand an ambiguous list of sibling parents.
                let children = children(&refs, &frontier, &visited);
                let priority = reference_priority(&refs, &frontier, !children.is_empty());
                verified_numbers.extend(refs.iter().filter(|id| visited.contains(*id)).cloned());
                verified_numbers.extend(children.iter().cloned());
                next.extend(children);
                linked.insert(key, (*generation, level, priority));
            }
            if checks >= 24 {
                break;
            }
        }
        frontier = next;
    }
    // For one verified chain keep competing serials in reserve. Keep
    // evidence mentioning both numbers. File type never proves authority.
    let chain = single && verified_numbers.len() > 1;
    let unresolved = chain && !linked.values().any(|&(_, level, _)| level > 0);
    if chain {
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
                if competes(&obj.text, &verified_numbers)
                    || (unresolved && only_other_numbers(&obj.text, &verified_numbers))
                {
                    reserve.insert((path.clone(), obj.id));
                }
            }
        }
        candidates.retain_mut(|(path, _, hit)| {
            if reserve.contains(&(path.clone(), hit.id.clone())) {
                // With no corroborating record, do not fill unused slots with
                // unrelated numbered documents just because the corpus is small.
                if unresolved {
                    return false;
                }
                hit.score *= 0.25;
            }
            true
        });
    }
    // Anchor first, followed by related documents. Preserve the original
    // hybrid order within each tier, including policy and contextual matches.
    for (path, _, hit) in &mut candidates {
        if let Some((_, level, priority)) = linked.remove(&(path.clone(), hit.id.clone())) {
            hit.score = base + bonus(level, priority) + hit.score * 0.01;
        }
    }
    for ((path, id), (generation, level, priority)) in linked {
        candidates.push((
            path,
            generation,
            Hit {
                id,
                score: base + bonus(level, priority),
            },
        ));
    }
    candidates.sort_by(|a, b| b.2.score.total_cmp(&a.2.score));
    Ok((candidates, unresolved))
}

fn series(id: &str) -> &str {
    id.split_once('-').map_or(id, |(prefix, _)| prefix)
}

fn children(
    refs: &BTreeSet<String>,
    frontier: &[String],
    visited: &BTreeSet<String>,
) -> Vec<String> {
    if refs.len() > 4 {
        return Vec::new();
    }
    // The matched parent must be unique within its own series. A register
    // listing multiple purchase orders cannot assign a receipt to just one.
    let parents: Vec<_> = frontier.iter().filter(|id| refs.contains(*id)).collect();
    if parents.len() != 1
        || refs
            .iter()
            .filter(|id| series(id) == series(parents[0]))
            .count()
            != 1
    {
        return Vec::new();
    }
    refs.iter()
        .filter(|id| !visited.contains(*id))
        .cloned()
        .collect()
}

fn only_other_numbers(text: &str, known: &BTreeSet<String>) -> bool {
    let mut refs = numbers(text).peekable();
    refs.peek().is_some() && refs.all(|id| !known.contains(&id))
}

// A follow-up can match both the instance and its change ticket. Retain
// other tickets for context, but do not let their extra links outrank it.
// This affects ranking only: a joint hit still cannot expand two parents.
fn reference_priority(refs: &BTreeSet<String>, frontier: &[String], bridges: bool) -> i8 {
    if frontier.len() > 1 {
        let matches = frontier
            .iter()
            .filter(|id| refs.contains(*id))
            .map(|id| series(id))
            .collect::<BTreeSet<_>>();
        if matches.len() >= 2 {
            return 2;
        }
        if refs.iter().any(|id| {
            !frontier.contains(id) && frontier.iter().any(|known| series(known) == series(id))
        }) {
            return -1;
        }
    }
    i8::from(bridges)
}

fn bonus(level: usize, priority: i8) -> f32 {
    0.004 * (3 - level) as f32 + f32::from(priority) * 0.001
}

#[test]
fn joint_references_precede_a_different_ticket_for_the_same_instance() {
    let frontier = anchors("NODE-018 JOB-44");
    let rank = |s, bridge| {
        bonus(
            1,
            reference_priority(&numbers(s).collect(), &frontier, bridge),
        )
    };
    assert!(rank("NODE-018 JOB-44", false) > rank("NODE-018 LOG-33", true));
    assert!(rank("NODE-018", false) > rank("NODE-018 JOB-43", true));
    assert!(bonus(0, -1) > rank("NODE-018 JOB-44", false));
}

fn competes(text: &str, known: &BTreeSet<String>) -> bool {
    let mut same_series = false;
    for number in numbers(text) {
        if known.contains(&number) {
            return false;
        }
        let prefix = series(&number);
        same_series |= known.iter().any(|s| series(s) == prefix);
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
    assert!(anchors("2026-01-04 A-1 X-42 _PO-14 PO-abcd RG-120-4 v1").is_empty());
}

#[test]
fn follow_sibling_children_only_with_unique_parent() {
    let parent = anchors("JOB-P9");
    let visited = BTreeSet::from(["JOB-P9".to_owned()]);
    let children_ids = numbers("JOB-P9: PART-072A and PART-72A").collect();
    assert_eq!(
        children(&children_ids, &parent, &visited),
        ["PART-072A", "PART-72A"]
    );
    let register = numbers("JOB-P9 JOB-P8 PART-72A").collect();
    assert!(children(&register, &parent, &visited).is_empty());
    assert!(only_other_numbers("JOB-P90", &visited));
    assert!(!only_other_numbers("general policy", &visited));
    assert!(!only_other_numbers("JOB-P90 replaces JOB-P9", &visited));
}
