use std::collections::{BTreeMap, BTreeSet};

use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::sync::mpsc;

use super::{Endpoint, Sample, model_sample};
use crate::{
    Fault,
    claims::{Direction, MAX_CLAIMS},
    is_id,
};
mod learning;

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Draft {
    id: String,
    statement: String,
}

#[derive(Deserialize)]
struct Drafts {
    claims: Vec<Draft>,
}

#[derive(Deserialize)]
struct Review {
    id: String,
    #[serde(default)]
    evidence: Vec<Selection>,
    need: Option<String>,
    direction: Option<Direction>,
    focus: Option<usize>,
    resolved_statement: Option<String>,
}

#[derive(Deserialize)]
struct Selection {
    source: usize,
    quote: String,
}

struct Candidate {
    object: String,
    version: i64,
    excerpt: String,
    location: Value,
    for_claim: Option<String>,
}

#[derive(Default)]
struct Recovery {
    rejected: BTreeSet<(String, i64)>,
    rejected_bindings: BTreeSet<String>,
    searches: Vec<Value>,
    new_sources: Vec<Vec<(String,i64)>>,
    reason: &'static str,
}

impl Recovery {
    fn rejects(&self, item: &Candidate) -> bool {
        self.rejected.contains(&(item.object.clone(), item.version))
    }
}

fn add_candidates(pool: &mut Vec<Candidate>, rows: &Value, for_claim: Option<&str>, limit: usize) {
    let mut bytes = 0;
    for row in rows.as_array().into_iter().flatten().take(limit) {
        let (Some(object), Some(version), Some(excerpt)) = (
            row["object_id"].as_str(),
            row["file_version"].as_i64(),
            row["excerpt"].as_str(),
        ) else {
            continue;
        };
        if object.contains(':') && !object.starts_with("snapshot:") {
            continue;
        }
        if excerpt.trim().is_empty()
            || pool.iter().any(|item| {
                item.object == object && item.version == version && item.excerpt == excerpt
            })
        {
            continue;
        }
        if bytes + excerpt.len() > 4800 {
            break;
        }
        bytes += excerpt.len();
        pool.push(Candidate { object:object.into(),version,
            excerpt:excerpt.into(),for_claim:for_claim.map(str::to_owned),
            location:json!({"file":row["file_name"],"page":row["page"],"line":row["start_line"],
                "message":row["message"],"message_id":row["message_id"],"decision":row["decision"]}) });
    }
}

fn packet(
    pool: &[Candidate],
    active: Option<&BTreeSet<&str>>,
    prioritize_follow_up: bool,
    recovery: &BTreeMap<String, Recovery>,
) -> Vec<Value> {
    let mut rows = Vec::new();
    let mut bytes = 0;
    let mut add = |index, row: &Candidate| {
        if bytes + row.excerpt.len() > 4800 || rows.len() == 10 {
            return;
        }
        let mut rejected_for: Vec<&str> = Vec::new();
        if let Some(active) = active {
            rejected_for.extend(
                active
                    .iter()
                    .copied()
                    .filter(|id| recovery.get(*id).is_some_and(|r| r.rejects(row))),
            );
            if rejected_for.len() == active.len() {
                return;
            }
        }
        bytes += row.excerpt.len();
        rows.push(json!({"source":index,"excerpt":row.excerpt,"location":row.location,"for_claim":row.for_claim,
            "rejected_for":rejected_for}));
    };
    if prioritize_follow_up {
        for (i, row) in pool.iter().enumerate().rev().filter(|(_, row)| {
            row.for_claim
                .as_deref()
                .is_some_and(|id| active.is_some_and(|ids| ids.contains(id)))
        }) {
            add(i, row);
        }
    }
    for (i, row) in pool
        .iter()
        .enumerate()
        .filter(|(_, row)| row.for_claim.is_none())
    {
        add(i, row);
    }
    rows
}

