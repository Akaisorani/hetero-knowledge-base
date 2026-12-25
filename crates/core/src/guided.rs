//! Query-aware ranking and bounded graph traversal over verified evidence.
use std::{
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
    time::{Duration, Instant},
};

use anyhow::{Context, Result, ensure};
use serde::Serialize;

use crate::{
    Evidence, EvidenceBundle, Object, RetrievalMode, SearchOptions, SearchTimings, SearchView,
    engines, graph_weight,
    lexical::{self, significant, tokenize},
    personal::{self, Topic},
    related::Verified,
};

#[derive(Debug, Clone, Serialize)]
pub struct PathStep {
    pub from: String,
    pub from_version: i64,
    pub to: String,
    pub to_version: i64,
    pub relation: String,
    pub evidence_id: String,
    pub evidence_version: i64,
}

#[derive(Clone)]
struct Ranked {
    id: String,
    score: f32,
    path: Vec<PathStep>,
    confidence: f64,
}

fn terms(text: &str) -> BTreeSet<String> {
    let mut result = BTreeSet::new();
    tokenize(text, |term| {
        if significant(term) {
            // Match common English plurals without changing the stored text or CJK terms.
            let term = if term.is_ascii() && term.len() > 4 && !term.ends_with("ss") {
                term.strip_suffix('s').unwrap_or(term)
            } else {
                term
            };
            result.insert(term.to_owned());
        }
    });
    result
}

fn body_terms(object: &Object) -> BTreeSet<String> {
    terms(&object.text.chars().take(1600).collect::<String>())
}

fn coverage(query: &BTreeSet<String>, text: &BTreeSet<String>) -> f32 {
    query.intersection(text).count() as f32 / query.len().max(1) as f32
}

fn best_excerpt<'a>(text: &'a str, query: &BTreeSet<String>) -> (usize, &'a str) {
    let mut boundaries = vec![0];
    let max_chars = 480;
    for (position, (byte, ch)) in text.char_indices().take(8192).enumerate() {
        if matches!(ch, '\n' | '。' | '！' | '？' | '.' | '?' | '!') {
            boundaries.push(byte + ch.len_utf8());
        } else if position > 0 && position % 180 == 0 {
            boundaries.push(byte);
        }
    }
    let mut best = (0, "", 0.0);
    for start in boundaries {
        let window = text[start..].trim_start();
        let start = text.len() - window.len();
        let end = window
            .char_indices()
            .nth(max_chars)
            .map_or(window.len(), |(byte, _)| byte);
        let candidate = window[..end].trim_end();
        let score = coverage(query, &terms(candidate));
        if score > best.2 || best.1.is_empty() && !candidate.is_empty() {
            best = (start, candidate, score);
        }
    }
    (best.0, best.1)
}

fn metadata_relevance(query: &BTreeSet<String>, object: &Object) -> f32 {
    if let Some(message) = &object.message {
        let author = message
            .details
            .display_name
            .as_deref()
            .or(message.details.author_id.as_deref())
            .unwrap_or_default();
        let author = terms(author);
        if !author.is_empty() && author.is_subset(query) {
            return 0.07;
        }
    }
    0.07 * coverage(query, &terms(&object.title))
}

fn rank(rows: &mut [Ranked]) {
    rows.sort_by(|a, b| {
        b.score
            .total_cmp(&a.score)
            .then_with(|| a.path.len().cmp(&b.path.len()))
            .then_with(|| a.id.cmp(&b.id))
    });
}

#[derive(Clone, Copy)]
enum Aggregate {
    Count { include_plans: bool },
    Quantity,
    Money,
}

