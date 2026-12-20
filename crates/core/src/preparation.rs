//! Extractive retrieval aids with versioned evidence, never additional source facts.
pub(crate) mod units;
use std::collections::{BTreeMap, BTreeSet};

use anyhow::Result;
use rusqlite::{Connection, Transaction, params};
use serde::Serialize;

use crate::{
    SearchView,
    facts::{self, FactEvidence, RelationFact},
    lexical,
    model::{Object, Snapshot},
    related::Verified,
};

#[derive(Debug, Clone, Serialize)]
pub struct Quote {
    pub object_id: String,
    pub file_version: i64,
    pub start_byte: usize,
    pub end_byte: usize,
    pub excerpt: String,
    pub file_name: String,
    pub page: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub visual: Option<crate::model::VisualLocation>,
    pub start_line: usize,
    pub end_line: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<ChatContext>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ChatContext {
    pub conversation: String,
    pub message_id: Option<String>,
    pub speaker: Option<String>,
    pub role: String,
    pub time: Option<String>,
}

pub(super) fn chat_context(object: &Object) -> Option<ChatContext> {
    let message = object.message.as_ref()?;
    Some(ChatContext {
        conversation: message.conversation_title.clone(),
        message_id: object.source.message_id.clone(),
        speaker: speaker(object).map(str::to_owned),
        role: message.role.clone(),
        time: message
            .details
            .created_at_utc
            .clone()
            .or_else(|| message.created_at.clone()),
    })
}

#[derive(Debug, Clone, Serialize)]
pub struct RelationStep {
    pub subject: String,
    pub predicate: String,
    pub object: String,
    pub evidence: Quote,
}

#[derive(Debug, Clone, Serialize)]
pub struct Preparation {
    pub kind: &'static str,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub summary_quotes: Vec<Quote>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub relation_steps: Vec<RelationStep>,
}

pub(super) struct Match {
    pub score: f32,
    pub preparation: Preparation,
}

fn lead(text: &str, limit: usize) -> &str {
    let text = text.trim_start();
    let end = text
        .char_indices()
        .nth(limit)
        .map_or(text.len(), |(byte, _)| byte);
    let window = &text[..end];
    // Keep up to two complete sentences when a clear boundary is available.
    let sentence = window
        .match_indices(['。', '！', '？', '\n'])
        .filter(|(offset, _)| *offset >= 24)
        .take(2)
        .last()
        .map_or(window.len(), |(byte, end)| byte + end.len());
    window[..sentence].trim_end()
}

fn words(text: &str) -> BTreeSet<String> {
    let mut words = BTreeSet::new();
    lexical::tokenize(text, |word| {
        if lexical::significant(word) && word.chars().count() > 1 {
            words.insert(word.to_owned());
        }
    });
    words
}

fn speaker(object: &Object) -> Option<&str> {
    let details = &object.message.as_ref()?.details;
    details
        .display_name
        .as_deref()
        .or(details.author_id.as_deref())
}

fn reply_hints(question: &str) -> &'static str {
    let question = question.to_lowercase();
    if [
        "what's it about",
        "what is it about",
        "what genre",
        "什么题材",
        "什么类型",
        "关于什么",
    ]
    .iter()
    .any(|cue| question.contains(cue))
    {
        "genre topic subject 题材 类型 主题"
    } else if ["when", "what time", "哪天", "何时", "什么时候"]
        .iter()
        .any(|cue| question.contains(cue))
    {
        "date time 日期 时间"
    } else {
        ""
    }
}

