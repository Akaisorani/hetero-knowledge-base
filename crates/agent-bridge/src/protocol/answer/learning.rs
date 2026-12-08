use std::collections::{BTreeMap, BTreeSet};

use anyhow::Result;
use serde_json::{Value, json};
use tokio::sync::mpsc;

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
            }
        }
    }
    if files.len() < 2 || origins.len() > 8 {
        return Ok(review("insufficient_independent_originals"));
    }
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
    let context = json!({"question":args["question"],"verified_claims":answer["claims"]});
    let output = model_sample(requests,parent,json!({
        "task":"draft_procedure","validated_task":context,
        "instruction":"Return JSON {title,procedure:{trigger,steps,verify}}. Extract the repeated read-only method actually demonstrated by the successful task. Use two to six short steps. Keep decision values, dates, literal evidence, secrets, commands and writes out of the steps. The check must require current originals."
    })).await?;
    let evidence: Vec<_> = origins.into_values().collect();
    let Ok(mut proposal) = memory::procedure_proposal(&output, &json!(evidence)) else {
        return Ok(review("invalid_proposal"));
    };
    let output = model_sample(requests,parent,json!({
        "task":"assess_procedure","validated_task":context,"proposal":proposal["procedure"],
        "instruction":"Return JSON {reusable:true,observed:true,read_only:true,confidence:0.95}. Approve only when the routine can be safely reused, its steps are supported by the proven execution, and it requires verifying current original evidence. Flag any unsupported workflow, fixed factual value, invasive operation, personal data or secret. Use false for any failed check."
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
