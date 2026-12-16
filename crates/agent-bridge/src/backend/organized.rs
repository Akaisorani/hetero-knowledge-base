//! Verify before expansion. Never use the text of a withdrawn or stale seed.
use super::{recall, verify_memory};
use crate::{Fault, Profile, memory};
use anyhow::Result;
use serde_json::{Value, json};
use std::path::Path;

pub(super) async fn organized(
    p: &Profile,
    kb: Option<&Path>,
    view: &crate::view::ReadView,
    query: &str,
    limit: usize,
    kind: Option<&str>,
) -> Result<(Vec<Value>, bool)> {
    if !p.allow_excerpts {
        return recall(p, kb, view, query, limit, false, kind).await;
    }
    let Ok(mut pool) = memory::topics::direct(p, query, kind) else {
        return recall(p, kb, view, query, limit, false, kind).await;
    };
    let mut seen = std::collections::BTreeSet::new();
    let mut kinds = std::collections::BTreeSet::new();
    let mut selected = Vec::new();
    let mut checked = 0;
    let mut truncated = pool.len() > limit;
    let votes = if query.is_empty() {
        Vec::new()
    } else {
        crate::feedback::votes(&p.data_dir, &crate::feedback::scope(p), query).unwrap_or_default()
    };
    let signal = |c: &memory::topics::Candidate| {
        votes
            .iter()
            .find(|v| {
                v.id.strip_prefix("memory:") == Some(&c.item.id) && v.version == c.item.revision
            })
            .map_or(0, |v| v.score.signum())
    };
    let mut direct = 0;
    for phase in 0..2 {
        if phase == 1 {
            direct = selected.len();
            if query.is_empty() || direct == 0 || direct == limit {
                break;
            }
            pool = memory::topics::expand(p, &selected, kind).unwrap_or_default();
            pool.retain(|c| signal(c) >= 0);
            truncated |= pool.len() + direct > limit;
        }
        while !pool.is_empty() && selected.len() < limit && checked < (limit * 3 + 3).min(48) {
            let index = pool
                .iter()
                .enumerate()
                .max_by_key(|(i, c)| {
                    (
                        c.exact,
                        signal(c),
                        c.score + if kinds.contains(c.kind()) { 0 } else { 7 },
                        std::cmp::Reverse(*i),
                    )
                })
                .unwrap()
                .0;
            let c = pool.remove(index);
            let key = c.duplicate_key();
            if seen.contains(&key) {
                continue;
            }
            checked += 1;
            if let Err(err) = verify_memory(p, kb, view, &c.item).await {
                if err
                    .downcast_ref::<Fault>()
                    .is_some_and(|e| matches!(e.0, "stale_evidence" | "evidence_unavailable"))
                {
                    continue;
                }
                return Err(err);
            }
            seen.insert(key);
            kinds.insert(c.kind().to_owned());
            selected.push(c);
        }
    }
    let mut rows = Vec::new();
    for (i, c) in selected.iter().enumerate() {
        if memory::current(p, &c.item.id)?.revision != c.item.revision {
            return Err(Fault("scope_changed").into());
        }
        let mut row = c.item.render(p, false);
        row["match_basis"] = json!(if c.exact {
            "direct"
        } else if i < direct {
            "terms"
        } else {
            "related"
        });
        rows.push(row);
    }
    let _ = memory::curation::decorate(p, &selected, &mut rows);
    Ok((rows, truncated))
}