pub(super) fn build(tx: &Transaction<'_>, snapshot: &Snapshot) -> Result<()> {
    tx.execute_batch(
        "CREATE VIRTUAL TABLE preparation USING fts5(anchor UNINDEXED, source UNINDEXED,
          opening UNINDEXED, question UNINDEXED, summary, context, metadata, hints,
          tokenize = \"unicode61 tokenchars '_'\" );",
    )?;
    let objects: BTreeMap<_, _> = snapshot
        .objects()
        .filter(|o| o.searchable())
        .map(|o| (o.id.as_str(), o))
        .collect();
    units::build(tx,&objects)?;
    let previous: BTreeMap<_, _> = snapshot
        .edges
        .iter()
        .filter(|edge| edge.relation == "PREVIOUS_MESSAGE")
        .map(|edge| (edge.from.as_str(), edge.to.as_str()))
        .collect();
    let prior = |id: &str| previous.get(id).and_then(|key| objects.get(key)).copied();
    let thread_links = |relation: &str| {
        snapshot
            .edges
            .iter()
            .filter(|edge| edge.relation == relation)
            .filter_map(|edge| {
                let child = *objects.get(edge.from.as_str())?;
                let parent = *objects.get(edge.to.as_str())?;
                (child.source.source_id == parent.source.source_id
                    && child.message.as_ref()?.conversation_id
                        == parent.message.as_ref()?.conversation_id)
                    .then_some((child.id.as_str(), parent))
            })
            .collect::<BTreeMap<_, _>>()
    };
    let replies = thread_links("REPLIES_TO");
    let roots = thread_links("IN_THREAD");
    tx.execute_batch("CREATE VIRTUAL TABLE thread_context USING fts5(anchor UNINDEXED,source UNINDEXED,
        root UNINDEXED,parent UNINDEXED,body,context,metadata, tokenize = \"unicode61 tokenchars '_'\");")?;
    let mut thread = tx.prepare("INSERT INTO thread_context VALUES(?,?,?,?,?,?,?)")?;
    let mut insert = tx.prepare(
        "INSERT INTO preparation(anchor,source,opening,question,summary,context,metadata,hints)
         VALUES (?,?,?,?,?,?,?,?)",
    )?;
    tx.execute_batch(
        "CREATE VIRTUAL TABLE topics USING fts5(anchor UNINDEXED,source UNINDEXED,
        neighbor UNINDEXED,start UNINDEXED,end UNINDEXED,body,tokenize=unicode61)",
    )?;
    let mut topic = tx.prepare("INSERT INTO topics VALUES(?,?,?,?,?,?)")?;
    for object in objects.values().copied() {
        let parent = replies.get(object.id.as_str()).copied();
        let root = roots
            .get(object.id.as_str())
            .copied()
            .or_else(|| parent.and_then(|p| replies.get(p.id.as_str()).copied()));
        if let Some(message) = object.message.as_ref()
            && (root.is_some() || parent.is_some())
        {
            let context = root
                .into_iter()
                .chain(parent)
                .map(|p| lead(&p.text, 260))
                .collect::<Vec<_>>()
                .join(" ");
            let metadata = format!(
                "{} {} {}",
                message.conversation_title,
                speaker(object).unwrap_or(""),
                message.details.created_at_utc.as_deref().unwrap_or("")
            );
            thread.execute(params![
                object.id,
                object.source.source_id,
                root.map_or("", |o| o.id.as_str()),
                parent.map_or("", |o| o.id.as_str()),
                lexical::index_terms(lead(&object.text, 300)),
                lexical::index_terms(&context),
                lexical::index_terms(&metadata)
            ])?;
        }
        if let Some(previous) = prior(&object.id) {
            let body = format!("{} {}", lead(&previous.text, 180), lead(&object.text, 240));
            topic.execute(params![
                object.id,
                object.source.source_id,
                previous.id,
                0,
                0,
                lexical::index_terms(&body)
            ])?;
        } else if object.message.is_none() {
            let mut start = 0;
            for block in object.text.split_inclusive("\n\n").take(8) {
                let excerpt = lead(block, 420);
                if (start > 0 || excerpt.chars().count() > 240) && words(excerpt).len() >= 4 {
                    let begin = start + block.len() - block.trim_start().len();
                    topic.execute(params![
                        object.id,
                        object.source.source_id,
                        "",
                        u32::try_from(begin)?,
                        u32::try_from(begin + excerpt.len())?,
                        lexical::index_terms(excerpt)
                    ])?;
                }
                start += block.len();
            }
        }
        let summary = lead(&object.text, 240);
        if object.message.is_none() {
            insert.execute(params![
                object.id,
                object.source.source_id,
                "",
                "",
                lexical::index_terms(summary),
                "",
                lexical::index_terms(&object.title),
                ""
            ])?;
            continue;
        }
        let Some(question) = prior(&object.id).filter(|o| o.text.contains(['?', '？'])) else {
            continue;
        };
        let Some(opening) = prior(&question.id) else {
            continue;
        };
        let Some(author) = speaker(object) else {
            continue;
        };
        if speaker(opening) != Some(author)
            || speaker(question) == Some(author)
            || words(&opening.text).len() < 4
            || words(summary).len() < 2
        {
            continue;
        }
        let context = format!("{} {}", lead(&opening.text, 360), lead(&question.text, 170));
        insert.execute(params![
            object.id,
            object.source.source_id,
            opening.id,
            question.id,
            lexical::index_terms(summary),
            lexical::index_terms(&context),
            lexical::index_terms(author),
            lexical::index_terms(reply_hints(&question.text))
        ])?;
    }
    Ok(())
}

