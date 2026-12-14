//! Bounded multimodal retrieval over existing local knowledge indexes.
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
};

use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};

use crate::{
    Evidence, RetrievalMode, SearchOptions, compiled_context, cross_graph::media_links,
    model::VisualLocation, store::Workspace, vision,
};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Graph {
    Off,
    Media,
    All,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TargetKind {
    Text,
    Audio,
    Video,
    Image,
    Caption,
}

impl TargetKind {
    pub(crate) fn role(self) -> &'static str {
        match self {
            Self::Text => "text",
            Self::Audio => "audio",
            Self::Video => "frame",
            Self::Image => "image",
            Self::Caption => "caption",
        }
    }

    pub fn visual(self) -> bool {
        matches!(self, Self::Image | Self::Video)
    }
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct Target {
    pub kind: TargetKind,
    pub query: String,
}

#[derive(Default, Serialize)]
pub struct Stats {
    pub text: usize,
    pub visual: usize,
    pub media_graph: usize,
    pub knowledge_graph: usize,
    pub second_pass: usize,
    pub target_searches: usize,
    pub target_candidates: usize,
    pub target_visual_searches: usize,
    pub llm_calls: usize,
    pub protected: usize,
    pub vision_status: &'static str,
    pub rerank_status: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rerank_issue: Option<&'static str>,
}

pub struct Pool {
    pub candidates: Vec<Evidence>,
    pub protected: usize,
    pub stats: Stats,
    pinned: BTreeSet<usize>,
    generation: i64,
    context: Option<compiled_context::Context>,
}

#[derive(Serialize)]
pub struct Output {
    pub generation: i64,
    pub evidence: Vec<Evidence>,
    pub stats: Stats,
    pub context: compiled_context::Context,
}

// A shot and its caption are separate evidence. Crops of one image are not.
fn key(item: &Evidence) -> (&str, u64, u8) {
    match &item.source.visual {
        Some(VisualLocation::Image { .. }) => (&item.source.file_id, 0, 1),
        Some(VisualLocation::VideoFrame {
            timestamp_ms, shot, ..
        }) => (
            &item.source.file_id,
            shot.map_or(*timestamp_ms, |range| range[0]),
            2,
        ),
        _ => (&item.object_id, 0, 0),
    }
}

fn unique(candidates: Vec<Evidence>) -> Vec<Evidence> {
    let mut seen = BTreeSet::new();
    candidates
        .into_iter()
        .filter(|item| {
            let (id, offset, kind) = key(item);
            seen.insert((id.to_owned(), offset, kind))
        })
        .collect()
}

pub async fn collect(
    data: &Path,
    question: &str,
    scope: Option<&str>,
    limit: usize,
    graph: Graph,
    model: Option<(PathBuf, vision::Profile)>,
) -> Result<Pool> {
    ensure!(
        (1..=30).contains(&limit),
        "multimodal top-k must be in 1..30"
    );
    let parent = Workspace::open(data, None, false)?;
    let _lease = parent.reader()?;
    if graph != Graph::Off {
        media_links::initialize(&parent)?;
    }
    let count = (limit * 3).clamp(12, 24);
    let source_id = scope.map(str::to_owned);
    let text = crate::search(
        data,
        question,
        SearchOptions {
            retrieval_mode: RetrievalMode::Prepared,
            source_id: source_id.clone(),
            top_k: count,
            hops: usize::from(graph == Graph::All && scope.is_none()),
            per_root_budget: 3,
            limit: count + 10,
            ..SearchOptions::default()
        },
    )
    .await?;
    let (direct, knowledge): (Vec<_>, Vec<_>) =
        text.evidence.into_iter().partition(|item| item.depth == 0);
    let mut stats = Stats {
        text: direct.len(),
        knowledge_graph: knowledge.len(),
        vision_status: "no_index",
        rerank_status: "off",
        ..Stats::default()
    };
    let mut visual = Vec::new();
    if let Some((model, profile)) = model
        && vision::has_index(&parent, scope, profile)?
    {
        let data = data.to_owned();
        let query = question.to_owned();
        match tokio::task::spawn_blocking(move || {
            vision::search(&data, &model, &query, source_id.as_deref(), count, profile)
        })
        .await?
        {
            Ok(rows) => {
                visual = rows.evidence;
                stats.visual = visual.len();
                stats.vision_status = "ready";
            }
            Err(_) => stats.vision_status = "unavailable",
        }
    }
    let media = if graph != Graph::Off {
        // Only the strongest roots start expansion. Weak matches should not multiply.
        let seeds = direct
            .iter()
            .take(3)
            .chain(visual.iter().take(2))
            .collect::<Vec<_>>();
        media_links::expand(&parent, scope, &seeds, 12)?
    } else {
        Vec::new()
    };
    stats.media_graph = media.len();

    let mut direct = direct.into_iter();
    let mut visual = visual.into_iter();
    // Hold a direct hit from each available branch. Use a small evidence budget for
    // proven links, then fill by branch rank. Existing text-only search is unchanged.
    let anchors = unique(direct.next().into_iter().chain(visual.next()).collect());
    let protected = anchors.len();
    let mut ordered = anchors;
    let mut media = media.into_iter();
    let reserve = if limit >= 4 { (limit / 3).min(3) } else { 0 };
    let mut selected = ordered
        .iter()
        .map(|item| {
            let (id, offset, kind) = key(item);
            (id.to_owned(), offset, kind)
        })
        .collect::<BTreeSet<_>>();
    let mut reserved_files = BTreeSet::new();
    let mut deferred = Vec::new();
    while ordered.len() < protected + reserve {
        let Some(item) = media.next() else { break };
        let (id, offset, kind) = key(&item);
        if selected.contains(&(id.to_owned(), offset, kind)) {
            continue;
        }
        if reserved_files.insert(item.source.file_id.clone()) {
            selected.insert((id.to_owned(), offset, kind));
            ordered.push(item);
        } else {
            deferred.push(item);
        }
    }
    let mut knowledge = knowledge.into_iter();
    let mut pairs = 0;
    loop {
        let next = direct.next();
        let picture = visual.next();
        if next.is_none() && picture.is_none() {
            break;
        }
        ordered.extend(next);
        ordered.extend(picture);
        pairs += 1;
        if (3..=4).contains(&pairs) {
            ordered.extend(knowledge.next());
        }
    }
    ordered.extend(media);
    ordered.extend(deferred);
    ordered.extend(knowledge);
    Ok(Pool {
        candidates: unique(ordered),
        protected,
        stats,
        pinned: BTreeSet::new(),
        generation: text.generation,
        context: text.context,
    })
}

impl Pool {
    pub fn pin(&mut self, ids: &[usize]) {
        self.pinned.extend(ids.iter().copied());
    }

    pub async fn supplement(
        &mut self,
        data: &Path,
        scope: Option<&str>,
        graph: Graph,
        model: &(PathBuf, vision::Profile),
        targets: &[Target],
    ) -> Result<Vec<Vec<usize>>> {
        if targets.is_empty() {
            return Ok(Vec::new());
        }
        let parent = Workspace::open(data, None, false)?;
        let _lease = parent.reader()?;
        media_links::initialize(&parent)?;
        let mut groups = Vec::new();
        let needs_video = targets
            .iter()
            .take(3)
            .any(|target| target.kind == TargetKind::Video);
        for target in targets.iter().take(3) {
            let query = target.query.trim();
            if query.is_empty() || query.len() > 384 {
                continue;
            }
            self.stats.target_searches += 1;
            let found =
                media_links::targeted(&parent, scope, query, target.kind, graph != Graph::Off)?;
            let mut ids = self.add_candidates(found);
            if target.kind.visual()
                && (target.kind == TargetKind::Video || !needs_video && ids.len() < 2)
                && self.stats.target_visual_searches == 0
                && self.stats.vision_status == "ready"
            {
                self.stats.target_visual_searches += 1;
                let data = data.to_owned();
                let query = query.to_owned();
                let scope = scope.map(str::to_owned);
                let (model, profile) = model.clone();
                let kind = if target.kind == TargetKind::Video {
                    "video_frame"
                } else {
                    "image"
                };
                if let Ok(result) = tokio::task::spawn_blocking(move || {
                    vision::search_kind(
                        &data,
                        &model,
                        &query,
                        scope.as_deref(),
                        3,
                        profile,
                        Some(kind),
                    )
                })
                .await?
                {
                    let visual = self.add_candidates(result.evidence);
                    if target.kind == TargetKind::Video && !ids.is_empty() {
                        ids.splice(1..1, visual.into_iter().take(2));
                    } else {
                        ids.extend(visual);
                    }
                }
            }
            if target.kind.visual() && self.stats.target_visual_searches == 0 {
                let prior = self.candidates.iter().enumerate().find(|(index, item)| {
                    item.relation == "VISUAL_MATCH"
                        && !ids.contains(index)
                        && match target.kind {
                            TargetKind::Video => matches!(
                                item.source.visual,
                                Some(VisualLocation::VideoFrame { .. })
                            ),
                            TargetKind::Image => {
                                matches!(item.source.visual, Some(VisualLocation::Image { .. }))
                            }
                            _ => false,
                        }
                });
                if let Some((index, _)) = prior {
                    ids.insert(1.min(ids.len()), index);
                }
            }
            let mut seen = BTreeSet::new();
            ids.retain(|id| seen.insert(*id));
            ids.truncate(3);
            self.stats.target_candidates += ids.len();
            groups.push(ids);
        }
        Ok(groups)
    }

    fn add_candidates(&mut self, candidates: Vec<Evidence>) -> Vec<usize> {
        let mut found = Vec::new();
        for item in candidates {
            if let Some(index) = self
                .candidates
                .iter()
                .position(|existing| key(existing) == key(&item))
            {
                if index >= self.protected
                    && !self.pinned.contains(&index)
                    && self.candidates[index].path.is_empty()
                    && !item.path.is_empty()
                {
                    self.candidates[index] = item;
                }
                found.push(index);
            } else {
                found.push(self.candidates.len());
                self.candidates.push(item);
            }
        }
        found
    }

    /// Focus labels are local candidates, never a path or query obtained from the model.
    pub fn expand_focus(
        &mut self,
        data: &Path,
        scope: Option<&str>,
        focus: &[usize],
    ) -> Result<Vec<usize>> {
        let parent = Workspace::open(data, None, false)?;
        let _lease = parent.reader()?;
        let seeds = focus
            .iter()
            .take(2)
            .filter_map(|index| self.candidates.get(*index))
            .collect::<Vec<_>>();
        let expanded = media_links::expand(&parent, scope, &seeds, 4)?;
        let found = self.add_candidates(expanded);
        self.stats.second_pass = found.len();
        Ok(found)
    }

    pub fn finish(
        mut self,
        data: &Path,
        limit: usize,
        order: &[usize],
        discard: &[usize],
        keep: &[usize],
    ) -> Result<Output> {
        let mut rows = self.candidates.into_iter().map(Some).collect::<Vec<_>>();
        let mut evidence = Vec::new();
        let mut protected = BTreeSet::new();
        for index in (0..self.protected).chain(keep.iter().copied()).take(limit) {
            if !protected.contains(&index)
                && let Some(Some(item)) = rows.get(index)
                && current(data, item)?
            {
                protected.insert(index);
            }
        }
        self.stats.protected = protected.len();
        let mut free = limit.saturating_sub(protected.len());
        for index in (0..self.protected)
            .chain(order.iter().copied())
            .chain(keep.iter().copied())
            .chain(0..rows.len())
        {
            let fixed = protected.contains(&index);
            if !fixed && (free == 0 || discard.contains(&index)) {
                continue;
            }
            let Some(item) = rows.get_mut(index).and_then(Option::take) else {
                continue;
            };
            if fixed || current(data, &item)? {
                evidence.push(item);
                if !fixed {
                    free -= 1;
                }
            }
            if evidence.len() >= limit {
                break;
            }
        }
        let context = compiled_context::multimodal(self.generation, &evidence, self.context);
        Ok(Output {
            generation: self.generation,
            evidence,
            stats: self.stats,
            context,
        })
    }
}

pub fn current(data: &Path, item: &Evidence) -> Result<bool> {
    let status = |id, version| -> Result<_> {
        match crate::workspace::evidence(data, id, Some(version)) {
            Ok(proof) => Ok(proof.status == "current"),
            Err(error) if error.to_string() == "no published generation for this citation" => {
                Ok(false)
            }
            Err(error) => Err(error),
        }
    };
    if !status(&item.object_id, item.source.version)? {
        return Ok(false);
    }
    for step in &item.path {
        if !status(&step.from, step.from_version)?
            || (step.evidence_id != step.from
                && step.evidence_id != item.object_id
                && !status(&step.evidence_id, step.evidence_version)?)
        {
            return Ok(false);
        }
    }
    Ok(true)
}
