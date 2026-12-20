//! Seeded weighted search over a bounded, verified view of the native graph.
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, ensure};
use serde::Serialize;

use crate::{
    Evidence, Object, RetrievalMode, SearchOptions, SearchSession, SearchView, SourceRef, engines,
    graph_weight::strength, model::hash,
};

const NODE_LIMIT: usize = 512;
const EDGE_LIMIT: usize = 4096;
const RESTART: f64 = 0.25;
const PAGE_BYTES: usize = 56 * 1024;

#[derive(Debug, Clone, Serialize)]
pub struct Options {
    pub retrieval_mode: RetrievalMode,
    pub threshold: f64,
    pub top_k: usize,
    pub page_size: usize,
    pub direct_limit: usize,
    #[serde(skip)]
    pub cursor: Option<String>,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            retrieval_mode: RetrievalMode::Vector,
            threshold: 0.005,
            top_k: 20,
            page_size: 5,
            direct_limit: 3,
            cursor: None,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Step {
    pub from_id: String,
    pub from_version: i64,
    pub to_id: String,
    pub to_version: i64,
    pub relation: String,
    pub method: String,
    pub confidence: f64,
    pub weight: f64,
    pub evidence_id: String,
    pub evidence_version: i64,
}

#[derive(Debug, Serialize)]
pub struct Hit {
    pub summary_title: String,
    pub object_id: String,
    pub kind: String,
    pub score: f64,
    pub source: SourceRef,
    pub excerpt: String,
    pub path: Vec<Step>,
}

#[derive(Debug, Serialize)]
pub struct Page {
    pub generation: i64,
    pub test_embedding: bool,
    pub matches: Vec<Evidence>,
    pub related: Vec<Hit>,
    pub next_cursor: Option<String>,
    pub graph_truncated: bool,
}

#[derive(Debug)]
pub struct CursorExpired;
impl std::fmt::Display for CursorExpired {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("related cursor expired; search again")
    }
}
impl std::error::Error for CursorExpired {}

pub async fn search(data: &Path, question: &str, options: Options) -> Result<Page> {
    ensure!(
        (0.0..=1.0).contains(&options.threshold)
            && (1..=100).contains(&options.top_k)
            && (1..=20).contains(&options.page_size)
            && (1..=8).contains(&options.direct_limit),
        "invalid related search options"
    );
    let mut session = SearchSession::open(data).await?;
    let seeds = session
        .search(
            question,
            SearchOptions {
                retrieval_mode: options.retrieval_mode,
                top_k: 8,
                limit: 8,
                hops: 0,
                ..Default::default()
            },
        )
        .await?;
    let owned: Vec<_> = seeds
        .evidence
        .iter()
        .map(|item| (item.object_id.clone(), f64::from(item.score)))
        .collect();
    let view = session.view;
    let (mut hits, graph_truncated) =
        tokio::task::spawn_blocking(move || rank(&view, &owned)).await??;
    hits.retain(|item| item.score >= options.threshold);
    hits.truncate(options.top_k);
    // Recompute against the current authorization and evidence on every pull. The
    // fingerprint pins both ranking and explanation, without serving stored text.
    let fingerprint = hash(&serde_json::to_vec(&(
        "related-v2",
        seeds.generation,
        question,
        &options,
        &seeds.evidence,
        &hits,
        graph_truncated,
    ))?);
    let offset = match options.cursor.as_deref() {
        None => 0,
        Some(cursor) => {
            let (hash, offset) = cursor.split_once(':').context("invalid related cursor")?;
            if hash != fingerprint {
                return Err(CursorExpired.into());
            }
            let offset: usize = offset.parse().context("invalid related cursor offset")?;
            ensure!(
                offset > 0 && offset < hits.len(),
                "invalid related cursor offset"
            );
            offset
        }
    };
    let mut end = offset;
    let mut size = 0;
    for hit in hits.iter().skip(offset).take(options.page_size) {
        let bytes = serde_json::to_vec(hit)?.len();
        if end > offset && size + bytes > PAGE_BYTES {
            break;
        }
        size += bytes;
        end += 1;
    }
    let next_cursor = (end < hits.len()).then(|| format!("{fingerprint}:{end}"));
    Ok(Page {
        generation: seeds.generation,
        test_embedding: seeds.test_embedding,
        matches: if offset == 0 {
            seeds.evidence.into_iter().take(options.direct_limit).collect()
        } else {
            Vec::new()
        },
        related: hits.drain(offset..end).collect(),
        next_cursor,
        graph_truncated,
    })
}