pub(super) fn quote(object: &Object, excerpt: &str) -> Quote {
    let start_byte = object
        .text
        .find(excerpt)
        .expect("excerpt comes from source text");
    let end_byte = start_byte + excerpt.len();
    let (start_line, end_line) = if object.source.page.is_some() || object.message.is_some() {
        (object.source.start_line, object.source.end_line)
    } else {
        let start = object.source.start_line
            + object.text[..start_byte]
                .bytes()
                .filter(|byte| *byte == b'\n')
                .count();
        (
            start,
            start
                + excerpt
                    .trim_end()
                    .bytes()
                    .filter(|byte| *byte == b'\n')
                    .count(),
        )
    };
    Quote {
        object_id: object.id.clone(),
        file_version: object.source.version,
        start_byte,
        end_byte,
        excerpt: excerpt.into(),
        file_name: std::path::Path::new(&object.source.path)
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("")
            .into(),
        page: object.source.page,
        visual: object.source.visual.clone(),
        start_line,
        end_line,
        message: chat_context(object),
    }
}

fn prepared_matches(
    view: &SearchView,
    clean: &mut Verified<'_>,
    question: &str,
    source: Option<&str>,
) -> Result<BTreeMap<String, Match>> {
    let terms = words(question);
    let query = &terms;
    let directory = view.workspace.generation_dir(view.generation);
    let db: Connection = lexical::reader(&directory)?;
    if query.is_empty()
        || !db.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='preparation')",
            [],
            |row| row.get::<_, bool>(0),
        )?
    {
        return Ok(BTreeMap::new());
    }
    let fts = fts_terms(query);
    let mut statement = db.prepare(
        "SELECT anchor,opening,question FROM preparation WHERE preparation MATCH ?1
         AND (?2 IS NULL OR source=?2)
         ORDER BY bm25(preparation,0,0,0,0,1.0,0.8,0.45,0.9),anchor LIMIT 36",
    )?;
    let rows: Vec<(String, String, String)> = statement
        .query_map(params![fts, source], |row| {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?))
        })?
        .collect::<rusqlite::Result<_>>()?;
    clean.load(
        rows.iter()
            .flat_map(|(anchor, opening, question)| [anchor, opening, question])
            .filter(|id| !id.is_empty())
            .cloned()
            .collect(),
    )?;
    let mut matches = BTreeMap::new();
    for (rank, (anchor, opening, question)) in rows.into_iter().enumerate() {
        let Some(object) = clean.get(&anchor) else {
            continue;
        };
        let (kind, summary_quotes, weight) = if opening.is_empty() {
            let summary = lead(&object.text, 240);
            if words(summary).intersection(query).count() < 2 {
                continue;
            }
            ("extractive_summary", vec![quote(object, summary)], 0.24)
        } else {
            let (Some(opening), Some(question)) = (clean.get(&opening), clean.get(&question))
            else {
                continue;
            };
            let topic = lead(&opening.text, 360);
            let prompt = lead(&question.text, 170);
            let opening_matches = words(topic).intersection(query).count();
            let intent = words(reply_hints(&question.text))
                .intersection(query)
                .next()
                .is_some();
            if opening_matches < 2 && !(opening_matches == 1 && intent) {
                continue;
            }
            (
                "topic_reply",
                vec![
                    quote(opening, topic),
                    quote(question, prompt),
                    quote(object, lead(&object.text, 240)),
                ],
                if intent { 0.75 } else { 0.43 },
            )
        };
        matches.insert(
            anchor,
            Match {
                score: weight * 60.0 / (60 + rank) as f32,
                preparation: Preparation {
                    kind,
                    summary_quotes,
                    relation_steps: Vec::new(),
                },
            },
        );
    }
    topic_matches(&db, clean, query, &fts, source, &mut matches)?;
    thread_matches(&db, clean, query, &facets(question), source, &mut matches)?;
    Ok(matches)
}

