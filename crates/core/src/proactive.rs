//! Typed current-state and memory projections over version-verified facts.
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

use anyhow::{Context, Result, ensure};
use chrono::{DateTime, Datelike, Days, NaiveDate, Utc, Weekday};
use rusqlite::{OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};

use crate::{
    facts::{self, FactEvidence},
    lexical,
    model::{Message, Object, SourceRef, id},
    personal,
    store::Workspace,
};

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Owner,
    Handoff,
    Departure,
    #[serde(alias = "commute_audio")]
    Preference,
    #[serde(alias = "baking")]
    Activity,
    #[serde(other)]
    Unknown,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ClaimDraft {
    kind: Kind,
    #[serde(default)]
    actor: String,
    #[serde(default)]
    topic: String,
    #[serde(default)]
    value: String,
    #[serde(default)]
    organization: String,
    valid_from: Option<String>,
    valid_to: Option<String>,
    date_phrase: Option<String>,
    quote: String,
    confidence: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Claim {
    pub id: String,
    pub kind: Kind,
    pub actor: String,
    pub topic: String,
    pub value: String,
    pub organization: String,
    #[serde(default)]
    actor_scope: String,
    #[serde(default)]
    activity_item: String,
    #[serde(default)]
    relative_phrase: String,
    #[serde(default)]
    observed_on: Option<NaiveDate>,
    pub effective_from: NaiveDate,
    /// Exclusive end for an assignment, or latest possible day for an event.
    pub effective_end: Option<NaiveDate>,
    #[serde(default)]
    pub reported_date_only: bool,
    pub recorded_at_unix: u64,
    pub evidence: FactEvidence,
}

impl Claim {
    pub(crate) fn limit_to_evidence(&mut self) -> bool {
        match self.kind {
            Kind::Activity | Kind::Preference => {
                self.organization.clear();
                self.relative_phrase.retain(|c| !c.is_control());
                if !phrase(&self.evidence.quote, &self.relative_phrase) {
                    self.relative_phrase.clear();
                }
                let quote = &self.evidence.quote;
                if self.kind == Kind::Activity {
                    personal::ACTIVITIES
                        .iter()
                        .any(|topic| topic.name == self.topic && personal::completed(quote, topic))
                } else {
                    self.topic == "commute_audio"
                        || phrase(quote, &self.topic)
                        || personal::preference(&self.topic)
                            .is_some_and(|cues| personal::mentions(quote, cues))
                }
            }
            _ => true,
        }
    }
}

pub(crate) fn message_date(message: &Message) -> Option<NaiveDate> {
    let time = message
        .created_at
        .as_ref()
        .or(message.details.created_at_utc.as_ref())?;
    DateTime::parse_from_rfc3339(time)
        .ok()
        .map(|at| at.date_naive())
        .or_else(|| time.get(..10)?.parse().ok())
}

pub fn today() -> NaiveDate {
    DateTime::<Utc>::from(SystemTime::now()).date_naive()
}

fn key(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

fn phrase(text: &str, part: &str) -> bool {
    !part.is_empty() && key(text).contains(&key(part))
}

fn any(text: &str, words: &[&str]) -> bool {
    words.iter().any(|word| phrase(text, word))
}

fn relative(when: NaiveDate, wording: &str) -> Option<(NaiveDate, Option<NaiveDate>)> {
    match wording {
        "today" | "今天" | "this morning" | "今天早上" | "今早" => {
            return Some((when, None));
        }
        "yesterday" | "昨天" => return Some((when.pred_opt()?, None)),
        "the day before yesterday" | "前天" => {
            return Some((when.checked_sub_days(Days::new(2))?, None));
        }
        _ => (),
    }
    if matches!(wording, "last weekend" | "上周末" | "上个周末") {
        let saturday = when.checked_sub_days(Days::new(
            u64::from(when.weekday().num_days_from_monday()) + 2,
        ))?;
        return Some((saturday, Some(saturday.succ_opt()?)));
    }
    for (prefix, previous) in [
        ("上周", true),
        ("上星期", true),
        ("本周", false),
        ("这周", false),
        ("这个星期", false),
    ] {
        if let Some(day) = wording.strip_prefix(prefix) {
            let day = match day {
                "一" => 0,
                "二" => 1,
                "三" => 2,
                "四" => 3,
                "五" => 4,
                "六" => 5,
                "日" | "天" => 6,
                _ => return None,
            };
            let monday = when.checked_sub_days(Days::new(
                u64::from(when.weekday().num_days_from_monday()) + if previous { 7 } else { 0 },
            ))?;
            let date = monday.checked_add_days(Days::new(day))?;
            return (date <= when).then_some((date, None));
        }
    }
    let (prefix, day) = wording.split_once(' ')?;
    if !matches!(prefix, "last" | "on") {
        return None;
    }
    let weekday = match day {
        "monday" => Weekday::Mon,
        "tuesday" => Weekday::Tue,
        "wednesday" => Weekday::Wed,
        "thursday" => Weekday::Thu,
        "friday" => Weekday::Fri,
        "saturday" => Weekday::Sat,
        "sunday" => Weekday::Sun,
        _ => return None,
    };
    let days = (when.weekday().num_days_from_monday() + 6 - weekday.num_days_from_monday()) % 7 + 1;
    if prefix == "on" && weekday == when.weekday() {
        return None;
    }
    Some((when.checked_sub_days(Days::new(days.into()))?, None))
}

pub(crate) fn validate(object: &Object, model: &str, draft: &ClaimDraft) -> Result<Claim> {
    ensure!(draft.kind != Kind::Unknown, "unrecognized claim type");
    ensure!(!matches!(object.source.visual,Some(crate::model::VisualLocation::Transcript {..})),
        "automatic speech transcription requires original audio review before recording a fact");
    let mut proof = facts::evidence(object, model, &draft.quote, draft.confidence)?;
    let commute_audio = |text: &str| {
        any(text, &["commute", "通勤"]) && any(text, &["podcast", "audiobook", "播客", "有声"])
    };
    if draft.kind == Kind::Preference
        && draft.topic == "commute_audio"
        && !commute_audio(&draft.quote)
        && object.message.is_some()
        && object.text.len() <= 512
        && commute_audio(&object.text)
    {
        // Two adjacent sentences by the same author can jointly establish the
        // audio topic and the commute. Keep the full verbatim turn as evidence.
        proof = facts::evidence(object, model, &object.text, draft.confidence)?;
    }
    ensure!(draft.confidence >= 0.65, "claim confidence is too low");
    for text in [
        &draft.actor,
        &draft.topic,
        &draft.value,
        &draft.organization,
    ] {
        ensure!(
            text.len() <= 160 && !text.chars().any(char::is_control),
            "invalid claim field"
        );
    }
    let quote = &proof.quote;
    let message = object.message.as_ref();
    let organization = draft.organization.trim();
    let mut actor = draft.actor.trim().to_owned();
    let topic = draft.topic.trim();
    let value = draft.value.trim();
    let parse_literal = |text: &str| -> Result<NaiveDate> {
        let day = NaiveDate::parse_from_str(text, "%Y-%m-%d")?;
        let chinese = format!("{}年{}月{}日", day.year(), day.month(), day.day());
        let padded = day.format("%Y年%m月%d日").to_string();
        ensure!(
            text.len() == 10
                && [text, &chinese, &padded]
                    .iter()
                    .any(|date| quote.contains(date)),
            "date must be in the original quote"
        );
        Ok(day)
    };
    let personal = matches!(draft.kind, Kind::Preference | Kind::Activity);
    if personal {
        if let Some(msg) = message {
            ensure!(
                !personal::nonhuman_turn(object),
                "only first-person evidence"
            );
            actor = msg.details.author_id.as_ref().unwrap_or(&msg.role).clone();
        } else {
            ensure!(phrase(quote, &actor), "missing actor evidence");
        }
        ensure!(
            !value.is_empty() && phrase(quote, value),
            "missing literal value evidence"
        );
    } else {
        ensure!(
            phrase(quote, &actor) && phrase(quote, organization),
            "missing actor or organization evidence"
        );
        ensure!(
            draft.kind == Kind::Departure || phrase(quote, topic),
            "missing project evidence"
        );
    }

    let mut reported_date_only = false;
    let (effective_from, range_end) = if let Some(date) = &draft.valid_from {
        (parse_literal(date)?, None)
    } else {
        let day = message
            .and_then(message_date)
            .context("no dated observation")?;
        match draft.kind {
            Kind::Preference => (day, None),
            Kind::Activity => {
                let wording = draft
                    .date_phrase
                    .as_deref()
                    .filter(|text| !text.trim().is_empty());
                if let Some(wording) = wording {
                    ensure!(phrase(quote, wording), "date phrase is outside the quote");
                }
                if let Some(dates) = wording.and_then(|wording| relative(day, &key(wording))) {
                    dates
                } else {
                    ensure!(topic != "baking", "baking occurrence needs a grounded date");
                    reported_date_only = true;
                    (day, None)
                }
            }
            _ => anyhow::bail!("responsibility claims require an explicit ISO date"),
        }
    };
    let effective_end = if let Some(end) = &draft.valid_to {
        ensure!(
            draft.kind == Kind::Owner,
            "explicit end is only valid for an assignment"
        );
        let day = parse_literal(end)?;
        ensure!(day > effective_from, "invalid assignment interval");
        Some(day)
    } else {
        range_end
    };
    match draft.kind {
        Kind::Owner => {
            ensure!(
                any(
                    quote,
                    &["sole owner", "sole lead", "唯一负责人", "独立负责"]
                ),
                "assignment exclusivity is missing"
            );
            ensure!(
                !any(quote, &["proposed", "nominee", "候选", "拟任"]),
                "assignment is speculative"
            );
        }
        Kind::Handoff => {
            ensure!(
                any(
                    quote,
                    &[
                        "takes over",
                        "took over",
                        "assumes ownership",
                        "接任",
                        "接手"
                    ]
                ),
                "handoff is not explicit"
            );
            ensure!(
                !any(
                    quote,
                    &["might", "if confirmed", "proposed", "拟接任", "可能接任"]
                ),
                "handoff is speculative"
            );
        }
        Kind::Departure => {
            ensure!(
                any(quote, &["left", "resigned", "departed", "离职"]),
                "departure is not explicit"
            );
            ensure!(
                !any(
                    quote,
                    &[
                        "might leave",
                        "plans to",
                        "可能离职",
                        "拟离职",
                        "计划离职",
                        "没有离职"
                    ]
                ),
                "departure is speculative or negated"
            );
        }
        Kind::Preference => {
            ensure!(
                !topic.is_empty()
                    && topic.len() <= 64
                    && any(
                        quote,
                        &[
                            "enjoy",
                            "prefer",
                            "interested in",
                            "like ",
                            "want to",
                            "喜欢",
                            "偏好",
                            "感兴趣"
                        ]
                    ),
                "preference needs a self-report"
            );
            ensure!(
                !any(quote, &["don't like", "do not like", "不喜欢", "不再喜欢"]),
                "negative preference is unsupported"
            );
            if topic == "commute_audio" {
                ensure!(commute_audio(quote), "commute audio is not grounded");
            } else {
                ensure!(
                    phrase(quote, topic)
                        || personal::preference(topic)
                            .is_some_and(|cues| personal::mentions(quote, cues)),
                    "preference topic is not grounded"
                );
            }
            ensure!(
                message.is_none() || personal::first_person(quote),
                "preference needs its author's own statement"
            );
        }
        Kind::Activity => {
            let activity = personal::ACTIVITIES
                .iter()
                .find(|activity| activity.name == topic)
                .context("unsupported activity topic")?;
            ensure!(
                personal::completed(quote, activity),
                "activity must be a completed self-report"
            );
        }
        Kind::Unknown => anyhow::bail!("unrecognized claim type"),
    }
    let actor_scope = if personal {
        let details = message.map(|msg| &msg.details);
        let attribution = match message {
            Some(msg) if msg.details.author_id.as_deref().is_none_or(str::is_empty) => {
                object.id.as_str()
            }
            _ => actor.as_str(),
        };
        id(
            "speaker",
            &[
                &object.source.source_id,
                details
                    .and_then(|d| d.provider.as_deref())
                    .unwrap_or_default(),
                details
                    .and_then(|d| d.tenant_id.as_deref())
                    .unwrap_or_default(),
                details
                    .and_then(|d| d.account_id.as_deref())
                    .unwrap_or_default(),
                attribution,
            ],
        )
    } else {
        String::new()
    };
    let identity = serde_json::to_string(&(
        draft.kind,
        &actor,
        topic,
        value,
        organization,
        effective_from,
        effective_end,
        &proof.evidence_id,
        proof.quote_start,
    ))?;
    let activity_item = match (draft.kind, topic) {
        (Kind::Activity, "baking") => {
            personal::baking_item(quote).map_or_else(|| key(value), str::to_owned)
        }
        (Kind::Activity, _) => key(value),
        _ => String::new(),
    };
    let mut claim = Claim {
        id: id("claim", &[&identity]),
        kind: draft.kind,
        actor,
        topic: if draft.kind == Kind::Departure {
            String::new()
        } else {
            topic.into()
        },
        value: if personal {
            value.into()
        } else {
            String::new()
        },
        organization: organization.into(),
        actor_scope,
        activity_item,
        relative_phrase: if draft.valid_from.is_none() {
            draft.date_phrase.as_deref().map(key).unwrap_or_default()
        } else {
            String::new()
        },
        observed_on: message.and_then(message_date),
        effective_from,
        effective_end,
        reported_date_only,
        recorded_at_unix: SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs(),
        evidence: proof,
    };
    ensure!(
        claim.limit_to_evidence(),
        "preference topic must be grounded in the quote"
    );
    Ok(claim)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Edge {
    pub from: String,
    pub to: String,
    pub relation: String,
    pub confidence: f64,
    pub weight: f64,
}

impl Edge {
    fn new(from: &str, to: &str, relation: &str, confidence: f64) -> Self {
        Self {
            from: from.into(),
            to: to.into(),
            relation: relation.into(),
            confidence,
            weight: crate::graph_weight::strength(relation, confidence),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Memory {
    pub id: String,
    pub kind: String,
    pub summary: String,
    pub as_of: NaiveDate,
    pub supports: Vec<Claim>,
    pub candidates: Vec<FactEvidence>,
    pub edges: Vec<Edge>,
}

fn memory(kind: &str, summary: String, day: NaiveDate, supports: &[&Claim]) -> Memory {
    let stable = supports
        .iter()
        .map(|claim| claim.id.as_str())
        .collect::<Vec<_>>();
    let identity = id("derived-memory", &[kind, &stable.join("|")]);
    let mut edges = Vec::new();
    let supports = supports
        .iter()
        .map(|claim| (*claim).clone())
        .collect::<Vec<_>>();
    for claim in &supports {
        edges.push(Edge::new(
            &identity,
            &claim.id,
            "DERIVED_FROM",
            claim.evidence.confidence,
        ));
        edges.push(Edge::new(
            &claim.id,
            &claim.evidence.evidence_id,
            "SUPPORTED_BY",
            claim.evidence.confidence,
        ));
    }
    if kind == "ownership_conflict" {
        for (index, left) in supports.iter().enumerate() {
            for right in &supports[index + 1..] {
                edges.push(Edge::new(
                    &left.id,
                    &right.id,
                    "CONFLICTS_WITH",
                    left.evidence.confidence.min(right.evidence.confidence),
                ));
            }
        }
    }
    Memory {
        id: identity,
        kind: kind.into(),
        summary,
        as_of: day,
        supports,
        candidates: vec![],
        edges,
    }
}

#[derive(Default, Serialize, Deserialize)]
struct State {
    claims: Vec<Claim>,
    memories: Vec<Memory>,
}

fn summarize(claim: &Claim) -> Option<Memory> {
    let as_of = claim.effective_from;
    let (kind, summary) = match claim.kind {
        Kind::Preference => (
            "preference",
            format!(
                "{}: {} · {} (stated preference)",
                claim.actor, claim.topic, claim.value
            ),
        ),
        Kind::Activity if claim.reported_date_only => (
            "observed_activity",
            format!(
                "{}: {} · {}（截至 {} 已报告，发生日期未确认）",
                claim.actor, claim.topic, claim.value, as_of
            ),
        ),
        Kind::Activity => (
            "observed_activity",
            format!(
                "{}: {} · {} ({})",
                claim.actor, claim.topic, claim.value, as_of
            ),
        ),
        _ => return None,
    };
    Some(memory(kind, summary, as_of, &[claim]))
}

/// Read the typed extraction snapshot outside the indexing writer lock. Publish it
/// only if the source generation and extraction rows still match the snapshot.
pub fn refresh(data: &Path) -> Result<usize> {
    let workspace = Workspace::open(data, None, false)?;
    let _reader = workspace.reader()?;
    let generation = workspace
        .active()?
        .context("no published generation; ingest first")?;
    let Some(mut source) = facts::read_store(&workspace, generation)? else {
        return Ok(0);
    };
    let read = source.transaction()?;
    let rows: i64 = read.query_row("SELECT count(*) FROM extractions WHERE json_type(CAST(payload AS TEXT),'$.claims') IS NOT NULL", [], |row| row.get(0))?;
    let state = extract_state(&read)?;
    read.commit()?;
    let payload = encode_state(&state)?;
    let mut destination = facts::write_store(&workspace, generation)?;
    let publish = destination.transaction_with_behavior(TransactionBehavior::Immediate)?;
    ensure!(
        workspace.active()? == Some(generation),
        "generation changed while preparing derived memory"
    );
    let current: i64 = publish.query_row("SELECT count(*) FROM extractions WHERE json_type(CAST(payload AS TEXT),'$.claims') IS NOT NULL", [], |row| row.get(0))?;
    ensure!(
        current == rows,
        "facts changed while preparing derived memory"
    );
    publish.execute(
        "INSERT OR REPLACE INTO proactive_view VALUES (1, ?1)",
        [&payload],
    )?;
    publish.commit()?;
    Ok(state.memories.len())
}

fn extract_state(db: &rusqlite::Connection) -> Result<State> {
    let mut state = State::default();
    let mut statement = db.prepare(
        "SELECT json_extract(CAST(payload AS TEXT),'$.claims') FROM extractions
         WHERE json_type(CAST(payload AS TEXT),'$.claims[0]') IS NOT NULL ORDER BY object_id",
    )?;
    let mut found = statement.query([])?;
    let mut seen = BTreeSet::new();
    while let Some(row) = found.next()? {
        for claim in serde_json::from_str::<Vec<Claim>>(row.get_ref(0)?.as_str()?)? {
            if seen.insert(claim.id.clone()) {
                state.claims.push(claim);
            }
        }
    }
    state.memories = state.claims.iter().filter_map(summarize).collect();
    Ok(state)
}

fn encode_state(state: &State) -> Result<Vec<u8>> {
    let payload = serde_json::to_vec(state)?;
    ensure!(
        payload.len() <= 32 * 1024 * 1024,
        "proactive projection exceeds storage budget"
    );
    Ok(payload)
}

pub(crate) fn project_authorized_claims(db: &rusqlite::Connection) -> Result<()> {
    let state = extract_state(db)?;
    if !state.claims.is_empty() {
        let payload = encode_state(&state)?;
        db.execute("INSERT INTO proactive_view VALUES (1, ?1)", [&payload])?;
    }
    Ok(())
}

fn load(workspace: &Workspace, generation: i64) -> Result<State> {
    let Some(db) = facts::read_store(workspace, generation)? else {
        return Ok(State::default());
    };
    let existed: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='proactive_view')",
        [],
        |row| row.get(0),
    )?;
    if !existed {
        return Ok(State::default());
    }
    let payload: Option<Vec<u8>> = db
        .query_row(
            "SELECT payload FROM proactive_view WHERE singleton=1",
            [],
            |row| row.get(0),
        )
        .optional()?;
    payload
        .map(|value| Ok(serde_json::from_slice(&value)?))
        .unwrap_or_else(|| Ok(State::default()))
}

struct Verify<'a> {
    workspace: &'a Workspace,
    roots: BTreeMap<String, std::path::PathBuf>,
    files: BTreeMap<(String, i64), bool>,
}

impl Verify<'_> {
    fn visible(&mut self, source: &SourceRef) -> bool {
        *self
            .files
            .entry((source.file_id.clone(), source.version))
            .or_insert_with(|| {
                self.roots
                    .get(&source.source_id)
                    .is_some_and(|root| self.workspace.verify_source(source, root).is_ok())
            })
    }
}

#[derive(Debug, Default)]
pub struct Options {
    pub as_of: Option<NaiveDate>,
    pub since: Option<NaiveDate>,
    pub expand: bool,
    pub limit: usize,
}

#[derive(Debug, Serialize)]
pub struct Results {
    pub generation: i64,
    pub scope_limited: bool,
    pub memories: Vec<Memory>,
}

fn same_person(left: &Claim, right: &Claim) -> bool {
    if !left.actor_scope.is_empty() || !right.actor_scope.is_empty() {
        left.actor_scope == right.actor_scope
    } else {
        key(&left.actor) == key(&right.actor) && key(&left.organization) == key(&right.organization)
    }
}

fn assignments<'a>(
    project: &[&'a Claim],
    departures: &[&'a Claim],
    day: NaiveDate,
) -> Option<Memory> {
    let dated = project
        .iter()
        .copied()
        .filter(|claim| claim.effective_from <= day)
        .collect::<Vec<_>>();
    let latest_handoff = dated
        .iter()
        .filter(|claim| claim.kind == Kind::Handoff)
        .map(|claim| claim.effective_from)
        .max();
    let mut active = BTreeMap::new();
    let mut ended = Vec::new();
    for assignment in dated.iter().copied() {
        if latest_handoff.is_some_and(|date| assignment.effective_from < date) {
            continue;
        }
        let cutoff = departures
            .iter()
            .copied()
            .filter(|claim| {
                assignment.effective_from <= claim.effective_from
                    && claim.effective_from <= day
                    && same_person(assignment, claim)
            })
            .min_by_key(|claim| claim.effective_from);
        if let Some(cutoff) = cutoff {
            ended.push((assignment, cutoff));
        } else if assignment.effective_end.is_none_or(|end| day < end) {
            active
                .entry(key(&assignment.actor))
                .and_modify(|current: &mut &Claim| {
                    if (current.effective_from, current.kind)
                        < (assignment.effective_from, assignment.kind)
                    {
                        *current = assignment;
                    }
                })
                .or_insert(assignment);
        }
    }
    let project_name = project.first()?.topic.as_str();
    let mut owners = active.into_values().collect::<Vec<_>>();
    match owners.as_slice() {
        [owner] => {
            let owner = *owner;
            let label = format!("{project_name} · {} · {}", owner.organization, owner.actor);
            if owner.kind == Kind::Handoff {
                let previous = dated
                    .iter()
                    .copied()
                    .filter(|candidate| {
                        candidate.effective_from < owner.effective_from
                            && !same_person(candidate, owner)
                    })
                    .max_by_key(|candidate| candidate.effective_from);
                if let Some(old) = previous {
                    owners.push(old);
                    if let Some(departure) = departures.iter().copied().find(|candidate| {
                        same_person(old, candidate)
                            && (old.effective_from..=owner.effective_from)
                                .contains(&candidate.effective_from)
                    }) {
                        owners.push(departure);
                    }
                    let mut result = memory("confirmed_handoff", label, day, &owners);
                    result.edges.push(Edge::new(
                        &owner.id,
                        &old.id,
                        "SUPERSEDES",
                        owner.evidence.confidence.min(old.evidence.confidence),
                    ));
                    return Some(result);
                }
            }
            Some(memory("current_owner", label, day, &owners))
        }
        [] => {
            let (old, departure) = ended
                .into_iter()
                .max_by_key(|(_, cutoff)| cutoff.effective_from)?;
            let label = format!(
                "{project_name} · {} · 当前负责人待确认（{} 已离职）",
                old.organization, old.actor
            );
            Some(memory(
                "successor_unverified",
                label,
                day,
                &[old, departure],
            ))
        }
        _ => Some(memory(
            "ownership_conflict",
            format!("{project_name} · {} · 负责人有冲突", owners[0].organization),
            day,
            &owners,
        )),
    }
}

fn followup(
    verifier: &mut Verify<'_>,
    generation: i64,
    memory: &Memory,
) -> Result<Vec<FactEvidence>> {
    let assignment = &memory.supports[0];
    let original_ids = memory
        .supports
        .iter()
        .map(|claim| claim.evidence.evidence_id.as_str())
        .collect::<BTreeSet<_>>();
    let directory = verifier.workspace.generation_dir(generation);
    let question = format!(
        "{} {} handoff successor owner takes over 交接 接任 负责人",
        assignment.topic, assignment.organization
    );
    let hits = lexical::search(&directory, &question, 24, None)?;
    let keys = hits.iter().map(|hit| hit.id.clone()).collect();
    let objects = verifier
        .workspace
        .lookup(generation, &keys)?
        .into_iter()
        .map(|object| (object.id.clone(), object))
        .collect::<BTreeMap<_, _>>();
    let mut candidates = Vec::new();
    for hit in hits {
        let Some(object) = objects.get(&hit.id) else {
            continue;
        };
        if original_ids.contains(object.id.as_str()) || !verifier.visible(&object.source) {
            continue;
        }
        if let Some(line) = object.text.lines().find(|line| {
            line.len() <= 512
                && phrase(line, &assignment.topic)
                && phrase(line, &assignment.organization)
                && any(
                    line,
                    &["takes over", "handoff", "successor", "交接", "接任", "接手"],
                )
        }) {
            candidates.push(facts::evidence(object, "local-evidence-search", line, 1.0)?);
            if candidates.len() >= 3 {
                break;
            }
        }
    }
    Ok(candidates)
}

fn lexical_score(question: &str, claim: &Claim) -> usize {
    let question = lexical::index_terms(question);
    let quote = lexical::index_terms(&claim.evidence.quote);
    let value = lexical::index_terms(&claim.value);
    let words = |text: &str| {
        text.split_whitespace()
            .map(str::to_owned)
            .collect::<BTreeSet<_>>()
    };
    let query = words(&question);
    let useful = |word: &str| {
        lexical::significant(word)
            && (word.chars().count() >= 3
                || (word.chars().count() == 2 && word.chars().all(lexical::han)))
            && !matches!(
                word,
                "can"
                    | "did"
                    | "how"
                    | "times"
                    | "something"
                    | "some"
                    | "past"
                    | "two"
                    | "weeks"
                    | "activities"
                    | "suggest"
                    | "work"
                    | "during"
            )
    };
    let terms = words(&quote);
    let values = words(&value);
    query
        .iter()
        .filter(|word| useful(word))
        .map(|word| 2 * usize::from(terms.contains(word)) + 2 * usize::from(values.contains(word)))
        .sum()
}

fn targeted(question: &str, claim: &Claim) -> bool {
    if let Some(topic) = personal::topic_for_count(question) {
        return claim.kind == Kind::Activity && claim.topic == topic.name;
    }
    match claim.kind {
        Kind::Activity => personal::ACTIVITIES.iter().any(|topic| {
            topic.name == claim.topic
                && (phrase(question, &claim.value) || personal::mentions(question, topic.cues))
        }),
        Kind::Preference if claim.topic == "commute_audio" => any(
            question,
            &["commute", "通勤", "podcast", "播客", "audiobook"],
        ),
        Kind::Preference => {
            phrase(question, &claim.topic)
                || phrase(question, &claim.value)
                || personal::preference(&claim.topic)
                    .is_some_and(|cues| personal::mentions(question, cues))
        }
        _ => false,
    }
}

fn same_topic(left: &Claim, right: &Claim) -> bool {
    left.kind == right.kind && same_person(left, right) && key(&left.topic) == key(&right.topic)
}

fn mentions_repeat(claim: &Claim) -> bool {
    any(
        &claim.evidence.quote,
        &[
            "another batch",
            "separate batch",
            "baked again",
            "another cake",
            "第二次",
            "又烤了",
            "另烤了",
        ],
    )
}

fn observation_terms(text: &str) -> BTreeSet<String> {
    lexical::index_terms(text)
        .split_whitespace()
        .filter(|word| lexical::significant(word))
        .map(str::to_owned)
        .collect()
}

fn possible_restatement(left: &Claim, right: &Claim) -> bool {
    if left.kind != Kind::Activity
        || !same_topic(left, right)
        || left.activity_item.is_empty()
        || left.activity_item != right.activity_item
        || mentions_repeat(left)
        || mentions_repeat(right)
    {
        return false;
    }
    if left.reported_date_only || right.reported_date_only {
        return left.topic == "event_attendance"
            && left.reported_date_only
            && right.reported_date_only
            && (left.effective_from - right.effective_from)
                .num_days()
                .abs()
                <= 30;
    }
    let left_item = observation_terms(&left.value);
    let right_item = observation_terms(&right.value);
    let qualifiers = |terms: &BTreeSet<String>| {
        terms
            .iter()
            .filter(|word| word.chars().count() > 1)
            .filter(|word| {
                !matches!(
                    word.as_str(),
                    "bread"
                        | "cake"
                        | "cookies"
                        | "cookie"
                        | "baguette"
                        | "recipe"
                        | "new"
                        | "面包"
                        | "蛋糕"
                        | "曲奇"
                        | "法棍"
                )
            })
            .cloned()
            .collect::<BTreeSet<_>>()
    };
    let left_qualifiers = qualifiers(&left_item);
    let right_qualifiers = qualifiers(&right_item);
    if !left_qualifiers.is_empty()
        && !right_qualifiers.is_empty()
        && left_qualifiers.is_disjoint(&right_qualifiers)
    {
        return false;
    }
    let shared = observation_terms(&left.evidence.quote)
        .intersection(&observation_terms(&right.evidence.quote))
        .count();
    if left.effective_from == right.effective_from && left.effective_end == right.effective_end {
        return shared >= 3;
    }
    if left.relative_phrase.is_empty()
        || left.relative_phrase != right.relative_phrase
        || (left.effective_from - right.effective_from)
            .num_days()
            .abs()
            > 14
    {
        return false;
    }
    shared >= 4
}

fn group_observations(mut items: Vec<Memory>) -> Vec<Memory> {
    items.sort_by_key(|item| {
        let claim = &item.supports[0];
        (
            !any(&claim.evidence.quote, &["for the first time", "第一次"]),
            claim.observed_on,
            item.id.clone(),
        )
    });
    let mut grouped: BTreeMap<_, Vec<Memory>> = BTreeMap::new();
    for mut item in items {
        let claim = &item.supports[0];
        let key = (
            claim.actor_scope.clone(),
            claim.activity_item.clone(),
            (claim.kind != Kind::Activity).then(|| item.id.clone()),
        );
        let group = grouped.entry(key).or_default();
        if let Some(existing) = group
            .iter_mut()
            .find(|existing| possible_restatement(&existing.supports[0], claim))
        {
            existing.edges.push(Edge::new(
                &existing.supports[0].id,
                &claim.id,
                "POSSIBLE_RESTATEMENT",
                existing.supports[0]
                    .evidence
                    .confidence
                    .min(claim.evidence.confidence),
            ));
            existing.edges.push(Edge::new(
                &claim.id,
                &claim.evidence.evidence_id,
                "SUPPORTED_BY",
                claim.evidence.confidence,
            ));
            existing.supports.append(&mut item.supports);
        } else {
            group.push(item);
        }
    }
    grouped.into_values().flatten().collect()
}

pub fn search(data: &Path, question: &str, options: Options) -> Result<Results> {
    ensure!(
        question.trim().len() <= 4096 && (1..=20).contains(&options.limit),
        "invalid proactive query budget"
    );
    let day = options.as_of.unwrap_or_else(today);
    let since = options.since.or_else(|| {
        any(
            question,
            &[
                "past two weeks",
                "last two weeks",
                "过去两周",
                "最近两周",
                "过去14天",
            ],
        )
        .then(|| day.checked_sub_days(Days::new(14)))
        .flatten()
    });
    ensure!(
        since.is_none_or(|since| since <= day),
        "invalid activity window"
    );
    let workspace = Workspace::open(data, None, false)?;
    let _reader = workspace.reader()?;
    let scope_limited = workspace.origin.is_some();
    let generation = workspace
        .active()?
        .context("no published generation; ingest first")?;
    let State { claims, memories } = load(&workspace, generation)?;
    let mut verifier = Verify {
        workspace: &workspace,
        roots: workspace.roots()?,
        files: BTreeMap::new(),
    };
    let mut result = Vec::new();
    let mut projects: BTreeMap<_, Vec<_>> = BTreeMap::new();
    let mut departures = Vec::new();
    for claim in claims
        .iter()
        .filter(|claim| !matches!(claim.kind, Kind::Preference | Kind::Activity))
    {
        if claim.effective_from > day || !verifier.visible(&claim.evidence.source) {
            continue;
        }
        if claim.kind == Kind::Departure {
            departures.push(claim);
        } else if question.is_empty() || phrase(question, &claim.topic) {
            projects
                .entry((key(&claim.organization), key(&claim.topic)))
                .or_default()
                .push(claim);
        }
    }
    if question.trim().is_empty()
        || any(
            question,
            &[
                "owner",
                "lead",
                "responsible",
                "handoff",
                "successor",
                "负责人",
                "负责",
                "接任",
                "交接",
                "冲突",
            ],
        )
    {
        for project in projects.values().take(options.limit) {
            if let Some(mut item) = assignments(project, &departures, day) {
                if item.kind == "successor_unverified" {
                    item.candidates = followup(&mut verifier, generation, &item)?;
                    for candidate in &item.candidates {
                        item.edges.push(Edge::new(
                            &item.id,
                            &candidate.evidence_id,
                            "CHECK_HANDOFF_EVIDENCE",
                            candidate.confidence,
                        ));
                    }
                }
                if scope_limited {
                    if item.kind == "current_owner" {
                        item.kind = "documented_owner".into();
                    }
                    if item.kind == "confirmed_handoff" {
                        item.kind = "documented_handoff".into();
                    }
                    item.summary = format!("当前授权材料 · {}", item.summary);
                }
                result.push(item);
            }
        }
    }
    let mut candidates = Vec::new();
    for item in memories {
        let claim = &item.supports[0];
        let last_day = claim.effective_end.unwrap_or(claim.effective_from);
        if claim.effective_from > day
            || since.is_some_and(|since| claim.reported_date_only || last_day < since)
            || !targeted(question, claim)
        {
            continue;
        }
        if !verifier.visible(&claim.evidence.source) {
            continue;
        }
        candidates.push(item);
    }
    let candidates = group_observations(candidates);
    let mut ranked = Vec::new();
    let mut peers = Vec::new();
    for item in &candidates {
        peers.push(item);
        let mut score = item
            .supports
            .iter()
            .map(|claim| lexical_score(question, claim))
            .max()
            .unwrap_or(0);
        if score == 0 && claim_supported_by_topic(question, &item.supports[0]) {
            score = 1;
        }
        if score > 0 {
            ranked.push((score, item));
        }
    }
    ranked.sort_by_key(|(score, item)| (std::cmp::Reverse(*score), &item.id));
    let available = options.limit.saturating_sub(result.len());
    let anchors = ranked
        .iter()
        .take(available)
        .map(|(_, item)| *item)
        .collect::<Vec<_>>();
    let mut seen = BTreeSet::new();
    if options.expand && !anchors.is_empty() && available >= 2 {
        // A bounded typed step over the same speaker and topic. The typed link
        // cannot merge events or turn undated/future events into occurrences.
        let direct = ranked
            .iter()
            .take(available)
            .take_while(|(score, _)| *score > 1)
            .count();
        let seeds = &anchors[..(available / 2).max(direct).min(anchors.len())];
        for item in seeds {
            seen.insert(item.id.clone());
            result.push((*item).clone());
        }
        let mut related = Vec::new();
        for peer in peers {
            let target = &peer.supports[0];
            if seen.contains(&peer.id) {
                continue;
            }
            let link = seeds
                .iter()
                .filter(|anchor| same_topic(&anchor.supports[0], target))
                .map(|anchor| {
                    let source = &anchor.supports[0];
                    Edge::new(
                        &anchor.id,
                        &peer.id,
                        "SAME_ACTOR_TOPIC",
                        source.evidence.confidence.min(target.evidence.confidence),
                    )
                })
                .max_by(|a, b| a.weight.total_cmp(&b.weight));
            if let Some(link) = link {
                related.push((lexical_score(question, target), link, peer));
            }
        }
        related.sort_by(|a, b| {
            b.0.cmp(&a.0)
                .then_with(|| b.1.weight.total_cmp(&a.1.weight))
                .then_with(|| {
                    b.2.supports[0]
                        .effective_from
                        .cmp(&a.2.supports[0].effective_from)
                })
                .then_with(|| a.2.id.cmp(&b.2.id))
        });
        for (_, link, peer) in related {
            if result.len() == options.limit {
                break;
            }
            if seen.insert(peer.id.clone()) {
                let mut expanded = peer.clone();
                expanded.edges.push(link);
                result.push(expanded);
            }
        }
    }
    for anchor in anchors {
        if result.len() == options.limit {
            break;
        }
        if seen.insert(anchor.id.clone()) {
            result.push(anchor.clone());
        }
    }
    ensure!(
        workspace.active()? == Some(generation),
        "knowledge generation changed; retry"
    );
    Ok(Results {
        generation,
        scope_limited,
        memories: result,
    })
}

fn claim_supported_by_topic(question: &str, claim: &Claim) -> bool {
    (claim.kind == Kind::Preference
        && personal::preference(&claim.topic)
            .is_some_and(|cues| personal::mentions(question, cues)))
        || (claim.kind == Kind::Activity
            && claim.topic != "baking"
            && personal::topic_for_count(question).is_some_and(|topic| topic.name == claim.topic))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{facts::ObjectDraft, ingest, ingestion::ScanOptions};
    use serde_json::json;

    #[tokio::test]
    async fn historical_conflicts_handoffs_and_missing_originals() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let root = temp.path().join("source");
        let data = temp.path().join("workspace");
        std::fs::create_dir(&root)?;
        let material = [
            (
                "old.txt",
                "2024-01-01 Ada is the sole owner of Apollo at Acme.",
            ),
            (
                "overlap.txt",
                "2024-01-15 Ben is the sole owner of Apollo at Acme, through 2024-01-31.",
            ),
            ("leave.txt", "Ada left Acme on 2024-02-01."),
            (
                "lead.txt",
                "Cara is a candidate for the Apollo handoff at Acme.",
            ),
            ("other.txt", "Ada left Beta on 2024-01-05."),
            ("handoff.txt", "2024-02-10 Dan takes over Apollo at Acme."),
        ];
        for (name, line) in material {
            std::fs::write(root.join(name), line)?;
        }
        ingest(&data, &root, ScanOptions::default()).await?;
        let batch = facts::prepare_proactive(&data, &root, 16)?;
        let mut drafts = Vec::new();
        for input in &batch.inputs {
            let describe = if input.text.contains("sole owner") {
                let actor = if input.text.contains(" Ada ") {
                    "Ada"
                } else {
                    "Ben"
                };
                let end = (actor == "Ben").then_some("2024-01-31");
                Some((
                    "owner",
                    actor,
                    "Apollo",
                    "Acme",
                    if actor == "Ada" {
                        "2024-01-01"
                    } else {
                        "2024-01-15"
                    },
                    end,
                ))
            } else if input.text.contains("left Acme") {
                Some(("departure", "Ada", "", "Acme", "2024-02-01", None))
            } else if input.text.contains("left Beta") {
                Some(("departure", "Ada", "", "Beta", "2024-01-05", None))
            } else if input.text.contains("takes over") {
                Some(("handoff", "Dan", "Apollo", "Acme", "2024-02-10", None))
            } else {
                None
            };
            let claims = describe.map(|(kind, actor, topic, organization, start, end)| json!({
                "kind":kind, "actor":actor, "organization":organization, "topic":topic, "valid_from":start,
                "valid_to":end, "quote":input.text.trim(), "confidence":0.94
            })).into_iter().collect::<Vec<_>>();
            drafts.push(serde_json::from_value::<ObjectDraft>(json!({
                "object_id":input.object_id, "entities":[], "relations":[], "claims":claims
            }))?);
        }
        assert_eq!(facts::publish(&data, &batch, "test", &drafts)?.claims, 5);
        refresh(&data)?;
        let at = |date: &str| {
            search(
                &data,
                "Who is the owner of Apollo?",
                Options {
                    as_of: Some(date.parse().unwrap()),
                    limit: 5,
                    ..Default::default()
                },
            )
            .map(|result| result.memories)
        };
        assert!(at("2024-01-10")?[0].summary.contains("Ada"));
        let conflict = &at("2024-01-20")?[0];
        assert_eq!(conflict.kind, "ownership_conflict");
        assert!(
            conflict
                .edges
                .iter()
                .any(|link| link.relation == "CONFLICTS_WITH")
        );
        let waiting = &at("2024-02-05")?[0];
        assert_eq!(waiting.kind, "successor_unverified");
        assert!(
            waiting
                .candidates
                .iter()
                .any(|proof| proof.quote.contains("Cara"))
        );
        assert!(!waiting.summary.contains("Cara"));
        assert!(
            waiting
                .edges
                .iter()
                .any(|link| link.relation == "DERIVED_FROM")
        );
        let handoff = &at("2024-02-11")?[0];
        assert_eq!(handoff.kind, "confirmed_handoff");
        assert!(handoff.summary.contains("Dan"));
        assert!(
            handoff
                .edges
                .iter()
                .any(|link| link.relation == "SUPERSEDES")
        );
        std::fs::write(root.join("handoff.txt"), "This notice was withdrawn.")?;
        assert_eq!(at("2024-02-11")?[0].kind, "successor_unverified");
        Ok(())
    }

    #[test]
    fn event_dates_preserve_uncertainty() {
        let day: NaiveDate = "2023-05-30".parse().unwrap();
        let (start, end) = relative(day, "last weekend").unwrap();
        assert_eq!(start.to_string(), "2023-05-27");
        assert_eq!(end.unwrap().to_string(), "2023-05-28");
        assert!(relative(day, "sometime recently").is_none());
    }
}