pub(super) struct Verified<'a> {
    view: &'a SearchView,
    roots: BTreeMap<String, std::path::PathBuf>,
    objects: BTreeMap<String, Option<Object>>,
    files: BTreeMap<(String,Option<(String,String)>), bool>,
}

impl<'a> Verified<'a> {
    pub(super) fn new(view: &'a SearchView) -> Result<Self> {
        Ok(Self {
            view,
            roots: view.workspace.roots()?.into_iter().collect(),
            objects: BTreeMap::new(),
            files: BTreeMap::new(),
        })
    }

    pub(super) fn load(&mut self, ids: BTreeSet<String>) -> Result<()> {
        let missing = ids
            .into_iter()
            .filter(|id| !self.objects.contains_key(id))
            .collect();
        for object in self.view.workspace.lookup(self.view.generation, &missing)? {
            let source = &object.source;
            let companion=source.visual.as_ref().and_then(crate::model::VisualLocation::companion)
                .map(|(name,digest)|(name.into(),digest.into()));
            let valid = *self.files.entry((source.file_id.clone(),companion)).or_insert_with(|| {
                self.roots
                    .get(&source.source_id)
                    .is_some_and(|root| self.view.workspace.verify_source(source, root).is_ok())
            });
            self.objects
                .insert(object.id.clone(), valid.then_some(object));
        }
        for id in missing {
            self.objects.entry(id).or_insert(None);
        }
        Ok(())
    }

    pub(super) fn get(&self, id: &str) -> Option<&Object> {
        self.objects.get(id).and_then(Option::as_ref)
    }
}

type Neighbors = BTreeMap<String, BTreeMap<String, f64>>;