fn fts_terms(terms: &BTreeSet<String>) -> String {
    terms
        .iter()
        .take(48)
        .map(|term| format!("\"{term}\""))
        .collect::<Vec<_>>()
        .join(" OR ")
}

fn facets(question: &str) -> Vec<BTreeSet<String>> {
    if !question.contains('、') && question.matches(',').count() < 2 {
        return Vec::new();
    }
    question
        .replace("以及", "、")
        .replace(" and ", "、")
        .split(['、', '，', ',', '和'])
        .map(words)
        .filter(|words| (2..=9).contains(&words.len()))
        .take(5)
        .collect()
}

fn thread_matches(
    db: &Connection,
    clean: &mut Verified<'_>,
    query: &BTreeSet<String>,
    facets: &[BTreeSet<String>],
    source: Option<&str>,
    matches: &mut BTreeMap<String, Match>,
) -> Result<()> {
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='thread_context')",
        [],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(());
    }
    let mut stmt = db.prepare("SELECT anchor,root,parent FROM thread_context WHERE thread_context MATCH ?1
        AND (?2 IS NULL OR source=?2) ORDER BY bm25(thread_context,0,0,0,0,1.1,0.75,0.25),anchor LIMIT ?3")?;
    let mut find = |terms: &BTreeSet<String>, limit| {
        stmt.query_map(params![fts_terms(terms), source, limit], |r| {
            Ok([r.get::<_, String>(0)?, r.get(1)?, r.get(2)?])
        })?
        .collect::<rusqlite::Result<Vec<_>>>()
    };
    let mut rows = find(query, 32)?;
    let mut seen: BTreeSet<_> = rows.iter().map(|row| row[0].clone()).collect();
    for part in facets {
        rows.extend(
            find(part, 8)?
                .into_iter()
                .filter(|row| seen.insert(row[0].clone())),
        );
    }
    clean.load(
        rows.iter()
            .flatten()
            .filter(|id| !id.is_empty())
            .cloned()
            .collect(),
    )?;
    for (rank, [anchor, root, parent]) in rows.into_iter().enumerate() {
        let Some(object) = clean.get(&anchor) else {
            continue;
        };
        let mut context: Vec<_> = [root.as_str(), parent.as_str()]
            .into_iter()
            .filter(|id| *id != anchor)
            .filter_map(|id| clean.get(id))
            .collect();
        context.dedup_by_key(|item| &item.id);
        let focus: BTreeSet<_> = context
            .iter()
            .flat_map(|item| words(lead(&item.text, 260)))
            .collect();
        let direct = words(lead(&object.text, 300));
        let focused = focus.intersection(query).count();
        let body = direct.intersection(query).count();
        if focused < 2 || direct.len() < 2 {
            continue;
        }
        let facet_bonus = facets.iter().any(|part| {
            let count = focus.intersection(part).count();
            count >= 2 && count * 2 >= part.len()
        });
        let weight = if body > 0 { 0.68 } else { 0.59 } + if facet_bonus { 0.27 } else { 0.0 };
        let score = weight * 60.0 / (60 + rank) as f32;
        if matches.get(&anchor).is_none_or(|old| score > old.score) {
            let mut quotes: Vec<_> = context
                .into_iter()
                .map(|turn| quote(turn, lead(&turn.text, 260)))
                .collect();
            quotes.push(quote(object, lead(&object.text, 300)));
            matches.insert(
                anchor,
                Match {
                    score,
                    preparation: Preparation {
                        kind: "thread_reply",
                        summary_quotes: quotes,
                        relation_steps: vec![],
                    },
                },
            );
        }
    }
    Ok(())
}