fn claim_payload(
    draft: &Draft,
    review: Option<&Review>,
    pool: &[Candidate],
    shown: &BTreeSet<usize>,
    recovery: &Recovery,
) -> Value {
    let mut evidence = Vec::new();
    let mut need = review
        .and_then(|review| review.need.as_deref())
        .map(|query| {
            if !query.trim().is_empty() && query.len() <= 480 {
                query
            } else {
                &draft.statement
            }
        });
    if let Some(review) = review {
        if review.evidence.len() <= 3 {
            for selection in &review.evidence {
                if let Some(item) = pool.get(selection.source).filter(|item| {
                    shown.contains(&selection.source)
                        && !recovery.rejects(item)
                        && !selection.quote.trim().is_empty()
                        && selection.quote.len() <= 1200
                }) {
                    evidence.push(json!({"object_id":item.object,"file_version":item.version,"quote":selection.quote.trim()}));
                }
            }
        }
        if evidence.len() != review.evidence.len() && need.is_none() {
            need = Some(&draft.statement);
        }
    }
    if evidence.is_empty() && need.is_none() {
        need = Some(&draft.statement);
    }
    let statement = review
        .and_then(|row| row.resolved_statement.as_deref())
        .filter(|resolved| {
            draft.statement.trim_end().ends_with(['?', '？'])
                && !resolved.trim().is_empty()
                && resolved.len() <= 640
                && !resolved.ends_with(['?', '？'])
        })
        .unwrap_or(&draft.statement);
    if statement.trim_end().ends_with(['?', '？']) {
        evidence.clear();
        need = need.or(Some(&draft.statement));
    }
    let mut claim = json!({"id":draft.id,"statement":statement,"evidence":evidence});
    if let Some(query) = need {
        let mut end = query.len().min(480);
        while !query.is_char_boundary(end) {
            end -= 1;
        }
        claim["gap_query"] = json!(&query[..end]);
    }
    claim
}

fn selected_review<'a>(reviews: &'a [Review], id: &str) -> Option<&'a Review> {
    let mut matches = reviews.iter().filter(|review| review.id == id);
    let review = matches.next()?;
    matches.next().is_none().then_some(review)
}

fn binding_key(evidence: &Value) -> String {
    let mut keys: Vec<_> = evidence
        .as_array()
        .into_iter()
        .flatten()
        .map(|item| json!([item["object_id"], item["file_version"], item["quote"]]).to_string())
        .collect();
    keys.sort();
    keys.dedup();
    keys.join("\n")
}

struct GapStrategy<'a> {
    round: usize,
    fallback_query: &'a str,
    learned_route: Option<Direction>,
}

fn search_gap(
    payload: &mut Value,
    review: Option<&Review>,
    pool: &[Candidate],
    shown: &BTreeSet<usize>,
    state: &Recovery,
    strategy: GapStrategy<'_>,
) {
    let GapStrategy { round, fallback_query, learned_route } = strategy;
    let requested = review.and_then(|row| row.direction).or(learned_route);
    let mut direction = requested.unwrap_or(if round == 0 {
        Direction::Prepared
    } else {
        Direction::Lexical
    });
    let mut focus = review.and_then(|row| row.focus).and_then(|i| {
        shown
            .contains(&i)
            .then(|| &pool[i])
            .filter(|item| is_id(&item.object) && !state.rejects(item))
    });
    if direction == Direction::Linked && focus.is_none() {
        direction = Direction::Contextual;
    }
    // A repeated gap moves to a different retrieval method rather than rerunning
    // the same broad route with cosmetically different wording.
    if state
        .searches
        .iter()
        .any(|old| old["direction"] == json!(direction))
    {
        direction = if direction == Direction::Lexical {
            Direction::Contextual
        } else {
            Direction::Lexical
        };
        focus = None;
    }
    if payload["gap_query"].is_null() {
        let mut end = fallback_query.len().min(480);
        while !fallback_query.is_char_boundary(end) {
            end -= 1;
        }
        payload["gap_query"] = json!(&fallback_query[..end]);
    }
    payload["evidence"] = json!([]);
    payload["gap_direction"] = json!(direction);
    if direction == Direction::Linked
        && let Some(item) = focus
    {
        payload["gap_focus"] = json!(item.object);
    }
}

