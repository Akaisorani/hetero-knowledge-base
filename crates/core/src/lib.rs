//! Local knowledge ingestion and explicit cross-engine retrieval (V0.1).
pub mod agent_context;
pub mod domain;
mod archive;
mod work_budget;
pub mod archive_worker;
pub mod backup;
mod chunking;
mod compiled_context;
pub mod cross_graph;
mod decisions;
mod compute;
pub mod embedding;
mod engineering;
pub mod impact;
mod engines;
pub mod facts;
mod graph_weight;
mod guided;
pub mod headings;
mod im;
mod im_sources;
pub mod ingestion;
pub mod scan_policy;
pub mod large_source;
pub mod media;
mod lexical;
mod shard_rank;
mod business_refs;
mod technical;
pub mod model;
pub mod multimodal_search;
mod natural_facts;
pub mod speech;
mod speech_cache;
mod office;
pub mod tables;
pub mod slide;
mod personal;
pub mod plugin_process;
mod preparation;
pub mod proactive;
mod python_imports;
pub mod related;
pub mod replica;
pub mod scoped;
mod store;
pub mod unified;
pub mod vision;
pub mod workspace;

use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
};

use anyhow::{Context, Result, ensure};
use serde::Serialize;

use engines::{Expansion, Link};
use ingestion::canonical;
#[cfg(test)]
use ingestion::ScanOptions;
use model::*;
use store::Workspace;

pub use store::WorkspaceStatus;

mod indexing;
pub use indexing::{IngestReport,active_local_model,ingest,ingest_with_model,ingest_with_ssh,reembed,repair,status};
pub(crate) use indexing::{build_generation,ingest_with_verified_model};