fn topic_matches(
    db: &Connection,
    clean: &mut Verified<'_>,
    query: &BTreeSet<String>,
    fts: &str,
    source: Option<&str>,
    matches: &mut BTreeMap<String, Match>,
) -> Result<()> {
    let exists: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='topics')",
        [],
        |r| r.get(0),
    )?;
    if !exists {
        return Ok(());
    }
    let mut select = db.prepare(
        "SELECT anchor,neighbor,start,end FROM topics WHERE topics MATCH ?1
      AND (?2 IS NULL OR source=?2) ORDER BY bm25(topics),anchor,rowid LIMIT 24",
    )?;
    let rows: Vec<(String, String, u32, u32)> = select
        .query_map(params![fts, source], |row| {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
        })?
        .collect::<rusqlite::Result<_>>()?;
    clean.load(
        rows.iter()
            .flat_map(|(id, neighbor, _, _)| [id, neighbor])
            .filter(|id| !id.is_empty())
            .cloned()
            .collect(),
    )?;
    for (rank, (anchor, neighbor, start, end)) in rows.into_iter().enumerate() {
        let Some(object) = clean.get(&anchor) else {
            continue;
        };
        let quotes = if neighbor.is_empty() {
            let Some(excerpt) = object.text.get(start as usize..end as usize) else {
                continue;
            };
            vec![Quote {
                start_byte: start as usize,
                end_byte: end as usize,
                ..quote(object, excerpt)
            }]
        } else {
            let Some(previous) = clean.get(&neighbor) else {
                continue;
            };
            vec![
                quote(previous, lead(&previous.text, 180)),
                quote(object, lead(&object.text, 240)),
            ]
        };
        let hits: BTreeSet<_> = quotes
            .iter()
            .flat_map(|quote| words(&quote.excerpt))
            .collect();
        if hits.intersection(query).count() < 2 {
            continue;
        }
        let score = 0.30 * 60.0 / (60 + rank) as f32;
        if matches.get(&anchor).is_none_or(|prior| score > prior.score) {
            matches.insert(
                anchor,
                Match {
                    score,
                    preparation: Preparation {
                        kind: "topic_fragment",
                        summary_quotes: quotes,
                        relation_steps: vec![],
                    },
                },
            );
        }
    }
    Ok(())
}

fn checked_fact(proof: &FactEvidence, clean: &Verified<'_>) -> Option<Quote> {
    let object = clean.get(&proof.evidence_id)?;
    if object.source.version != proof.source.version
        || object.source.file_hash != proof.source.file_hash
        || object.text.get(proof.quote_start..proof.quote_end)? != proof.quote
    {
        return None;
    }
    Some(Quote {
        start_byte: proof.quote_start,
        end_byte: proof.quote_end,
        ..quote(object, &proof.quote)
    })
}

#[derive(Clone, Copy)]
struct FactHop<'a> {
    edge: &'a RelationFact,
    next: &'a str,
    weight: f64,
}