fn aggregate(question: &str) -> Option<Aggregate> {
    if personal::mentions(
        question,
        &["how many", "number of", "几次", "几场", "几个", "几笔"],
    ) {
        Some(Aggregate::Count {
            include_plans: personal::mentions(
                question,
                &["plan to", "need to", "will", "计划", "需要"],
            ),
        })
    } else if personal::mentions(
        question,
        &["how much", "total amount", "合计", "总共", "最贵"],
    ) || personal::mentions(question, &["which", "what", "哪个"])
        && personal::mentions(question, &["most", "highest", "largest", "最多"])
    {
        if personal::mentions(
            question,
            &[
                "spent", "spend", "money", "cost", "expense", "price", "花费", "费用", "最贵",
            ],
        ) {
            Some(Aggregate::Money)
        } else {
            Some(Aggregate::Quantity)
        }
    } else {
        None
    }
}

fn aggregation_terms(question: &BTreeSet<String>) -> BTreeSet<String> {
    question
        .iter()
        .filter(|term| {
            !matches!(
                term.as_str(),
                "many"
                    | "much"
                    | "how"
                    | "what"
                    | "which"
                    | "number"
                    | "total"
                    | "amount"
                    | "money"
                    | "item"
                    | "time"
                    | "piece"
                    | "past"
                    | "last"
                    | "since"
                    | "start"
                    | "month"
                    | "week"
                    | "year"
                    | "day"
                    | "recently"
                    | "most"
                    | "highest"
                    | "largest"
                    | "ago"
                    | "did"
                    | "the"
                    | "have"
                    | "need"
                    | "plan"
                    | "over"
            ) && !term.bytes().all(|ch| ch.is_ascii_digit())
        })
        .cloned()
        .collect()
}

fn aggregate_span(
    text: &str,
    facets: &BTreeSet<String>,
    kind: Aggregate,
) -> Option<(usize, usize)> {
    let numbers = [
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    ];
    let actions = [
        "bought",
        "paid",
        "spent",
        "picked up",
        "returned",
        "got",
        "acquired",
        "ordered",
        "went",
        "attended",
        "fixed",
        "serviced",
        "assembled",
        "sold",
        "scheduled",
        "signed up",
        "plan to",
        "need to",
        "joined",
        "completed",
        "买了",
        "退了",
        "花了",
        "去了",
        "参加了",
        "计划",
    ];
    let planned = [
        "plan to",
        "planning to",
        "want to",
        "need to",
        "might",
        "will",
        "打算",
        "计划",
        "准备",
        "想要",
    ];
    let negated = [
        "didn't", "did not", "haven't", "hadn't", "never", "没有", "没买", "还没",
    ];
    personal::evidence_spans(text)
        .filter_map(|span @ (start, end)| {
            let excerpt = &text[start..end];
            let overlap = facets.intersection(&terms(excerpt)).count();
            let quantity = excerpt.bytes().any(|ch| ch.is_ascii_digit())
                || personal::mentions(excerpt, &numbers);
            let amount = quantity
                && (excerpt.contains(['$', '¥', '€', '£'])
                    || personal::mentions(
                        excerpt,
                        &["dollars", "euros", "yuan", "pounds", "元", "人民币"],
                    ));
            let evidence = match kind {
                Aggregate::Money => amount,
                Aggregate::Quantity => quantity,
                Aggregate::Count { include_plans } => {
                    (quantity || personal::mentions(excerpt, &actions))
                        && (include_plans || !personal::mentions(excerpt, &planned))
                }
            } && !personal::mentions(excerpt, &negated);
            (overlap > 0 && evidence && personal::first_person(excerpt))
                .then_some(((overlap, quantity, usize::MAX - start), span))
        })
        .max_by_key(|&(score, _)| score)
        .map(|(_, span)| span)
}