async fn audit(
    requests: &mpsc::Sender<Sample>,
    parent: &str,
    question: &str,
    submitted: &[Value],
    checked: &Value,
    pool: &[Candidate],
    drafts: &[Draft],
) -> Result<BTreeSet<String>> {
    let audit: Vec<_> = checked["claims"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|row| row["status"] == "quotes_verified")
        .filter_map(|row| {
            let draft = submitted.iter().find(|item| item["id"] == row["id"])?;
            let evidence: Vec<_> = row["evidence"]
                .as_array()?
                .iter()
                .map(|proof| {
                    let mut proof = proof.clone();
                    if let Some(candidate) = pool.iter().find(|item| {
                        item.object == proof["object_id"]
                            && item.version == proof["file_version"]
                            && item.location["decision"].is_object()
                    }) {
                        proof["decision_projection"] = candidate.location["decision"].clone();
                    }
                    proof
                })
                .collect();
            let open_aspect = drafts
                .iter()
                .find(|item| row["id"] == item.id && draft["statement"] != item.statement)
                .map(|item| &item.statement);
            Some(
                json!({"id":draft["id"],"statement":draft["statement"],"evidence":evidence,
                "open_aspect":open_aspect}),
            )
        })
        .collect();
    if audit.is_empty() {
        return Ok(BTreeSet::new());
    }
    let response = model_sample(requests,parent,json!({
        "task":"audit_claims","question":question,"claims":audit,
        "instruction":"Independently check each statement under its assigned quotes. Return JSON {supported_ids:[\"exact id\"]}. Reject contradictions and partial evidence. Every statement must directly answer a requested aspect. Reject background-only facts, unrelated attributes of the right subject, and values from other versions unless a comparison is requested. Missing information cannot be supported by an unrelated quote. If open_aspect is present, the statement must answer that exact aspect with the same subject, scope and time. Follow the actual condition and return value in code. Decision projection metadata gives the verified effective policy for its subject at its as-of date. An earlier effective date is expected. A confirmed dated decision remains effective until replaced or withdrawn. Accept an ID only with enough quotes from the requested sources."
    })).await?;
    let parsed: Value = serde_json::from_str(&response).unwrap_or_default();
    Ok(parsed["supported_ids"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .filter(|id| audit.iter().any(|row| row["id"] == *id))
        .map(str::to_owned)
        .collect())
}

async fn invoke(endpoint: &Endpoint, args: &Value, name: &str, mut input: Value) -> Result<Value> {
    if let Some(workspace) = args.get("workspace_id") {
        input["workspace_id"] = workspace.clone();
    }
    endpoint.invoke(name, &input).await
}

async fn check(
    endpoint: &Endpoint,
    args: &Value,
    generation: &Value,
    claims: &[Value],
    follow_up: bool,
) -> Result<Value> {
    let mut input = json!({"claims":claims,"follow_up":follow_up});
    if generation.is_i64() {
        input["generation"] = generation.clone();
    }
    invoke(endpoint, args, "check_claim_citations", input).await
}

pub(super) async fn run(
    endpoint: &Endpoint,
    args: &Value,
    requests: mpsc::Sender<Sample>,
    parent: String,
    learn: bool,
) -> Result<Value> {
    let question = crate::backend::query_text(args, "question", 4096)?;
    ensure!(
        args.as_object()
            .is_some_and(|fields| fields.keys().all(|name| {
                matches!(
                    name.as_str(),
                    "question"
                        | "task"
                        | "workspace_id"
                        | "use_procedures"
                        | "draft_claims"
                        | "procedure_key"
                )
            }))
            && args.get("use_procedures").is_none_or(Value::is_boolean),
        Fault("invalid_arguments")
    );
    let tools = endpoint.tools().await?;
    let procedure_key = args.get("procedure_key").and_then(Value::as_str);
    ensure!(
        if learn {
            args.get("procedure_key").is_none() || procedure_key.is_some_and(|key| is_id(key) && key.len() <= 90)
        } else {
            args.get("procedure_key").is_none()
        },
        Fault("invalid_arguments")
    );
    if learn {
        ensure!(
            ["recall_memories", "apply_knowledge_change"]
                .iter()
                .all(|name| tools.iter().any(|tool| tool["name"] == *name)),
            Fault("permission_denied")
        );
    }
    ensure!(
        tools
            .iter()
            .any(|tool| tool["name"] == "check_claim_citations"),
        Fault("permission_denied")
    );
    let base = invoke(endpoint,args,"search_knowledge",
        json!({"query":question,"limit":10,"retrieval_mode":"prepared","graph":true,"compile_context":true})).await?;
    let generation = base["generation"].clone();
    let mut pool = Vec::new();
    add_candidates(
        &mut pool,
        base["context"]
            .get("citations")
            .unwrap_or(&base["citations"]),
        None,
        10,
    );
    let mut procedures = Vec::new();
    let reuse = args["use_procedures"].as_bool().unwrap_or_else(|| {
        let question = question.to_lowercase();
        [
                "流程",
                "按上次",
                "复跑",
                "runbook",
                "workflow",
                "procedure",
                "as before",
                "repeat the",
            ]
            .iter()
            .any(|cue| question.contains(cue))
    });
    if args["use_procedures"] != false && tools.iter().any(|tool| tool["name"] == "recall_memories") {
        match invoke(
            endpoint,
            args,
            "recall_memories",
            if reuse { json!({"query":question,"limit":2,"mode":"semantic","memory_kind":"procedure"}) }
            else { json!({"limit":12,"mode":"lexical","memory_kind":"procedure"}) },
        )
        .await
        {
            Ok(result) => {
                procedures.extend(
                    result["citations"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter(|row| reuse || (row["procedure"]["verified_generation"].is_i64()
                            && learning::applicable(question, &row["procedure"])))
                        .take(if reuse { 2 } else { 1 })
                        .map(|row| {
                            json!({"title":row["title"],"object_id":row["object_id"],
                        "file_version":row["file_version"],"procedure":row["procedure"]})
                        }),
                );
            }
            Err(error)
                if error.downcast_ref::<Fault>().is_some_and(|e| {
                    matches!(
                        e.0,
                        "permission_denied" | "engine_unavailable" | "query_failed"
                    )
                }) => {}
            Err(error) => return Err(error),
        }
    }
    let learned_route: Option<Direction> = procedures.iter().find_map(|row|
        serde_json::from_value(row["procedure"]["recovery_mode"].clone()).ok());
    let drafts: Vec<Draft> = if args.get("draft_claims").is_some() {
        serde_json::from_value(args["draft_claims"].clone())
            .map_err(|_| Fault("invalid_arguments"))?
    } else {
        let output = model_sample(&requests,&parent,json!({
            "task":"draft_claims","question":question,"sources":packet(&pool,None,false,&BTreeMap::new()),
            "procedure_hints":procedures,
            "instruction":"Return JSON {claims:[{id:\"c1\",statement:\"one atomic candidate answer\"}]}. Emit only claims that directly answer the requested attributes in the requested version. Do not add background, draft values, explanations of discarded alternatives or file names unless asked. Include subject, scope and effective date when relevant. Include one unresolved claim phrased as a question for each requested aspect with insufficient evidence. Up to 8. Group originals by the relevant learned evidence roles, including competing and missing evidence. Procedures may guide what to verify and cannot support facts."
        })).await?;
        serde_json::from_str::<Drafts>(&output)
            .map_err(|_| Fault("invalid_model_output"))?
            .claims
    };
    let mut ids = BTreeSet::new();
    ensure!(
        !drafts.is_empty()
            && drafts.len() <= MAX_CLAIMS
            && drafts.iter().all(|d| is_id(&d.id)
                && ids.insert(&d.id)
                && !d.statement.trim().is_empty()
                && d.statement.len() <= 640),
        Fault("invalid_arguments")
    );

    let mut bindings = BTreeMap::new();
    let mut recovery: BTreeMap<_, _> = drafts
        .iter()
        .map(|draft| (draft.id.clone(), Recovery::default()))
        .collect();
    let mut follow_up_searches = 0;
    for round in 0..=2 {
        let open: Vec<_> = drafts
            .iter()
            .filter(|d| !bindings.contains_key(&d.id))
            .collect();
        let active: BTreeSet<_> = open.iter().map(|claim| claim.id.as_str()).collect();
        let sources = packet(&pool, Some(&active), round > 0, &recovery);
        let shown: BTreeSet<_> = sources
            .iter()
            .filter_map(|row| row["source"].as_u64().map(|i| i as usize))
            .collect();
        let reviews = if sources.is_empty() {
            Vec::new()
        } else {
            let output = model_sample(&requests,&parent,json!({
                "task":"review_claims","question":question,"claims":open,"sources":sources,
                "retrieval_history":open.iter().filter_map(|draft| {
                    let state = &recovery[&draft.id];
                    (!state.searches.is_empty()).then(|| json!({"id":draft.id,"searches":state.searches}))
                }).collect::<Vec<_>>(),
                "procedure_hints":if args.get("draft_claims").is_some() && round == 0 { procedures.as_slice() } else { &[] },
                "instruction":"Return JSON {reviews:[{id:\"exact claim id\",evidence:[{source:0,quote:\"verbatim supporting words\"}],need:null}]}. Bind distinct originals when asked for different source categories. Read actual conditions and return values. As of a date means latest effective date on or before it. Never reuse a source for a claim listed in its rejected_for. For insufficient evidence give need as a SHORT NEW SEARCH QUERY (file, symbol, literal, alias, or missing facet). Consult retrieval_history and change the route or entity when a prior search failed. Optional direction is prepared (cross-source proof), lexical (exact terms, filenames, symbols), contextual (surrounding dialog), hybrid (paraphrases), or linked (give focus as the index of a relevant source whose graph neighbors are needed). Keep evidence empty when it cannot support the claim. A claim ending in a question mark is an open aspect; when evidence resolves it, set resolved_statement to the precise factual answer. Preserve other claims and never claim a fact from a procedure."
            })).await?;
            let decoded: Value = serde_json::from_str(&output).unwrap_or_default();
            serde_json::from_value::<Vec<Review>>(decoded["reviews"].clone()).unwrap_or_default()
        };
        let drafts_payload: Vec<_> = open
            .iter()
            .map(|draft| {
                claim_payload(
                    draft,
                    selected_review(&reviews, &draft.id),
                    &pool,
                    &shown,
                    &recovery[&draft.id],
                )
            })
            .collect();
        let mut drafts_payload = drafts_payload;
        for payload in &mut drafts_payload {
            let id = payload["id"]
                .as_str()
                .ok_or(Fault("invalid_engine_result"))?;
            if recovery[id]
                .rejected_bindings
                .contains(&binding_key(&payload["evidence"]))
            {
                payload["evidence"] = json!([]);
            }
        }
        let checked = check(endpoint, args, &generation, &drafts_payload, false).await?;
        let passed = audit(
            &requests,
            &parent,
            question,
            &drafts_payload,
            &checked,
            &pool,
            &drafts,
        )
        .await?;
        let mut missing = Vec::new();
        for (mut payload, draft) in drafts_payload.into_iter().zip(open) {
            let id = payload["id"]
                .as_str()
                .ok_or(Fault("invalid_engine_result"))?
                .to_owned();
            if passed.contains(&id) {
                bindings.insert(id, payload);
            } else {
                let state = recovery
                    .get_mut(&id)
                    .ok_or(Fault("invalid_engine_result"))?;
                let row = checked["claims"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .find(|row| row["id"] == id)
                    .ok_or(Fault("invalid_engine_result"))?;
                let key = binding_key(&payload["evidence"]);
                if !key.is_empty() && row["status"] == "quotes_verified" {
                    state.reason = "semantic_rejection";
                    state.rejected_bindings.insert(key);
                    let originals: BTreeSet<_> = row["evidence"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter_map(|proof| {
                            Some((
                                proof["object_id"].as_str()?.to_owned(),
                                proof["file_version"].as_i64()?,
                            ))
                        })
                        .collect();
                    if originals.len() == 1 {
                        state.rejected.extend(originals);
                    }
                } else {
                    state.reason = if row["rejected"].as_u64().unwrap_or(0) > 0 {
                        "quote_mismatch"
                    } else {
                        "missing_evidence"
                    };
                }
                if round < 2 {
                    search_gap(
                        &mut payload,
                        selected_review(&reviews, &id),
                        &pool,
                        &shown,
                        state,
                        GapStrategy {
                            round,
                            fallback_query: if round == 0 { &draft.statement } else { question },
                            learned_route: learned_route.filter(|_| round == 0),
                        },
                    );
                    missing.push(payload);
                }
            }
        }
        if !missing.is_empty() {
            let before_wave = pool.len();
            let result = check(endpoint, args, &generation, &missing, true).await?;
            follow_up_searches += result["follow_up_searches"].as_u64().unwrap_or(0);
            for row in result["claims"]
                .as_array()
                .ok_or(Fault("invalid_engine_result"))?
            {
                let id = row["id"].as_str().ok_or(Fault("invalid_engine_result"))?;
                let state = recovery.get_mut(id).ok_or(Fault("invalid_engine_result"))?;
                if let Some(mut attempt) = row.get("follow_up").cloned() {
                    let before = pool.len();
                    let alternate: Vec<_> = row["candidates"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter(|row| {
                            let key = (
                                row["object_id"].as_str().unwrap_or_default().to_owned(),
                                row["file_version"].as_i64().unwrap_or_default(),
                            );
                            !state.rejected.contains(&key)
                        })
                        .collect();
                    add_candidates(&mut pool, &json!(alternate), Some(id), 4);
                    attempt["new_candidates"] = json!(pool.len() - before);
                    attempt["trigger"] = json!(state.reason);
                    state.new_sources.push(pool[before..].iter().map(|candidate| (candidate.object.clone(),candidate.version)).collect());
                    state.searches.push(attempt);
                }
            }
            if round == 1 && pool.len() == before_wave {
                break;
            }
        }
        if bindings.len() == drafts.len() {
            break;
        }
    }

    // Check all accepted quotes again after the last search/review. No candidate
    // or rejected quote is returned to the user as a supporting citation.
    let mut verified = BTreeMap::new();
    let statements: BTreeMap<_, _> = bindings
        .iter()
        .map(|(id, row)| (id.clone(), row["statement"].clone()))
        .collect();
    if !bindings.is_empty() {
        let submitted: Vec<_> = bindings.into_values().collect();
        for row in check(endpoint, args, &generation, &submitted, false).await?["claims"]
            .as_array()
            .ok_or(Fault("invalid_engine_result"))?
        {
            if row["status"] == "quotes_verified" {
                verified.insert(
                    row["id"]
                        .as_str()
                        .ok_or(Fault("invalid_engine_result"))?
                        .to_owned(),
                    row["evidence"].clone(),
                );
            }
        }
    }
    let claims: Vec<_> = drafts.iter().map(|draft| match verified.get(&draft.id) {
        Some(evidence) => json!({"id":draft.id,"statement":statements[&draft.id],"status":"supported","evidence":evidence}),
        None => json!({"id":draft.id,"status":"uncertain","unverified_statement":draft.statement,
                       "reason":"insufficient_claim_evidence","evidence":[]})
    }).collect();
    for (id, state) in &mut recovery {
        let Some(proofs) = verified.get(id).and_then(Value::as_array) else { continue };
        for (attempt, added) in state.searches.iter_mut().zip(&state.new_sources) {
            attempt["contributed"] = json!(proofs.iter().any(|proof| added.iter().any(|(object,version)|
                proof["object_id"] == *object && proof["file_version"] == *version)));
        }
    }
    let retrieval_diagnostics: Vec<_> = recovery
        .iter()
        .filter(|(_, state)| !state.searches.is_empty())
        .map(|(id, state)| {
            json!({"id":id,"attempts":state.searches,"rejected_sources":state.rejected.len(),
             "outcome":if verified.contains_key(id) { "recovered" } else { "unresolved" }})
        })
        .collect();
    let mut result = json!({"status":if verified.len() == drafts.len() {"answered"} else {"partial"},
        "model_route":"host","generation":generation,"follow_up_searches":follow_up_searches,
        "procedures_consulted":procedures,"claims":claims,"retrieval_diagnostics":retrieval_diagnostics});
    if learn {
        let key = procedure_key.unwrap_or_default();
        result["learning"] = match learning::learn(endpoint, args, &requests, &parent, key, &result)
            .await
        {
            Ok(value) => value,
            Err(error) => match error.downcast_ref::<Fault>().map(|fault| fault.0) {
                Some("conflict" | "workspace_busy" | "stale_evidence") => {
                    json!({"status":"deferred","reason":"procedure_or_evidence_changed"})
                }
                Some("host_model_declined" | "invalid_model_output" | "host_model_unavailable") => {
                    json!({"status":"review_required","reason":"procedure_sampling_unavailable"})
                }
                _ => return Err(error),
            },
        };
    }
    Ok(result)
}