fn add_fact_paths(
    view: &SearchView,
    clean: &mut Verified<'_>,
    question: &str,
    source: Option<&str>,
    matches: &mut BTreeMap<String, Match>,
) -> Result<()> {
    let facts = facts::retrieval_facts(&view.workspace, view.generation, question, source)?;
    let mut names = BTreeMap::new();
    let mut seeds = BTreeSet::new();
    let mut normalized = Vec::new();
    lexical::tokenize(question, |term| normalized.push(term.to_owned()));
    let normalized = format!(" {} ", normalized.join(" "));
    for entity in &facts.entities {
        if source.is_some_and(|id| id != entity.evidence.source.source_id) {
            continue;
        }
        names.insert(entity.entity_id.as_str(), entity.name.as_str());
        let phrase = format!(" {} ", lexical::index_terms(&entity.name).trim());
        if entity.name.chars().count() >= 3 && normalized.contains(&phrase) {
            seeds.insert(entity.entity_id.as_str());
        }
    }
    if seeds.is_empty() {
        return Ok(());
    }
    let indexed = lexical::index_terms(question);
    let keywords: BTreeSet<_> = indexed
        .split_whitespace()
        .filter(|term| lexical::significant(term))
        .collect();
    let mut outgoing = BTreeMap::<&str, Vec<FactHop<'_>>>::new();
    for relation in &facts.relations {
        if source.is_none_or(|id| id == relation.evidence.source.source_id)
            && names.contains_key(relation.subject_id.as_str())
            && names.contains_key(relation.object_id.as_str())
            && relation.evidence.confidence >= 0.5
        {
            let predicate = relation
                .predicate
                .trim()
                .to_uppercase()
                .replace([' ', '-'], "_");
            let strength = crate::graph_weight::strength(&predicate, relation.evidence.confidence);
            if strength == 0.0 || relation.subject_id == relation.object_id {
                continue;
            }
            for (from, to, direction) in [
                (&relation.subject_id, &relation.object_id, 1.0),
                (&relation.object_id, &relation.subject_id, 0.70),
            ] {
                let indexed =
                    lexical::index_terms(&format!("{} {}", relation.predicate, names[to.as_str()]));
                let wording: BTreeSet<_> = indexed.split_whitespace().collect();
                let overlap = wording.intersection(&keywords).count().min(3) as f64;
                outgoing.entry(from).or_default().push(FactHop {
                    edge: relation,
                    next: to,
                    weight: strength * direction * (0.7 + 0.1 * overlap),
                });
            }
        }
    }
    let mut degrees = BTreeMap::new();
    for (&from, edges) in &mut outgoing {
        edges.sort_by(|a, b| {
            b.weight.total_cmp(&a.weight).then_with(|| {
                a.edge
                    .evidence
                    .evidence_id
                    .cmp(&b.edge.evidence.evidence_id)
            })
        });
        let mut triples = BTreeMap::new();
        edges.retain(|hop| {
            let edge = hop.edge;
            let copies = triples
                .entry((&edge.subject_id, &edge.predicate, &edge.object_id))
                .or_insert(0);
            *copies += 1;
            *copies <= 2
        });
        degrees.insert(from, triples.len());
        edges.truncate(12);
    }
    let near: BTreeSet<_> = seeds
        .iter()
        .copied()
        .chain(
            seeds
                .iter()
                .flat_map(|id| outgoing.get(id).into_iter().flatten().map(|hop| hop.next)),
        )
        .collect();
    let requested = near
        .iter()
        .flat_map(|id| outgoing.get(id).into_iter().flatten())
        .map(|hop| hop.edge.evidence.evidence_id.clone())
        .collect();
    clean.load(requested)?;
    for edges in outgoing.values_mut() {
        let mut triples = BTreeSet::new();
        edges.retain(|hop| {
            let edge = hop.edge;
            checked_fact(&edge.evidence, clean).is_some()
                && triples.insert((&edge.subject_id, &edge.predicate, &edge.object_id))
        });
    }
    let mut firsts = Vec::new();
    for id in seeds {
        firsts.extend(
            outgoing
                .get(id)
                .into_iter()
                .flatten()
                .take(6)
                .map(|hop| (id, *hop)),
        );
    }
    firsts.sort_by(|a, b| b.1.weight.total_cmp(&a.1.weight));
    let mut paths = Vec::new();
    for (from, first) in firsts.into_iter().take(12) {
        paths.push((vec![first.edge], first.weight));
        if let Some(links) = outgoing.get(first.next) {
            let penalty = crate::graph_weight::hub_discount(degrees[first.next]);
            for next in links
                .iter()
                .filter(|next| {
                    next.next != from
                        && next.edge.evidence.source.file_id != first.edge.evidence.source.file_id
                })
                .take(3)
            {
                paths.push((
                    vec![first.edge, next.edge],
                    first.weight * next.weight * penalty * 0.82,
                ));
            }
        }
    }
    for (path, weight) in paths {
        let score = weight as f32;
        let steps: Option<Vec<_>> = path
            .iter()
            .map(|edge| {
                Some(RelationStep {
                    subject: names[edge.subject_id.as_str()].into(),
                    predicate: edge.predicate.clone(),
                    object: names[edge.object_id.as_str()].into(),
                    evidence: checked_fact(&edge.evidence, clean)?,
                })
            })
            .collect();
        let Some(steps) = steps else { continue };
        let Some(last) = steps.last() else { continue };
        let anchor = last.evidence.object_id.clone();
        if matches.get(&anchor).is_none_or(|prior| score > prior.score) {
            matches.insert(
                anchor,
                Match {
                    score,
                    preparation: Preparation {
                        kind: if steps.len() == 2 {
                            "derived_relation_path"
                        } else {
                            "published_relation"
                        },
                        summary_quotes: Vec::new(),
                        relation_steps: steps,
                    },
                },
            );
        }
    }
    Ok(())
}

pub(super) fn candidates(
    view: &SearchView,
    clean: &mut Verified<'_>,
    question: &str,
    source: Option<&str>,
    graph: bool,
) -> Result<BTreeMap<String, Match>> {
    let mut matches = prepared_matches(view, clean, question, source)?;
    if graph {
        add_fact_paths(view, clean, question, source, &mut matches)?;
    }
    Ok(matches)
}