fn add_occurrences(
    view: &SearchView,
    verified: &mut Verified<'_>,
    topic: Option<&Topic>,
    aggregate: Option<(Aggregate, BTreeSet<String>)>,
    direct: &mut Vec<Ranked>,
    source: Option<&str>,
    limit: usize,
) -> Result<BTreeMap<String, (usize, usize)>> {
    let search_terms = match (topic, &aggregate) {
        (Some(topic), _) => topic.cues.join(" "),
        (None, Some((_, facets))) if !facets.is_empty() => {
            facets.iter().cloned().collect::<Vec<_>>().join(" ")
        }
        _ => return Ok(BTreeMap::new()),
    };
    let candidates = lexical::search(
        &view.workspace.generation_dir(view.generation),
        &search_terms,
        96,
        source,
    )?;
    verified.load(candidates.iter().map(|hit| hit.id.clone()).collect())?;
    let location = |o: &Object| {
        o.message
            .as_ref()
            .map_or(o.source.file_id.as_str(), |m| m.conversation_id.as_str())
            .to_owned()
    };
    let occurrence = |o: &Object| {
        if personal::nonhuman_turn(o) {
            return None;
        }
        if let Some(topic) = topic {
            return personal::occurrence_span(&o.text, topic);
        }
        aggregate
            .as_ref()
            .and_then(|(kind, facets)| aggregate_span(&o.text, facets, *kind))
    };
    let event_key = |obj: &Object, start: usize, end: usize| {
        topic.and_then(|topic| personal::event_key(&obj.text[start..end], topic))
    };
    let keep = direct.len().min(limit.min(4));
    let mut picked = BTreeSet::new();
    let mut seen_events = BTreeSet::new();
    let mut used_sessions = BTreeSet::new();
    let mut excerpts = BTreeMap::new();
    for r in &direct[..keep] {
        picked.insert(r.id.clone());
        if let Some(obj) = verified.get(&r.id)
            && let Some((start, end)) = occurrence(obj)
        {
            excerpts.insert(r.id.clone(), (start, end));
            if let Some(label) = event_key(obj, start, end) {
                seen_events.insert(label);
            }
            used_sessions.insert(location(obj));
        }
    }
    let existing: BTreeMap<_, _> = direct
        .iter()
        .map(|item| (item.id.clone(), item.clone()))
        .collect();
    let mut matches = Vec::new();
    for hit in candidates {
        let Some(obj) = verified.get(&hit.id) else {
            continue;
        };
        let Some((start, end)) = occurrence(obj) else {
            continue;
        };
        if picked.contains(&hit.id) {
            continue;
        }
        let label = event_key(obj, start, end);
        matches.push((hit.id, label, location(obj), (start, end)));
    }
    let mut ordered = direct[..keep].to_vec();
    // Add distinct named events first, then a representative from a different
    // conversation for activities without a stable name in the source sentence.
    let allowance = limit.saturating_sub(keep).min(4);
    for named in [true, false] {
        for (id, label, session, span) in &matches {
            if ordered.len() == keep + allowance {
                break;
            }
            if picked.contains(id) {
                continue;
            }
            let distinctive = if named {
                label
                    .as_ref()
                    .is_some_and(|name| seen_events.insert(name.clone()))
            } else {
                label.is_none() && !used_sessions.contains(session)
            };
            if !distinctive {
                continue;
            }
            used_sessions.insert(session.clone());
            picked.insert(id.clone());
            excerpts.insert(id.clone(), *span);
            ordered.push(existing.get(id).cloned().unwrap_or_else(|| Ranked {
                id: id.clone(),
                score: 0.68,
                path: Vec::new(),
                confidence: 1.0,
            }));
        }
    }
    ordered.extend(
        direct
            .drain(keep..)
            .filter(|item| picked.insert(item.id.clone())),
    );
    *direct = ordered;
    Ok(excerpts)
}