fn rank(view: &SearchView, seeds: &[(String, f64)]) -> Result<(Vec<Hit>, bool)> {
    if seeds.is_empty() {
        return Ok((Vec::new(), false));
    }
    let deadline = Instant::now() + Duration::from_secs(5);
    let workspace = &view.workspace;
    let mut verified = Verified::new(view)?;
    let start: BTreeSet<_> = seeds.iter().map(|(id, _)| id.clone()).collect();
    verified.load(start.clone())?;
    let mut frontier = start
        .into_iter()
        .filter(|id| verified.get(id).is_some())
        .collect::<BTreeSet<_>>();
    let mut seen = frontier.clone();
    let mut links = BTreeMap::<(String, String), Step>::new();
    let mut processed = BTreeSet::new();
    let mut neighbors = Neighbors::new();
    let mut truncated = false;
    let db = engines::graph(
        &workspace.generation_dir(view.generation).join("graph.lbdb"),
        true,
    )?;
    let conn = lbug::Connection::new(&db)?;
    let mut stmt = conn.prepare(
        "MATCH (a:Object)-[e:Link]-(b:Object) WHERE a.id IN $ids
         RETURN a.id,b.id,e.relation,e.evidence,e.method,e.confidence
         ORDER BY CASE e.relation WHEN 'CONTAINS' THEN 0 WHEN 'DEFINED_IN' THEN 0
           WHEN 'NEXT_MESSAGE' THEN 1 WHEN 'PREVIOUS_MESSAGE' THEN 1
           WHEN 'MENTIONS' THEN 2 WHEN 'IN_THREAD' THEN 2 ELSE 3 END DESC,
           e.confidence DESC,a.id,b.id,e.relation,e.evidence,e.method LIMIT 4097",
    )?;
    while !frontier.is_empty() {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() || processed.len() >= EDGE_LIMIT {
            truncated = true;
            break;
        }
        conn.set_query_timeout(left.as_millis().max(1) as u64);
        let ids = frontier.iter().cloned().map(lbug::Value::String).collect();
        let query = conn.execute(
            &mut stmt,
            vec![("ids", lbug::Value::List(lbug::LogicalType::String, ids))],
        )?;
        let mut edges = Vec::new();
        for (index, row) in query.enumerate() {
            if index == EDGE_LIMIT {
                truncated = true;
                break;
            }
            let [
                lbug::Value::String(from),
                lbug::Value::String(to),
                lbug::Value::String(relation),
                lbug::Value::String(evidence),
                lbug::Value::String(method),
                lbug::Value::Double(confidence),
            ] = row.as_slice()
            else {
                anyhow::bail!("unexpected related graph schema");
            };
            if from != to && strength(relation, *confidence) > 0.0 {
                edges.push((
                    from.clone(),
                    to.clone(),
                    relation.clone(),
                    evidence.clone(),
                    method.clone(),
                    *confidence,
                ));
            }
        }
        let requested = edges
            .iter()
            .flat_map(|(_, to, _, evidence, _, _)| [to.clone(), evidence.clone()])
            .collect();
        verified.load(requested)?;
        let mut next = BTreeSet::new();
        edges.sort_by(|a, b| strength(&b.2, b.5).total_cmp(&strength(&a.2, a.5)));
        for (from, to, relation, evidence, method, confidence) in edges {
            let Some(proof) = verified.get(&evidence) else {
                continue;
            };
            let (Some(source), Some(target)) = (verified.get(&from), verified.get(&to)) else {
                continue;
            };
            if !frontier.contains(&from) {
                continue;
            }
            let key = if from < to {
                (from.clone(), to.clone())
            } else {
                (to.clone(), from.clone())
            };
            if processed.len() >= EDGE_LIMIT && !processed.contains(&key) {
                truncated = true;
                break;
            }
            if !seen.contains(&to) {
                if seen.len() >= NODE_LIMIT {
                    truncated = true;
                    continue;
                }
                seen.insert(to.clone());
                next.insert(to.clone());
            }
            processed.insert(key);
            let weight = strength(&relation, confidence);
            for (src, dst) in [(source, target), (target, source)] {
                let slot = neighbors
                    .entry(src.id.clone())
                    .or_default()
                    .entry(dst.id.clone())
                    .or_default();
                if weight > *slot {
                    *slot = weight;
                    links.insert(
                        (src.id.clone(), dst.id.clone()),
                        Step {
                            from_id: src.id.clone(),
                            from_version: src.source.version,
                            to_id: dst.id.clone(),
                            to_version: dst.source.version,
                            relation: relation.clone(),
                            method: method.clone(),
                            confidence,
                            weight,
                            evidence_id: evidence.clone(),
                            evidence_version: proof.source.version,
                        },
                    );
                }
            }
        }
        frontier = next;
    }
    ensure!(
        workspace.active()? == Some(view.generation) && workspace.roots()? == verified.roots,
        "knowledge generation or sources changed; search again"
    );
    let seed_weights: BTreeMap<_, _> = seeds
        .iter()
        .filter(|(id, _)| verified.get(id).is_some())
        .map(|(id, score)| (id.clone(), score.max(1.0e-9)))
        .collect();
    let parents = strongest_paths(&neighbors, seed_weights.clone());
    let scores = walk(&neighbors, seed_weights);
    let mut results = Vec::new();
    for (id, score) in scores {
        let Some(item) = verified.get(&id) else {
            continue;
        };
        // File and conversation containers can connect evidence, but their
        // adjacency alone is insufficient to present them as related entities.
        if !parents.contains_key(&id)
            || item.text.trim().is_empty()
            || matches!(item.kind.as_str(), "file" | "conversation")
        {
            continue;
        }
        let mut path = Vec::new();
        let mut at = &id;
        while let Some(from) = parents.get(at) {
            let step = &links[&(from.clone(), at.clone())];
            path.push(step.clone());
            at = from;
        }
        path.reverse();
        results.push(Hit {
            summary_title: crate::headings::label(item),
            object_id: id,
            kind: item.kind.clone(),
            score,
            source: item.source.clone(),
            excerpt: item.text.chars().take(600).collect(),
            path,
        });
    }
    results.sort_by(|a, b| {
        b.score
            .total_cmp(&a.score)
            .then_with(|| a.object_id.cmp(&b.object_id))
    });
    Ok((results, truncated))
}

