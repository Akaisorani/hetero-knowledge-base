use std::collections::{BTreeMap, BTreeSet};

use anyhow::Result;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::sync::mpsc;

/// Match independent terms in the current request. Never execute text from a memory.
pub(super) fn applicable(question: &str, procedure: &Value) -> bool {
    let lower = question.to_lowercase();
    let mut matched = BTreeSet::new();
    for word in procedure["cues"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
    {
        let term = word.trim().to_lowercase();
        if term.chars().count() < 2 {
            continue;
        }
        let present = lower.match_indices(&term).any(|(start, _)| {
            if !term.is_ascii() {
                return true;
            }
            let before = lower[..start].chars().next_back();
            let after = lower[start + term.len()..].chars().next();
            !before.is_some_and(|c| c.is_ascii_alphanumeric())
                && !after.is_some_and(|c| c.is_ascii_alphanumeric())
        });
        if present {
            matched.insert(term);
        }
    }
    matched
        .iter()
        .any(|a| matched.iter().any(|b| !a.contains(b) && !b.contains(a)))
}

fn auto_key(question: &str) -> String {
    let words = question
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase();
    format!("auto-{:x}", Sha256::digest(words.as_bytes()))
}

use super::{Endpoint, Sample, invoke, model_sample};
use crate::{Fault, memory};

pub(super) async fn learn(
    endpoint: &Endpoint,
    args: &Value,
    requests: &mpsc::Sender<Sample>,
    parent: &str,
    key: &str,
    answer: &Value,
) -> Result<Value> {
    let review = |reason| json!({"status":"review_required","reason":reason});
    if answer["status"] != "answered" || !answer["generation"].is_i64() {
        return Ok(review("task_has_unverified_claims"));
    }
    let mut origins = BTreeMap::new();
    let mut files = BTreeSet::new();
    let mut distinct_sources = BTreeSet::new();
    for proof in answer["claims"]
        .as_array()
        .into_iter()
        .flatten()
        .flat_map(|claim| claim["evidence"].as_array().into_iter().flatten())
    {
        if let Some((id, version)) = proof["object_id"]
            .as_str()
            .zip(proof["file_version"].as_i64())
            && !id.contains(':')
            && proof["generation"] == answer["generation"]
        {
            origins.insert(id, json!({"object_id":id,"file_version":version}));
            if let Some(file) = proof["file_name"].as_str() {
                files.insert(file);
                distinct_sources.insert(proof["file_id"].as_str().unwrap_or(file));
            }
        }
    }
    if distinct_sources.len() < 2 || origins.len() > 8 {
        return Ok(review("insufficient_independent_originals"));
    }
    let automatic = key.is_empty();
    // A verified method used for another instance should not create another
    // copy or spend two model calls re-drafting the same routine.
    if automatic
        && let Some(existing) = answer["procedures_consulted"]
            .as_array()
            .into_iter()
            .flatten()
            .find(|method| {
                method["procedure"]["verified_generation"] == answer["generation"]
                    && applicable(
                        args["question"].as_str().unwrap_or_default(),
                        &method["procedure"],
                    )
            })
    {
        return Ok(
            json!({"status":"current","revision":existing["file_version"],"object_id":existing["object_id"]}),
        );
    }
    let inferred;
    let key = if key.is_empty() {
        inferred = auto_key(args["question"].as_str().unwrap_or_default());
        &inferred
    } else {
        key
    };
    let record_id = format!("learned-{key}");
    let previous = match invoke(
        endpoint,
        args,
        "memory_history",
        json!({"record_id":record_id}),
    )
    .await
    {
        Ok(history) => history["revisions"][0].clone(),
        Err(error)
            if error
                .downcast_ref::<Fault>()
                .is_some_and(|err| err.0 == "evidence_unavailable") =>
        {
            Value::Null
        }
        Err(error) => return Err(error),
    };
    if !previous.is_null() && previous["state"] != "active" {
        return Ok(json!({"status":"stopped","reason":"previous_procedure_withdrawn_or_replaced"}));
    }
    let revision = previous["revision"].as_i64().unwrap_or(0);
    if revision > 0 {
        match invoke(
            endpoint,
            args,
            "get_evidence",
            json!({
                "object_id":format!("memory:{record_id}"),"file_version":revision,
            }),
        )
        .await
        {
            Ok(_) => {
                return Ok(
                    json!({"status":"current","revision":revision,"object_id":format!("memory:{record_id}")}),
                );
            }
            Err(error)
                if error.downcast_ref::<Fault>().is_some_and(|err| {
                    matches!(err.0, "stale_evidence" | "evidence_unavailable")
                }) => {}
            Err(error) => return Err(error),
        }
    }
    let context = json!({"question":args["question"],"verified_claims":answer["claims"],
        "retrieval_history":answer["retrieval_diagnostics"]});
    let output = model_sample(requests,parent,json!({
        "task":"draft_procedure","validated_task":context,
        "instruction":"Return JSON {title,procedure:{trigger,steps,verify,cues:[string],evidence_roles:[string]}}. For cues, copy 2-6 distinct independent recurring task nouns verbatim from the question. Never include proper names, IDs, values, generic verbs, or whole questions. Each cue must be useful for a different instance. Infer 2-5 short evidence roles from actual sources, such as constraint or receipt. Use only letters, spaces or hyphens in labels. Include how to group and compare those roles and what invalidates a conclusion. Extract the repeated read-only method actually demonstrated by the successful task. Use two to six short steps. Keep decision values, dates, literal evidence, secrets, commands and writes out of the steps. The check must require current originals."
    })).await?;
    let evidence: Vec<_> = origins.into_values().collect();
    let Ok(mut proposal) = memory::procedure_proposal(&output, &json!(evidence)) else {
        return Ok(review("invalid_proposal"));
    };
    // Only reuse a fallback that actually yielded a cited original. A failed
    // attempt or a recommendation in the model output is not a learned route.
    let procedure = proposal["procedure"]
        .as_object_mut()
        .expect("normalized procedure");
    procedure.remove("recovery_mode");
    procedure.remove("verified_generation");
    procedure.remove("lookup_files");
    let question = args["question"].as_str().unwrap_or_default();
    if let Some(cues) = procedure.get_mut("cues").and_then(Value::as_array_mut) {
        let lower = question.to_lowercase();
        cues.retain(|cue| {
            cue.as_str()
                .is_some_and(|term| lower.contains(&term.to_lowercase()))
        });
    }
    if let Some(roles) = procedure
        .get_mut("evidence_roles")
        .and_then(Value::as_array_mut)
    {
        let mut seen = BTreeSet::new();
        roles.retain(|role| {
            role.as_str()
                .is_some_and(|term| seen.insert(term.trim().to_lowercase()))
        });
    }
    if let Some(direction) = answer["retrieval_diagnostics"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|row| row["outcome"] == "recovered")
        .flat_map(|row| row["attempts"].as_array().into_iter().flatten())
        .find(|attempt| attempt["contributed"] == true && attempt["direction"] != "linked")
        .and_then(|attempt| attempt.get("direction"))
    {
        procedure.insert("recovery_mode".into(), direction.clone());
    }
    if automatic
        && (!applicable(question, &proposal["procedure"])
            || proposal["procedure"]["evidence_roles"]
                .as_array()
                .is_none_or(|roles| roles.len() < 2))
    {
        return Ok(review("no_reusable_pattern"));
    }
    let output = model_sample(requests,parent,json!({
        "task":"assess_procedure","validated_task":context,"proposal":proposal["procedure"],
        "instruction":"Return JSON {reusable:true,observed:true,read_only:true,confidence:0.95}. Approve only when the routine can be safely reused, its steps are supported by the proven execution, and it requires verifying current original evidence. Flag any unrelated cues, unsupported evidence roles, unsupported workflow, fixed factual value, invasive operation, personal data or secret. Use false for any failed check."
    })).await?;
    let assessment: Value = serde_json::from_str(&output).unwrap_or_default();
    if !["reusable", "observed", "read_only"]
        .iter()
        .all(|key| assessment[*key] == true)
        || !assessment["confidence"]
            .as_f64()
            .is_some_and(|score| (0.90..=1.0).contains(&score))
    {
        return Ok(
            json!({"status":"review_required","reason":"low_procedure_confidence","proposal":proposal}),
        );
    }
    proposal["procedure"]["verified_generation"] = answer["generation"].clone();
    proposal["procedure"]["lookup_files"] = json!(
        files
            .into_iter()
            .filter(|name| name.len() <= 120)
            .take(3)
            .collect::<Vec<_>>()
    );
    let mut receipt = invoke(endpoint,args,"apply_knowledge_change",json!({
        "kind":"memory.put","memory_kind":"procedure","visibility":"private",
        "record_id":record_id,"expected_revision":revision,"idempotency_key":uuid::Uuid::new_v4().to_string(),
        "title":proposal["title"],"procedure":proposal["procedure"],"evidence":evidence
    })).await?;
    receipt["status"] = json!(if revision == 0 { "learned" } else { "updated" });
    Ok(receipt)
}