fn blend_graph(
    mut direct: Vec<Ranked>,
    graph: Vec<Ranked>,
    prepared: &BTreeMap<String, crate::preparation::Match>,
    verified: &Verified<'_>,
    query: &BTreeSet<String>,
    limit: usize,
) -> Vec<Ranked> {
    let slots = if limit >= 4 { (limit / 4).min(3) } else { 0 };
    let cut = limit.saturating_sub(slots);
    let mut kept = Vec::new();
    let mut tail = Vec::new();
    let mut covered = BTreeSet::new();
    for (position, item) in direct.drain(..).enumerate() {
        let answer_anchor = prepared.get(&item.id).is_some_and(|matched| {
            matches!(matched.preparation.kind, "topic_reply" | "thread_reply")
                && matched.score >= 0.55
        });
        if position < cut || answer_anchor {
            covered.extend(body_terms(
                verified.get(&item.id).expect("verified direct hit"),
            ));
            kept.push(item);
        } else {
            tail.push(item);
        }
    }
    let budget = limit.saturating_sub(kept.len()).min(slots);
    let ids: BTreeSet<_> = kept
        .iter()
        .chain(&tail)
        .map(|item| item.id.clone())
        .collect();
    let mut added = 0;
    for item in graph {
        if added == budget {
            break;
        }
        if ids.contains(&item.id) {
            continue;
        }
        let body = body_terms(verified.get(&item.id).expect("verified path target"));
        let contribution = query
            .intersection(&body)
            .any(|word| !covered.contains(word));
        let step = item.path.last().expect("graph candidate has a path");
        let explicit_reply = matches!(
            step.relation.as_str(),
            "REPLIES_TO" | "IN_THREAD" | "HAS_ATTACHMENT"
        ) && coverage(
            query,
            &body_terms(verified.get(&step.from).expect("verified parent")),
        ) >= 0.45;
        // Adding a path can only use space vacated at the end of the direct list.
        // A lexical novelty signal alone must improve on the evidence it would displace.
        let improves_tail = tail
            .len()
            .checked_sub(added + 1)
            .map(|index| {
                coverage(
                    query,
                    &body_terms(verified.get(&tail[index].id).expect("verified tail")),
                )
            })
            .is_none_or(|direct_coverage| coverage(query, &body) > direct_coverage);
        if contribution && improves_tail || explicit_reply {
            covered.extend(body);
            kept.push(item);
            added += 1;
        }
    }
    kept.extend(tail);
    kept
}

fn link_score(
    query: &BTreeSet<String>,
    current: &Object,
    target: &Object,
    link: &engines::Link,
    parent: &Ranked,
) -> Option<f32> {
    let target_terms = body_terms(target);
    let match_score = coverage(query, &target_terms);
    let current_terms = body_terms(current);
    let new_facets = query
        .intersection(&target_terms)
        .filter(|term| !current_terms.contains(*term))
        .count();
    let reply = matches!(
        link.relation.as_str(),
        "REPLIES_TO" | "IN_THREAD" | "HAS_ATTACHMENT"
    );
    let text = target
        .text
        .chars()
        .take(360)
        .collect::<String>()
        .to_lowercase();
    let answer_cue = [
        "a mix of ",
        "changed to ",
        "named ",
        "confirmed ",
        "改成",
        "确定为",
    ]
    .iter()
    .any(|phrase| text.contains(phrase));
    let linked_answer = coverage(query, &current_terms) >= 0.45 && (reply || answer_cue);
    if match_score == 0.0 && !linked_answer {
        return None;
    }
    let strength = graph_weight::strength(&link.relation, link.confidence) as f32;
    if strength == 0.0 {
        return None;
    }
    Some(
        (parent.score * 0.62
            + match_score * 0.40
            + (new_facets.min(3) as f32) * 0.055
            + metadata_relevance(query, target)
            + if linked_answer { 0.12 } else { 0.0 })
            * strength.sqrt(),
    )
}