fn walk(neighbors: &Neighbors, mut seeds: BTreeMap<String, f64>) -> BTreeMap<String, f64> {
    let total = seeds.values().sum::<f64>();
    seeds.values_mut().for_each(|w| *w /= total);
    let mut scores = seeds.clone();
    let degrees: BTreeMap<_, f64> = neighbors
        .iter()
        .map(|(id, edges)| (id, edges.values().sum()))
        .collect();
    for _ in 0..100 {
        let unused = scores
            .iter()
            .map(|(id, score)| score * (1.0 - degrees.get(id).copied().unwrap_or(0.0).min(1.0)))
            .sum::<f64>();
        let restart = RESTART + (1. - RESTART) * unused;
        let mut next = seeds
            .iter()
            .map(|(id, w)| (id.clone(), w * restart))
            .collect::<BTreeMap<_, _>>();
        for (from, score) in &scores {
            if let Some(edges) = neighbors.get(from) {
                let mass = (1. - RESTART) * score / degrees[from].max(1.0);
                for (target, weight) in edges {
                    *next.entry(target.clone()).or_default() += mass * weight;
                }
            }
        }
        let error: f64 = next
            .iter()
            .map(|(id, weight)| (weight - scores.get(id).unwrap_or(&0.)).abs())
            .sum();
        scores = next;
        if error < 1e-10 {
            break;
        }
    }
    scores
}

fn strongest_paths(
    neighbors: &Neighbors,
    mut pending: BTreeMap<String, f64>,
) -> BTreeMap<String, String> {
    let mut parents = BTreeMap::new();
    let mut settled = pending.keys().cloned().collect::<BTreeSet<_>>();
    while let Some((id, score)) = pending
        .iter()
        .max_by(|a, b| a.1.total_cmp(b.1))
        .map(|(id, score)| (id.clone(), *score))
    {
        pending.remove(&id);
        settled.insert(id.clone());
        if let Some(links) = neighbors.get(&id) {
            let total = links.values().sum::<f64>().max(1.0);
            for (to, weight) in links {
                if settled.contains(to) {
                    continue;
                }
                let arrival = score * (1.0 - RESTART) * weight / total;
                let best = pending.entry(to.clone()).or_default();
                if arrival > *best {
                    *best = arrival;
                    parents.insert(to.clone(), id.clone());
                }
            }
        }
    }
    parents
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strong_three_edge_path_outranks_weak_neighbor() {
        let mut graph = Neighbors::new();
        for (a, b, w) in [
            ("design", "code", 0.95),
            ("code", "decision", 0.90),
            ("decision", "test", 0.90),
            ("design", "wording", 0.15),
        ] {
            graph.entry(a.into()).or_default().insert(b.into(), w);
            graph.entry(b.into()).or_default().insert(a.into(), w);
        }
        let scores = walk(&graph, BTreeMap::from([("design".into(), 1.0)]));
        assert!(scores["test"] > 0.05 && scores["wording"] < 0.05);
        assert!((scores.values().sum::<f64>() - 1.0).abs() < 1e-9);
    }

    #[test]
    fn a_lone_weak_edge_does_not_get_full_mass_and_paths_choose_strong_proof() {
        let edge = |weight| {
            BTreeMap::from([
                ("a".to_owned(), BTreeMap::from([("b".to_owned(), weight)])),
                ("b".to_owned(), BTreeMap::from([("a".to_owned(), weight)])),
            ])
        };
        let seeds = BTreeMap::from([("a".into(), 1.0)]);
        assert!(walk(&edge(0.15), seeds.clone())["b"] < 0.11);
        assert!(walk(&edge(1.0), seeds.clone())["b"] > 0.42);
        let graph = BTreeMap::from([
            (
                "a".into(),
                BTreeMap::from([("b".into(), 0.1), ("c".into(), 0.9)]),
            ),
            ("c".into(), BTreeMap::from([("b".into(), 0.9)])),
        ]);
        assert_eq!(strongest_paths(&graph, seeds)["b"], "c");
    }
}