#[derive(Debug, Clone)]
pub struct SearchOptions {
    pub retrieval_mode: RetrievalMode,
    pub source_id: Option<String>,
    pub focus_object: Option<String>,
    pub top_k: usize,
    pub hops: usize,
    pub per_root_budget: usize,
    pub limit: usize,
}
impl Default for SearchOptions {
    fn default() -> Self {
        Self {
            retrieval_mode: RetrievalMode::Vector,
            source_id: None,
            focus_object: None,
            top_k: 10,
            hops: 2,
            per_root_budget: 100,
            limit: 100,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum RetrievalMode {
    Vector,
    Lexical,
    Hybrid,
    Contextual,
    Guided,
    Prepared,
}

impl RetrievalMode {
    pub fn is_guided(self) -> bool {
        matches!(self, Self::Guided | Self::Prepared)
    }
}

impl std::str::FromStr for RetrievalMode {
    type Err = anyhow::Error;
    fn from_str(value: &str) -> Result<Self> {
        match value {
            "vector" => Ok(Self::Vector),
            "lexical" => Ok(Self::Lexical),
            "hybrid" => Ok(Self::Hybrid),
            "contextual" => Ok(Self::Contextual),
            "guided" => Ok(Self::Guided),
            "prepared" => Ok(Self::Prepared),
            _ => anyhow::bail!(
                "retrieval mode must be vector, lexical, hybrid, contextual, guided, or prepared"
            ),
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Evidence {
    pub summary_title: String,
    #[serde(skip_serializing_if="Vec::is_empty")]
    pub domain_fields: Vec<domain::Field>,
    pub root_id: String,
    pub root_version: i64,
    pub object_id: String,
    pub kind: String,
    pub score: f32,
    pub relation: String,
    pub relation_evidence_id: String,
    pub relation_evidence_version: i64,
    pub method: String,
    pub confidence: f64,
    pub depth: usize,
    pub source: SourceRef,
    pub excerpt: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub excerpt_start_byte: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub excerpt_end_byte: Option<usize>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub path: Vec<guided::PathStep>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub preparation: Option<preparation::Preparation>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<preparation::ChatContext>,
}

#[derive(Debug, Serialize)]
pub struct EvidenceBundle {
    pub timings: SearchTimings,
    pub generation: i64,
    pub embedding_model: String,
    pub embedding_dimensions: usize,
    pub test_embedding: bool,
    pub vector_candidates: usize,
    pub lexical_candidates: usize,
    pub retrieval_mode: RetrievalMode,
    pub source_id: Option<String>,
    pub graph_batches: usize,
    pub graph_truncated: bool,
    pub evidence_truncated: bool,
    /// A verified record named another number but no separate matching
    /// evidence was found within the current scope and lookup budget.
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub unresolved_reference: bool,
    pub graph_candidates: usize,
    pub graph_pruned: usize,
    pub missing_objects: Vec<String>,
    pub stale_sources: Vec<String>,
    pub evidence: Vec<Evidence>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub context: Option<compiled_context::Context>,
}

pub async fn search(data: &Path, question: &str, options: SearchOptions) -> Result<EvidenceBundle> {
    if let Some((root, count)) = archive::batch_root()? {
        ensure!(
            canonical(data)? == root && options.hops == 0 && options.source_id.is_none()
                && options.focus_object.is_none(),
            "invalid archive query"
        );
        let leaves = (0..count).map(|i| root.join(format!("leaf-{i}"))).collect();
        return search_partitions(data, leaves, false, question, options, None).await;
    }
    let parent = Workspace::open(data, None, false)?;
    let _lease = parent.reader()?;
    let mut leaves = large_source::leaves(&parent, options.source_id.as_deref())?;
    if !leaves.is_empty() {
        let mut include_base = options.source_id.is_none() && parent.active()?.is_some();
        if let Some(focus) = &options.focus_object {
            if let Some(leaf) = large_source::evidence_leaf(&parent, focus)?.filter(|leaf| leaves.contains(leaf)) {
                leaves = vec![leaf];
                include_base = false;
            } else {
                leaves.clear();
                ensure!(include_base, "graph focus is outside the selected source");
            }
        }
        if options.retrieval_mode == RetrievalMode::Lexical && options.focus_object.is_none() {
            large_source::filter::prune(&parent, options.source_id.as_deref(), question, &mut leaves)?;
        }
        let result = search_partitions(data, leaves, include_base, question, options.clone(), None).await?;
        let mut bundle = cross_graph::enrich(&parent, question, &options, result)?;
        // Leaf workspaces have internal IDs, while the UI and project ACLs use
        // the registered parent ID. Resolve independently before exposing it.
        for hit in &mut bundle.evidence {
            if let Some((_, source)) = large_source::evidence_origin(&parent, &hit.object_id)? {
                hit.source.source_id = source;
            }
            ensure!(options.source_id.as_ref().is_none_or(|id| id == &hit.source.source_id),
                "evidence outside registered source");
        }
        headings::apply(&parent,&mut bundle.evidence)?;
        return Ok(bundle);
    }
    SearchSession::open(data)
        .await?
        .search(question, options)
        .await
}

async fn search_partitions(
    data: &Path,
    leaves: Vec<PathBuf>,
    include_base: bool,
    question: &str,
    options: SearchOptions,
    prepared: Option<(&str, &[f32])>,
) -> Result<EvidenceBundle> {
    let mut best: Vec<(PathBuf, i64, engines::Hit)> = Vec::new();
    let mut diversity=shard_rank::Pool::new(question);
    let mut first = None;
    let mut provider = None;
    let mut query_vector = None;
    let mut visual_query = None;
    let mut model_id = String::new();
    let mut last_error = None;
    let mut counts = (0, 0);
    let mut ranking = SearchTimings::default();
    let targets = include_base
        .then_some(data.to_owned())
        .into_iter()
        .chain(leaves);
    let mut local = options.clone();
    local.source_id = None;
    // Overfetch a bounded set to replace candidates with stale originals.
    let archive_batch = archive::batch_root()?.is_some();
    let candidates = if archive_batch {
        // A missing original fails a pinned read instead of falling back to another hit.
        options.top_k.clamp(1, 100)
    } else {
        options.top_k.saturating_mul(2).clamp(1, 100)
    };
    let anchors = if !archive_batch && local.retrieval_mode == RetrievalMode::Hybrid {
        business_refs::anchors(question)
    } else { Vec::new() };
    let technical = technical::Query::new(question, local.retrieval_mode, archive_batch || !anchors.is_empty());
    let mut indexed = Vec::new();
    for target in targets {
        let mut session = match SearchSession::open(&target).await {
            Ok(session) => session,
            Err(error) => {
                last_error = Some(error);
                continue;
            }
        };
        let current_model = session.view.model_snapshot.model.clone();
        if let Some((model, vector)) = prepared {
            ensure!(
                archive_batch && model == current_model
                    && vector.len() == session.view.model_snapshot.dimensions(),
                "cloud vector profile mismatch"
            );
            session.query_vector = Some((question.to_owned(), vector.to_vec()));
        } else if model_id == current_model {
            session.provider = provider.take();
            session.query_vector = query_vector.take();
        }
        session.visual_query = visual_query.take();
        let result = session.rank(question, &local, !archive_batch).await;
        model_id = current_model;
        provider = session.provider.take();
        query_vector = session.query_vector.take();
        visual_query = session.visual_query.take();
        let (hits, timings, found, _) = match result {
            Ok(rank) => rank,
            Err(error) => {
                last_error = Some(error);
                continue;
            }
        };
        counts.0 += found.0;
        counts.1 += found.1;
        ranking.model_load_ms += timings.model_load_ms;
        ranking.encode_ms += timings.encode_ms;
        ranking.vector_ms += timings.vector_ms;
        ranking.lexical_ms += timings.lexical_ms;
        let generation = session.view.generation;
        if first.is_none() {
            first = Some((target.clone(), generation));
        }
        if !archive_batch && local.retrieval_mode==RetrievalMode::Hybrid {
            if !anchors.is_empty() || technical.is_some() { indexed.push((target.clone(), generation)); }
            diversity.merge(&session.view, target, hits,candidates)?;
            continue;
        }
        best.extend(
            hits.into_iter()
                .map(|hit| (target.clone(), generation, hit)),
        );
        best.sort_by(|a, b| {
            b.2.score
                .total_cmp(&a.2.score)
                .then_with(|| a.2.id.cmp(&b.2.id))
        });
        best.truncate(candidates);
    }
    if !archive_batch && local.retrieval_mode==RetrievalMode::Hybrid { best=diversity.finish(candidates); }
    let mut unresolved_reference = false;
    if !indexed.is_empty() {
        let start = std::time::Instant::now();
        (best, unresolved_reference) = tokio::task::spawn_blocking(move || {
            if let Some(query) = technical {
                return Ok((query.rank(best, indexed, None)?, false));
            }
            business_refs::trace(best, indexed, anchors, None)
        }).await??;
        best.truncate(candidates);
        ranking.lexical_ms += start.elapsed().as_secs_f64() * 1e3;
    }
    let Some(first) = first else {
        return Err(last_error.unwrap_or_else(|| anyhow::anyhow!("no published partition")));
    };
    // Rank with on-disk indexes first. Only finalists can trigger original
    // file verification and graph expansion, regardless of partition count.
    let mut finalists = BTreeMap::<(PathBuf, i64), Vec<engines::Hit>>::new();
    for (target, generation, hit) in best {
        finalists.entry((target, generation)).or_default().push(hit);
    }
    if finalists.is_empty() {
        finalists.entry(first).or_default();
    }

    let mut combined: Option<EvidenceBundle> = None;
    for ((target, generation), hits) in finalists {
        let result = async {
            let session = SearchSession::open(&target).await?;
            ensure!(
                session.view.generation == generation,
                "partition changed during search; retry the query"
            );
            session
                .render(
                    question,
                    local.clone(),
                    hits,
                    SearchTimings::default(),
                    (0, 0),
                )
                .await
        }
        .await;
        match result {
            Ok(mut result) => {
                ranking.evidence_ms += result.timings.evidence_ms;
                if let Some(existing) = &mut combined {
                    existing.graph_batches += result.graph_batches;
                    existing.graph_candidates += result.graph_candidates;
                    existing.graph_pruned += result.graph_pruned;
                    existing.graph_truncated |= result.graph_truncated;
                    existing.test_embedding &= result.test_embedding;
                    existing.missing_objects.append(&mut result.missing_objects);
                    existing.stale_sources.append(&mut result.stale_sources);
                    existing.evidence.append(&mut result.evidence);
                } else {
                    combined = Some(result);
                }
            }
            Err(error) => last_error = Some(error),
        }
    }
    if archive_batch && let Some(error) = last_error.take() {
        return Err(error.context("incomplete archive query"));
    }
    let partial = last_error.is_some();
    let mut combined = combined
        .ok_or_else(|| last_error.unwrap_or_else(|| anyhow::anyhow!("no partition results")))?;
    ensure!(!archive_batch || (combined.stale_sources.is_empty() && combined.missing_objects.is_empty()),
            "incomplete archive evidence");
    combined.evidence.sort_by(|a, b| {
        (a.depth > 0).cmp(&(b.depth > 0))
            .then_with(|| b.score.total_cmp(&a.score))
            .then_with(|| a.object_id.cmp(&b.object_id))
    });
    let mut roots = std::collections::BTreeSet::new();
    combined.evidence.retain(|item| {
        if item.depth == 0 && roots.len() < options.top_k {
            roots.insert(item.object_id.clone())
        } else {
            item.depth > 0 && (roots.contains(&item.root_id) || options.focus_object.as_ref() == Some(&item.root_id))
        }
    });
    let limit = if options.hops == 0 {
        options.top_k.min(options.limit)
    } else {
        options.limit
    };
    combined.evidence_truncated |= combined.evidence.len() > limit || partial;
    combined.evidence.truncate(limit);
    combined.unresolved_reference = unresolved_reference;
    combined.context = None;
    combined.source_id = options.source_id;
    combined.timings = ranking;
    (combined.vector_candidates, combined.lexical_candidates) = counts;
    Ok(combined)
}

/// A sequence of evidence queries on one leased generation. Each query
/// performs its own encoding, authorization and source-version verification.
pub struct SearchSession {
    view: std::sync::Arc<SearchView>,
    provider: Option<embedding::Provider>,
    query_vector: Option<(String, Vec<f32>)>,
    visual_query: Option<(String, Vec<f32>)>,
}
impl SearchSession {
    pub async fn open(data: &Path) -> Result<Self> {
        Ok(Self {
            view: std::sync::Arc::new(SearchView::open(data).await?),
            provider: None,
            query_vector: None,
            visual_query: None,
        })
    }
    pub async fn search(
        &mut self,
        question: &str,
        options: SearchOptions,
    ) -> Result<EvidenceBundle> {
        let (hits, timings, counts, unresolved) = self.rank(question, &options,false).await?;
        let mut result=self.render(question, options, hits, timings, counts).await?;
        result.unresolved_reference = unresolved;
        headings::apply(&self.view.workspace,&mut result.evidence)?;
        Ok(result)
    }

    async fn rank(
        &mut self,
        question: &str,
        options: &SearchOptions,
        across:bool,
    ) -> Result<(Vec<engines::Hit>, SearchTimings, (usize, usize), bool)> {
        let view = &self.view;
        ensure!(
            view.workspace.active()? == Some(view.generation),
            "knowledge generation changed; reopen the search session"
        );
        ensure!(
            !question.trim().is_empty() && question.len() <= 4_096,
            "query must contain 1..4096 bytes"
        );
        ensure!(
            (1..=100).contains(&options.top_k)
                && options.hops <= 3
                && (1..=500).contains(&options.per_root_budget)
                && (1..=1000).contains(&options.limit),
            "invalid query limits"
        );
        let scope = options.source_id.as_deref();
        if let Some(id) = scope {
            ensure!(
                options.hops == 0,
                "source-scoped search requires --hops 0; graph traversal across sources is disabled"
            );
            ensure!(
                view.workspace.roots()?.contains_key(id),
                "source is unknown or disabled"
            );
        }
        let mode = options.retrieval_mode;
        ensure!(
            mode != RetrievalMode::Contextual || options.hops <= 1,
            "contextual search supports zero or one graph hop"
        );
        ensure!(
            options
                .focus_object
                .as_ref()
                .is_none_or(|id| mode.is_guided()
                    && options.hops > 0
                    && !id.is_empty()
                    && id.len() <= 160),
            "an explicit graph focus requires guided graph search"
        );
        let depth = match mode {
            RetrievalMode::Guided | RetrievalMode::Prepared => (6 * options.top_k).clamp(36, 100),
            RetrievalMode::Contextual => (4 * options.top_k).clamp(20, 100),
            RetrievalMode::Hybrid if across => (options.top_k*2).clamp(32,100),
            RetrievalMode::Hybrid => options.top_k.max(20),
            _ => options.top_k,
        };
        let mut timings = SearchTimings::default();
        let vector = if mode != RetrievalMode::Lexical && !view.empty {
            let vector = if let Some((_, vector)) = self
                .query_vector
                .as_ref()
                .filter(|(key, _)| key == question)
            {
                vector.clone()
            } else {
                let provider = self.provider.take();
                let model = view.model_snapshot.clone();
                let text = question.to_owned();
                let (provider, vector, load_ms, encode_ms) =
                    tokio::task::spawn_blocking(move || -> Result<_> {
                        let start = std::time::Instant::now();
                        let mut provider = match provider {
                            Some(p) => p,
                            None => embedding::Provider::open(&model)?,
                        };
                        let load_ms = start.elapsed().as_secs_f64() * 1e3;
                        let encoding = std::time::Instant::now();
                        let vector = provider.embed(&text, true)?;
                        Ok((
                            provider,
                            vector,
                            load_ms,
                            encoding.elapsed().as_secs_f64() * 1e3,
                        ))
                    })
                    .await??;
                self.provider = Some(provider);
                timings.model_load_ms = load_ms;
                timings.encode_ms = encode_ms;
                self.query_vector = Some((question.to_owned(), vector.clone()));
                vector
            };
            let start = std::time::Instant::now();
            let mut hits = engines::vector_neighbors(
                &view
                    .workspace
                    .generation_dir(view.generation)
                    .join("vectors"),
                vector,
                depth,
                &view.model_snapshot,
                scope,
            )
            .await?;
            if mode==RetrievalMode::Hybrid && let Some((_,q))=&self.query_vector {
                if let Err(e)=slide::augment(view,scope,question,q,&mut self.visual_query,&mut hits,depth){
                    eprintln!("Skipped supplemental slide index: {e}");
                }
            }
            timings.vector_ms = start.elapsed().as_secs_f64() * 1e3;
            hits
        } else {
            vec![]
        };
        let start = std::time::Instant::now();
        let (lexical, contextual) = if mode != RetrievalMode::Vector {
            let path = view.workspace.generation_dir(view.generation);
            let root = view.workspace.root.clone();
            let question = question.to_owned();
            let scope = options.source_id.clone();
            let reader = view.reader.clone();
            let definitions = (mode == RetrievalMode::Lexical && technical::bare_identifier(&question))
                .then(|| self.view.clone());
            tokio::task::spawn_blocking(move || {
                let _lease = reader;
                let budget = if definitions.is_some() {depth.max(64)} else {depth};
                let mut literal = lexical::search(&path, &question, budget, scope.as_deref())?;
                if let Some(view) = definitions {
                    technical::definitions_first(&view, &question, &mut literal)?;
                    literal.truncate(depth);
                }
                if let Ok(Some(text)) = agent_context::read_root(&root) {
                    let aliases = domain::alternatives(&text, &question);
                    if !aliases.is_empty() && literal.len() < depth {
                        for mut hit in lexical::search(&path, &aliases, depth, scope.as_deref())? {
                            if !literal.iter().any(|x| x.id == hit.id) {
                                hit.score = 1.0 / (literal.len() + 1) as f32;
                                literal.push(hit);
                                if literal.len() == depth { break }
                            }
                        }
                    }
                }
                let contextual = if mode.is_guided() {
                    lexical::search_context(&path, &question, depth, scope.as_deref())?
                } else {
                    Vec::new()
                };
                Ok::<_, anyhow::Error>((literal, contextual))
            })
            .await??
        } else {
            (Vec::new(), Vec::new())
        };
        timings.lexical_ms = start.elapsed().as_secs_f64() * 1e3;
        let counts = (vector.len(), lexical.len());
        let mut unresolved = false;
        let mut hits = match mode {
            RetrievalMode::Lexical => lexical,
            RetrievalMode::Vector => vector,
            RetrievalMode::Hybrid if across => shard_rank::combine(vector,lexical),
            RetrievalMode::Hybrid => lexical::fuse(&vector, &lexical, depth),
            RetrievalMode::Contextual => lexical::fuse_context(&vector, &lexical, options.top_k),
            RetrievalMode::Guided | RetrievalMode::Prepared => lexical::fuse_rankings(
                &[(&vector, 0.65), (&lexical, 1.0), (&contextual, 0.7)],
                depth,
            ),
        };
        if mode==RetrievalMode::Hybrid {
            shard_rank::refine_hybrid(view,question,&mut hits,across)?;
            if !across {
                let anchors = business_refs::anchors(question);
                let archive = crate::archive::batch_root()?.is_some();
                let technical = technical::Query::new(question, mode, archive || !anchors.is_empty());
                if !archive && (!anchors.is_empty() || technical.is_some()) {
                    let start = std::time::Instant::now();
                    let target = (view.workspace.root.clone(),view.generation);
                    let source = options.source_id.clone();
                    let (rows, gap) = tokio::task::spawn_blocking(move || {
                        let rows = hits.into_iter().map(|h| (target.0.clone(), target.1, h)).collect();
                        if let Some(query) = technical {
                            return Ok((query.rank(rows, vec![target], source)?, false));
                        }
                        business_refs::trace(rows, vec![target], anchors, source)
                    }).await??;
                    hits = rows.into_iter().map(|row| row.2).collect();
                    unresolved = gap;
                    timings.lexical_ms += start.elapsed().as_secs_f64() * 1e3;
                }
                hits.truncate(options.top_k);
            }
        }
        Ok((hits, timings, counts, unresolved))
    }

    async fn render(
        &self,
        question: &str,
        options: SearchOptions,
        hits: Vec<engines::Hit>,
        mut timings: SearchTimings,
        counts: (usize, usize),
    ) -> Result<EvidenceBundle> {
        let view = &self.view;
        let mode = options.retrieval_mode;
        let start = std::time::Instant::now();
        let mut bundle = if mode.is_guided() {
            let view = view.clone();
            let question = question.to_owned();
            tokio::task::spawn_blocking(move || guided::search(&view, &question, hits, options))
                .await??
        } else {
            let technical = technical::Query::new(question, mode, crate::archive::batch_root()?.is_some() || !business_refs::anchors(question).is_empty());
            complete_search(view, hits, options, None, technical.as_ref()).await?
        };
        if let Ok(Some(text)) = agent_context::read_root(&view.workspace.root) {
            for row in &mut bundle.evidence {
                row.domain_fields = domain::fields(&text, &row.excerpt);
            }
        }
        timings.evidence_ms = start.elapsed().as_secs_f64() * 1e3;
        bundle.timings = timings;
        (bundle.vector_candidates, bundle.lexical_candidates) = counts;
        ensure!(
            view.workspace.active()? == Some(view.generation),
            "knowledge generation changed during search; retry the query"
        );
        Ok(bundle)
    }
}

#[derive(Debug, Default, Serialize)]
pub struct SearchTimings {
    model_load_ms: f64,
    encode_ms: f64,
    vector_ms: f64,
    lexical_ms: f64,
    evidence_ms: f64,
}

#[derive(serde::Deserialize, Serialize)]
pub struct MemoryVector {
    pub model: String,
    pub values: Vec<f32>,
}

#[derive(Serialize)]
pub struct MemoryScores {
    pub scores: Vec<f32>,
    pub updated: Vec<Option<MemoryVector>>,
}

/// Reuse vectors only for the current published model and score authorized texts.
pub async fn score_memory_texts(
    data: &Path,
    query: String,
    texts: Vec<String>,
    cached: Vec<Option<MemoryVector>>,
) -> Result<MemoryScores> {
    ensure!(texts.len() == cached.len(), "invalid memory vector count");
    let view = SearchView::open(data).await?;
    tokio::task::spawn_blocking(move || {
        let mut provider = embedding::Provider::open(&view.model_snapshot)?;
        let needle = provider.embed(&query, true)?;
        let model = &view.model_snapshot.model;
        let mut scores = vec![0.;texts.len()];
        let mut updated = Vec::with_capacity(texts.len());
        updated.resize_with(texts.len(),||None);
        let mut missing=Vec::new();
        let score=|values:&[f32]| needle.iter().zip(values).map(|(left,right)|left*right).sum::<f32>();
        for (i, entry) in cached.into_iter().enumerate() {
            if let Some(cached)=entry && cached.model==*model && cached.values.len()==needle.len()
                && cached.values.iter().all(|v|v.is_finite()){
                scores[i]=score(&cached.values);
            }else{ missing.push(i); }
        }
        for chunk in missing.chunks(128) {
            let input=chunk.iter().map(|&i|texts[i].as_str()).collect::<Vec<_>>();
            for (&index,values) in chunk.iter().zip(provider.passages(&input)?){
                scores[index]=score(&values);
                updated[index]=Some(MemoryVector{model:model.clone(),values});
            }
        }
        Ok(MemoryScores { scores, updated })
    })
    .await?
}

struct SearchView {
    workspace: Workspace,
    reader: std::sync::Arc<std::fs::File>,
    generation: i64,
    empty: bool,
    model_snapshot: Snapshot,
}

impl SearchView {
    async fn open(data: &Path) -> Result<Self> {
        let data = data.to_owned();
        tokio::task::spawn_blocking(move || -> Result<_> {
            let workspace = Workspace::open(&data, None, false)?;
            let reader = workspace.reader()?;
            let generation = workspace
                .active()?
                .context("no published index; run ingest or repair")?;
            let (model, local_model, empty) = workspace.search_header(generation)?;
            Ok(Self {
                workspace,
                reader: std::sync::Arc::new(reader),
                generation,
                empty,
                model_snapshot: Snapshot {
                    model,
                    im_scopes: Default::default(),
                    im_history: Default::default(),
                    local_model,
                    files: vec![],
                    edges: vec![],
                },
            })
        })
        .await?
    }

    async fn hits(&self, question: &str, top_k: usize) -> Result<Vec<engines::Hit>> {
        if self.empty {
            return Ok(vec![]);
        }
        engines::vector_search(
            &self
                .workspace
                .generation_dir(self.generation)
                .join("vectors"),
            question,
            top_k,
            &self.model_snapshot,
            None,
        )
        .await
    }
}

async fn complete_search(
    view: &SearchView,
    hits: Vec<engines::Hit>,
    options: SearchOptions,
    control: Option<&unified::Control>,
    technical: Option<&technical::Query>,
) -> Result<EvidenceBundle> {
    let SearchView {
        workspace,
        generation,
        model_snapshot,
        ..
    } = view;
    let generation = *generation;
    let mut expansion = if options.hops == 0 || hits.is_empty() {
        Expansion::default()
    } else {
        let path = workspace.generation_dir(generation).join("graph.lbdb");
        let seeds = hits.iter().map(|h| h.id.clone()).collect::<Vec<_>>();
        let hops = options.hops;
        let budget = options.per_root_budget;
        let reader = view.reader.clone();
        let control = control.cloned();
        let contextual = options.retrieval_mode == RetrievalMode::Contextual;
        tokio::task::spawn_blocking(move || {
            let _lease = reader;
            let deadline = || {
                control
                    .as_ref()
                    .map_or(Ok(5_000), unified::Control::remaining_ms)
            };
            if contextual {
                engines::expand_context(&path, &seeds, deadline)
            } else {
                engines::expand(&path, &seeds, hops, budget, deadline)
            }
        })
        .await??
    };
    expansion.links.extend(hits.iter().map(|h| {
        Link {
            root: h.id.clone(),
            related: h.id.clone(),
            relation: "MATCH".into(),
            evidence: h.id.clone(),
            method: match options.retrieval_mode {
                RetrievalMode::Lexical => "fts5-bm25",
                RetrievalMode::Hybrid => "vector-bm25-rrf",
                RetrievalMode::Contextual => "lexical-weighted-vector-bm25-rrf",
                RetrievalMode::Guided | RetrievalMode::Prepared => {
                    unreachable!("guided search has its own evidence selection")
                }
                RetrievalMode::Vector if model_snapshot.local_model.is_some() => {
                    "local-e5-vector-l2"
                }
                RetrievalMode::Vector => "test-vector-l2",
            }
            .into(),
            confidence: 1.0,
            depth: 0,
        }
    }));
    let ids = expansion
        .links
        .iter()
        .flat_map(|l| [l.related.clone(), l.evidence.clone()])
        .collect::<BTreeSet<_>>();
    let root = workspace.root.clone();
    let reader = view.reader.clone();
    let control = control.cloned();
    let (objects, missing, stale) = tokio::task::spawn_blocking(move || -> Result<_> {
        let _lease = reader;
        let workspace = Workspace::open(&root, None, false)?;
        let roots = workspace.roots()?;
        let objects = workspace.lookup(generation, &ids)?;
        let found = objects
            .iter()
            .map(|o| o.id.clone())
            .collect::<BTreeSet<_>>();
        let missing = ids.difference(&found).cloned().collect::<Vec<_>>();
        let mut checked = BTreeMap::new();
        let mut stale = BTreeSet::new();
        let mut valid = vec![];
        for object in objects {
            if let Some(control) = &control {
                control.remaining_ms()?;
            }
            let is_valid = *checked
                .entry(object.source.file_id.clone())
                .or_insert_with(|| {
                    let Some(root) = roots.get(&object.source.source_id) else {
                        return false;
                    };
                    workspace.verify_source(&object.source, root).is_ok()
                });
            if is_valid {
                valid.push(object);
            } else {
                stale.insert(object.source.path);
            }
        }
        Ok((valid, missing, stale.into_iter().collect::<Vec<_>>()))
    })
    .await??;
    let valid_ids = objects
        .iter()
        .map(|o| o.id.as_str())
        .collect::<BTreeSet<_>>();
    // No graph result may inherit a score from a stale or unauthorized root/evidence.
    let links = expansion
        .links
        .iter()
        .filter(|l| valid_ids.contains(l.root.as_str()) && valid_ids.contains(l.evidence.as_str()))
        .cloned()
        .collect::<Vec<_>>();
    let mut joined = engines::join(&hits, &links, &objects).await?;
    if options.retrieval_mode == RetrievalMode::Contextual {
        // Preserve direct evidence, and give a bounded number of positions to verified context.
        let mut seen = BTreeSet::new();
        let (mut direct, mut context): (Vec<_>, Vec<_>) =
            joined.into_iter().partition(|row| row.2 == "MATCH");
        direct.retain(|row| seen.insert(row.1.clone()));
        context.retain(|row| seen.insert(row.1.clone()));
        let reserved = (options.limit / 3)
            .max(1)
            .min(options.limit - 1)
            .min(context.len());
        let tail = direct.split_off(direct.len().min(options.limit - reserved));
        direct.extend(context.into_iter().take(reserved));
        direct.extend(tail);
        joined = direct;
    }
    let metadata = objects
        .iter()
        .map(|o| (o.id.as_str(), o))
        .collect::<BTreeMap<_, _>>();
    let by_link = links
        .iter()
        .map(|l| {
            (
                (l.root.as_str(), l.related.as_str(), l.relation.as_str()),
                l,
            )
        })
        .collect::<BTreeMap<_, _>>();
    let evidence_truncated = joined.len() > options.limit;
    let mut evidence = vec![];
    for (root, id, relation, score) in joined.into_iter().take(options.limit) {
        let object = metadata[id.as_str()];
        let link = by_link[&(root.as_str(), id.as_str(), relation.as_str())];
        let span = technical.and_then(|q| q.excerpt(object));
        evidence.push(Evidence {
            summary_title: crate::headings::label(object),
            domain_fields: Vec::new(),
            root_version: metadata[root.as_str()].source.version,
            root_id: root,
            object_id: id,
            kind: object.kind.clone(),
            score,
            relation,
            relation_evidence_id: link.evidence.clone(),
            relation_evidence_version: metadata[link.evidence.as_str()].source.version,
            method: link.method.clone(),
            confidence: link.confidence,
            depth: link.depth,
            source: object.source.clone(),
            excerpt: span.as_ref().map(|r| object.text[r.clone()].to_owned())
                .unwrap_or_else(|| object.text.chars().take(600).collect()),
            excerpt_start_byte: span.as_ref().map(|r| r.start),
            excerpt_end_byte: span.map(|r| r.end),
            path: Vec::new(),
            preparation: None,
            message: preparation::chat_context(object),
        });
    }
    Ok(EvidenceBundle {
        unresolved_reference: false,
        timings: SearchTimings::default(),
        generation,
        embedding_model: model_snapshot.model.clone(),
        embedding_dimensions: model_snapshot.dimensions(),
        test_embedding: model_snapshot.local_model.is_none(),
        vector_candidates: hits.len(),
        lexical_candidates: 0,
        retrieval_mode: options.retrieval_mode,
        source_id: options.source_id,
        graph_batches: expansion.batches,
        graph_truncated: expansion.truncated,
        evidence_truncated,
        graph_candidates: expansion.links.iter().filter(|link| link.depth > 0).count(),
        graph_pruned: 0,
        missing_objects: missing,
        stale_sources: stale,
        evidence,
        context: None,
    })
}

#[cfg(test)]
mod tests;