pub(super) fn search(
    view: &SearchView,
    question: &str,
    hits: Vec<engines::Hit>,
    options: SearchOptions,
) -> Result<EvidenceBundle> {
    let query = terms(question);
    let mut verified = Verified::new(view)?;
    let mut initial: BTreeSet<_> = hits.iter().map(|hit| hit.id.clone()).collect();
    initial.extend(options.focus_object.iter().cloned());
    verified.load(initial)?;
    let top_score = hits.first().map_or(1.0, |hit| hit.score).max(f32::EPSILON);
    let mut direct = hits
        .iter()
        .filter_map(|hit| {
            let object = verified.get(&hit.id)?;
            Some(Ranked {
                id: hit.id.clone(),
                score: 0.78 * hit.score / top_score
                    + 0.24 * coverage(&query, &body_terms(object))
                    + metadata_relevance(&query, object),
                path: Vec::new(),
                confidence: 1.0,
            })
        })
        .collect::<Vec<_>>();
    let mut prepared =
        if options.retrieval_mode == RetrievalMode::Prepared && options.focus_object.is_none() {
            crate::preparation::candidates(
                view,
                &mut verified,
                question,
                options.source_id.as_deref(),
                options.hops > 0,
            )?
        } else {
            BTreeMap::new()
        };
    if options.retrieval_mode == RetrievalMode::Prepared && options.focus_object.is_none() {
        let seeds = direct
            .iter()
            .take(8)
            .map(|r| r.id.clone())
            .collect::<Vec<_>>();
        crate::preparation::units::attach(
            view,
            &mut verified,
            question,
            options.source_id.as_deref(),
            &seeds,
            options.hops > 0,
            &mut prepared,
        )?;
    }
    if !prepared.is_empty() {
        let mut unranked: BTreeSet<_> = prepared.keys().cloned().collect();
        for row in &mut direct {
            if let Some(candidate) = prepared.get(&row.id) {
                row.score += 0.35 * candidate.score;
                unranked.remove(&row.id);
            }
        }
        direct.extend(unranked.into_iter().map(|id| Ranked {
            score: prepared[&id].score,
            id,
            path: Vec::new(),
            confidence: 1.0,
        }));
    }
    rank(&mut direct);
    let (decision, engineering) =
        if options.retrieval_mode == RetrievalMode::Prepared && options.focus_object.is_none() {
            let scope = options.source_id.as_deref();
            let decision = crate::decisions::select(view, &mut verified, question, scope)?;
            let engineering = crate::engineering::explore(view, &mut verified, question, scope)?;
            direct.retain(|item| !decision.excluded.contains(&item.id));
            for (quote, _) in &decision.proofs {
                if let Some(item) = direct.iter_mut().find(|row| row.id == quote.object_id) {
                    item.score = item.score.max(1.45);
                } else {
                    direct.push(Ranked {
                        id: quote.object_id.clone(),
                        score: 1.45,
                        path: Vec::new(),
                        confidence: 1.0,
                    });
                }
            }
            rank(&mut direct);
            (decision, engineering)
        } else {
            Default::default()
        };
    let occurrences =
        if options.retrieval_mode == RetrievalMode::Prepared && options.focus_object.is_none() {
            let topic = (!personal::mentions(question, &[" or ", "或者"]))
                .then(|| personal::topic_for_count(question))
                .flatten();
            add_occurrences(
                view,
                &mut verified,
                topic,
                aggregate(question).map(|kind| (kind, aggregation_terms(&query))),
                &mut direct,
                options.source_id.as_deref(),
                options.top_k.min(options.limit),
            )?
        } else {
            BTreeMap::new()
        };
    let mut results = BTreeMap::<String, Ranked>::new();
    let mut frontier: Vec<_> = direct.iter().take(6).cloned().collect();
    if let Some(target) = options.focus_object.as_ref() {
        let object = verified
            .get(target)
            .context("graph focus is stale or outside the selected workspace")?;
        ensure!(
            object.searchable(),
            "graph focus must be a searchable evidence item"
        );
        frontier = vec![Ranked {
            id: target.clone(),
            score: 1.0,
            path: Vec::new(),
            confidence: 1.0,
        }];
    }

    let deadline = Instant::now() + Duration::from_secs(5);
    let remaining = || {
        let ms = deadline
            .saturating_duration_since(Instant::now())
            .as_millis();
        ensure!(ms > 0, "guided graph search timed out");
        Ok(ms as u64)
    };
    let graph = view
        .workspace
        .generation_dir(view.generation)
        .join("graph.lbdb");
    let mut visited: BTreeSet<_> = frontier.iter().map(|row| row.id.clone()).collect();
    let mut batches = 0;
    let mut graph_truncated = false;
    let mut graph_candidates = 0;
    let mut graph_pruned = 0;
    for _ in 0..options.hops {
        if frontier.is_empty() {
            break;
        }
        let seeds: Vec<_> = frontier.iter().map(|item| item.id.clone()).collect();
        let links = engines::expand_context(&graph, &seeds, remaining)?;
        batches += links.batches;
        graph_truncated |= links.truncated;
        graph_candidates += links.links.len();
        verified.load(
            links
                .links
                .iter()
                .flat_map(|link| [link.related.clone(), link.evidence.clone()])
                .collect(),
        )?;
        let parents: BTreeMap<_, _> = frontier
            .iter()
            .map(|parent| (parent.id.as_str(), parent))
            .collect();
        let mut next = BTreeMap::<String, Ranked>::new();
        for link in links.links {
            let parent = parents[link.root.as_str()];
            let candidate = (|| {
                let target = verified
                    .get(&link.related)
                    .filter(|target| target.searchable())?;
                let proof = verified.get(&link.evidence)?;
                let current = verified.get(&link.root)?;
                if visited.contains(&link.related)
                    || decision.excluded.contains(&link.related)
                    || decision.excluded.contains(&link.evidence)
                    || decision.excluded.contains(&link.root)
                {
                    return None;
                }
                let score = link_score(&query, current, target, &link, parent)?;
                let mut path = parent.path.clone();
                path.push(PathStep {
                    from: link.root,
                    from_version: current.source.version,
                    to: link.related.clone(),
                    to_version: target.source.version,
                    relation: link.relation,
                    evidence_id: link.evidence,
                    evidence_version: proof.source.version,
                });
                Some(Ranked {
                    id: link.related,
                    score,
                    path,
                    confidence: parent.confidence.min(link.confidence),
                })
            })();
            let Some(candidate) = candidate else {
                graph_pruned += 1;
                continue;
            };
            match next.entry(candidate.id.clone()) {
                Entry::Vacant(entry) => {
                    entry.insert(candidate);
                }
                Entry::Occupied(mut entry) if candidate.score > entry.get().score => {
                    entry.insert(candidate);
                }
                Entry::Occupied(_) => {}
            }
        }
        let mut ordered: Vec<_> = next.into_values().collect();
        rank(&mut ordered);
        for candidate in &ordered {
            let best = results
                .entry(candidate.id.clone())
                .or_insert_with(|| candidate.clone());
            if candidate.score > best.score {
                *best = candidate.clone();
            }
        }
        // Inspect the endpoints of the strongest relevant paths in the next round.
        frontier = ordered.into_iter().take(4).collect();
        visited.extend(frontier.iter().map(|row| row.id.clone()));
    }
    direct.retain(|row| !decision.excluded.contains(&row.id));
    let mut graph: Vec<_> = results
        .into_values()
        .filter(|row| {
            !decision.excluded.contains(&row.id)
                && row.path.iter().all(|step| {
                    !decision.excluded.contains(&step.from)
                        && !decision.excluded.contains(&step.evidence_id)
                })
        })
        .collect();
    rank(&mut graph);
    let evidence_truncated = graph.len() + direct.len().min(options.top_k) > options.limit
        || direct.len() > options.top_k;
    direct.truncate(options.top_k.min(options.limit));
    let results = if options.focus_object.is_some() {
        graph
    } else if options.hops > 0 {
        blend_graph(direct, graph, &prepared, &verified, &query, options.limit)
    } else {
        direct
    };
    let evidence: Vec<_> = results
        .into_iter()
        .take(options.limit)
        .map(|item| {
            let object = verified.get(&item.id).expect("scored object was verified");
            let root_id = item
                .path
                .first()
                .map(|step| step.from.as_str())
                .unwrap_or(&item.id);
            let root = verified.get(root_id).expect("path root was verified");
            let proof = item.path.last();
            let (start, excerpt) = occurrences.get(&object.id).map_or_else(
                || best_excerpt(&object.text, &query),
                |&(start, end)| (start, &object.text[start..end]),
            );
            let (start, excerpt) = decision
                .proofs
                .iter()
                .find(|(quote, _)| quote.object_id == object.id)
                .map_or((start, excerpt), |(quote, _)| {
                    (
                        quote.start_byte,
                        &object.text[quote.start_byte..quote.end_byte],
                    )
                });
            Evidence {
                summary_title: crate::headings::label(object),
                domain_fields: Vec::new(),
                root_id: root_id.into(),
                root_version: root.source.version,
                object_id: item.id,
                kind: object.kind.clone(),
                score: item.score,
                relation: proof.map_or("MATCH", |step| step.relation.as_str()).into(),
                relation_evidence_id: proof.map_or(&object.id, |step| &step.evidence_id).clone(),
                relation_evidence_version: proof
                    .map_or(object.source.version, |step| step.evidence_version),
                method: if proof.is_some() {
                    "query-guided-path"
                } else if occurrences.contains_key(&object.id) {
                    "verified-occurrence-excerpt"
                } else {
                    "contextual-index-rerank"
                }
                .into(),
                confidence: item.confidence,
                depth: item.path.len(),
                source: object.source.clone(),
                excerpt: excerpt.into(),
                excerpt_start_byte: Some(start),
                excerpt_end_byte: Some(start + excerpt.len()),
                path: item.path,
                preparation: prepared.remove(&object.id).and_then(|matched| {
                    let preparation = matched.preparation;
                    let includes_inactive = preparation
                        .summary_quotes
                        .iter()
                        .any(|quote| decision.excluded.contains(&quote.object_id))
                        || preparation
                            .relation_steps
                            .iter()
                            .any(|step| decision.excluded.contains(&step.evidence.object_id));
                    (!includes_inactive).then_some(preparation)
                }),
                message: crate::preparation::chat_context(object),
            }
        })
        .collect();
    let context = (options.retrieval_mode == RetrievalMode::Prepared).then(|| {
        crate::compiled_context::compile(
            view.generation,
            &evidence,
            &prepared,
            decision,
            &engineering,
        )
    });
    Ok(EvidenceBundle {
        unresolved_reference: false,
        timings: SearchTimings::default(),
        generation: view.generation,
        embedding_model: view.model_snapshot.model.clone(),
        embedding_dimensions: view.model_snapshot.dimensions(),
        test_embedding: view.model_snapshot.local_model.is_none(),
        vector_candidates: 0,
        lexical_candidates: 0,
        source_id: options.source_id,
        retrieval_mode: options.retrieval_mode,
        graph_batches: batches,
        graph_truncated,
        evidence_truncated,
        graph_candidates,
        graph_pruned,
        missing_objects: Vec::new(),
        stale_sources: Vec::new(),
        evidence,
        context,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn excerpt_can_select_late_chinese_evidence_at_byte_boundaries() {
        let opening = "无关的日常讨论。".repeat(90);
        let text = format!("{opening}。结论。容器调度延迟确认为三秒。");
        let (start, excerpt) = best_excerpt(&text, &terms("容器调度延迟"));
        assert!(start > 0 && excerpt.contains("容器调度延迟确认为三秒"));
        assert_eq!(text.get(start..start + excerpt.len()), Some(excerpt));
    }

    #[test]
    fn aggregate_excerpts_keep_amounts_and_distinguish_plans() {
        let excerpt = "I thought about bike repairs. I paid $89.50 to repair my bike in May.";
        let query = terms("How much did I spend on bike repair?");
        let (start, end) = aggregate_span(excerpt, &aggregation_terms(&query), Aggregate::Money)
            .expect("payment evidence");
        assert_eq!(
            &excerpt[start..end],
            "I paid $89.50 to repair my bike in May."
        );
        let pending = "I plan to return my boots on Friday.";
        let facets = aggregation_terms(&terms("How many boots do I need to return?"));
        assert!(
            aggregate_span(
                pending,
                &facets,
                Aggregate::Count {
                    include_plans: false
                }
            )
            .is_none()
        );
        assert!(
            aggregate_span(
                pending,
                &facets,
                Aggregate::Count {
                    include_plans: true
                }
            )
            .is_some()
        );
    }
}
