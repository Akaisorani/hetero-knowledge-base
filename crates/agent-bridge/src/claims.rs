//! Source integrity checks and bounded retrieval for unresolved claims.
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::{Fault, Profile, backend, is_id, view::ReadView};

pub(super) const MAX_CLAIMS: usize = 8;
const MAX_FOLLOW_UPS: usize = 3;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Claim {
    id: String,
    statement: String,
    #[serde(default)]
    evidence: Vec<Proof>,
    gap_query: Option<String>,
    gap_direction: Option<Direction>,
    gap_focus: Option<String>,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub(super) enum Direction {
    #[default]
    Prepared,
    Lexical,
    Contextual,
    Hybrid,
    Linked,
}

impl Direction {
    fn mode(self) -> &'static str {
        match self {
            Self::Prepared | Self::Linked => "prepared",
            Self::Lexical => "lexical",
            Self::Contextual => "contextual",
            Self::Hybrid => "hybrid",
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    object_id: String,
    file_version: i64,
    quote: String,
}

fn original_span(text: &str, selection: &str) -> Option<(usize, usize)> {
    let (start, mut end) = if let Some(start) = text.find(selection) {
        (start, start + selection.len())
    } else {
        // Join line wrapping only. Require the same non-whitespace tokens
        // in exactly one contiguous region of the original.
        let wanted: Vec<_> = selection.split_whitespace().collect();
        if wanted.is_empty() {
            return None;
        }
        let mut offset = 0;
        let words: Vec<_> = text
            .split_whitespace()
            .map(|word| {
                let start = offset + text[offset..].find(word).unwrap();
                offset = start + word.len();
                (start, offset, word)
            })
            .collect();
        let mut spans = words
            .windows(wanted.len())
            .filter(|window| window.iter().map(|word| word.2).eq(wanted.iter().copied()));
        let selected = spans.next()?;
        if spans.next().is_some() {
            return None;
        }
        (selected[0].0, selected.last()?.1)
    };
    // An excerpt may end in the middle of a word. Read that word in full.
    if text[start..end].ends_with(|ch: char| ch.is_ascii_alphanumeric()) {
        for ch in text[end..].chars().take(48) {
            if !ch.is_ascii_alphanumeric() && ch != '_' {
                break;
            }
            end += ch.len_utf8();
        }
    }
    (end - start <= 1200).then_some((start, end))
}

pub(super) async fn check(
    p: &Profile,
    kb: Option<&Path>,
    view: &ReadView,
    args: &Value,
) -> Result<Value> {
    let claims: Vec<Claim> =
        serde_json::from_value(args["claims"].clone()).map_err(|_| Fault("invalid_arguments"))?;
    let mut ids = BTreeSet::new();
    ensure!(
        !claims.is_empty() && claims.len() <= MAX_CLAIMS,
        Fault("invalid_arguments")
    );
    ensure!(
        claims.iter().all(|c| is_id(&c.id)
            && ids.insert(&c.id)
            && !c.statement.trim().is_empty()
            && c.statement.len() <= 640
            && c.gap_query
                .as_ref()
                .is_none_or(|q| !q.trim().is_empty() && q.len() <= 480)
            && (c.gap_direction == Some(Direction::Linked)) == c.gap_focus.is_some()
            && c.gap_focus
                .as_ref()
                .is_none_or(|id| is_id(id) && id.len() <= 160)
            && c.evidence.len() <= 3
            && c.evidence.iter().all(|proof| proof.file_version > 0
                && proof.object_id.len() <= 160
                && !proof.quote.trim().is_empty()
                && proof.quote.len() <= 1200)),
        Fault("invalid_arguments")
    );
    let mut generation = args["generation"].as_i64().or(view.generation);
    ensure!(
        view.generation.is_none() || generation == view.generation,
        Fault("scope_changed")
    );
    let mut sources = BTreeMap::<(&str, i64), Option<Value>>::new();
    let mut searched = BTreeMap::new();
    let mut checked = Vec::new();
    for claim in &claims {
        let mut accepted = Vec::new();
        let mut rejected = 0;
        for proof in &claim.evidence {
            if proof.object_id.starts_with("memory:") || proof.object_id.starts_with("record:") {
                rejected += 1;
                continue;
            }
            let key = (proof.object_id.as_str(), proof.file_version);
            if let std::collections::btree_map::Entry::Vacant(entry) = sources.entry(key) {
                let value = match backend::source_evidence(p, kb, view, key.0, key.1, true).await {
                    Ok(row) => Some(row),
                    Err(error)
                        if error.downcast_ref::<Fault>().is_some_and(|f| {
                            matches!(
                                f.0,
                                "evidence_unavailable" | "stale_evidence" | "invalid_arguments"
                            )
                        }) =>
                    {
                        None
                    }
                    Err(error) => return Err(error),
                };
                entry.insert(value);
            }
            let Some(original) = sources[&key].as_ref() else {
                rejected += 1;
                continue;
            };
            if let Some(current) = original["generation"].as_i64() {
                ensure!(
                    generation.is_none_or(|old| old == current),
                    Fault("scope_changed")
                );
                generation = Some(current);
            }
            let Some(text) = original["text"]
                .as_str()
                .or_else(|| original["excerpt"].as_str())
            else {
                rejected += 1;
                continue;
            };
            let Some((start, end)) = original_span(text, &proof.quote) else {
                rejected += 1;
                continue;
            };
            let quote = &text[start..end];
            if accepted.iter().any(|item: &Value| {
                item["object_id"] == proof.object_id
                    && item["start_byte"] == start
                    && item["quote"] == quote
            }) {
                continue;
            }
            let mut citation = original.clone();
            let fields = citation.as_object_mut().unwrap();
            fields.remove("excerpt");
            fields.remove("text");
            citation["quote"] = json!(quote);
            citation["start_byte"] = json!(start);
            citation["end_byte"] = json!(end);
            if citation["page"].is_null()
                && citation["message_id"].is_null()
                && let Some(line) = original["start_line"].as_u64()
            {
                let first = line as usize + text[..start].bytes().filter(|&b| b == b'\n').count();
                citation["start_line"] = json!(first);
                citation["end_line"] =
                    json!(first + quote.trim_end().bytes().filter(|&b| b == b'\n').count());
            }
            accepted.push(citation);
        }
        let unresolved = accepted.is_empty() || rejected > 0 || claim.gap_query.is_some();
        let mut row = json!({"id":claim.id,"status":if unresolved {"needs_evidence"} else {"quotes_verified"},
                            "evidence":accepted,"rejected":rejected});
        if unresolved && args["follow_up"] == true {
            let query = claim.gap_query.as_deref().unwrap_or(&claim.statement);
            let mode = claim.gap_direction.unwrap_or_default();
            let key = (mode, claim.gap_focus.as_deref(), query);
            if !searched.contains_key(&key) && searched.len() < MAX_FOLLOW_UPS {
                let mut next = json!({"query":query,"limit":if claim.gap_direction.is_some() {5} else {3},
                    "retrieval_mode":mode.mode(),"graph":mode == Direction::Linked,"compile_context":true});
                if let Some(focus) = &claim.gap_focus {
                    next["focus_object"] = json!(focus);
                }
                let result =
                    match Box::pin(backend::dispatch(p, kb, "search_knowledge", &next)).await {
                        Ok(result) => result,
                        Err(error)
                            if mode == Direction::Linked
                                && error
                                    .downcast_ref::<Fault>()
                                    .is_some_and(|fault| fault.0 == "query_failed") =>
                        {
                            Value::Null
                        }
                        Err(error) => return Err(error),
                    };
                if let Some(current) = result["generation"].as_i64() {
                    ensure!(
                        generation.is_none_or(|old| old == current),
                        Fault("scope_changed")
                    );
                    generation = Some(current);
                }
                searched.insert(key, result);
            }
            if let Some(result) = searched.get(&key) {
                let limit = if claim.gap_direction.is_some() { 5 } else { 3 };
                row["follow_up"] = json!({"direction":mode,"query":query,"focus":claim.gap_focus});
                row["candidates"] =
                    if let Some(citations) = result["context"]["citations"].as_array() {
                        let mut ranked: Vec<_> = citations.iter().collect();
                        ranked.sort_by_key(|quote| {
                            !quote["decision"].is_object() && quote["artifact"] != true
                        });
                        json!(ranked.into_iter().take(limit).collect::<Vec<_>>())
                    } else {
                        json!(
                            result["citations"]
                                .as_array()
                                .into_iter()
                                .flatten()
                                .filter(|row| row["kind"] != "memory")
                                .take(limit)
                                .collect::<Vec<_>>()
                        )
                    };
            }
        }
        checked.push(row);
    }
    Ok(json!({"claims":checked,"follow_up_searches":searched.len(),"generation":generation}))
}

#[cfg(test)]
mod tests {
    use super::original_span;

    #[test]
    fn maps_wrapped_excerpt_to_exact_original_and_rejects_modified_words() {
        let original = "权限：\nTarget update\n  and insert.\nThe source is unchanged.";
        let (start, end) = original_span(original, "Target update and insert.").unwrap();
        assert_eq!(&original[start..end], "Target update\n  and insert.");
        assert!(original_span(original, "Target delete and insert.").is_none());
        let (start, end) = original_span(original, "The source is uncha").unwrap();
        assert_eq!(&original[start..end], "The source is unchanged");
        assert!(original_span("a\nb, a\t b", "a b a").is_none());
    }
}
