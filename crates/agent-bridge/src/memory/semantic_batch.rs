//! Shortlist older companions for the editor. Embeddings are local and
//! version-bound. Similarity grants neither publication nor read permission.
use super::*;
use anyhow::ensure;
use std::collections::{BTreeMap, BTreeSet};

const ANCHORS: usize = 12;
const BACKFILL: usize = 64;
const NEIGHBORS: usize = 8;

pub(super) fn shortlist(
    p: &Profile,
    pending: &[(Memory, bool)],
    model: &str,
    dims: usize,
    encode: impl FnOnce(&[&str]) -> Result<Vec<Vec<f32>>>,
) -> Result<(Vec<(Memory, bool)>, usize)> {
    let Some(db) = reader(p)? else {
        return Ok((vec![], 0));
    };
    let scope = crate::feedback::scope(p);
    let anchors = pending
        .iter()
        .take_while(|(_, seen)| !*seen)
        .take(ANCHORS)
        .map(|(m, _)| m)
        .collect::<Vec<_>>();
    if anchors.is_empty() {
        return Ok((vec![], 0));
    }
    let ids = anchors
        .iter()
        .map(|m| m.id.clone())
        .collect::<BTreeSet<_>>();
    let mut missing = BTreeMap::new();
    // Backfill the oldest unencoded heads as well as this batch's fresh anchors.
    let exclude = if db.table_exists(None, "memory_vectors")? {
        "AND NOT EXISTS (SELECT 1 FROM memory_vectors v WHERE v.workspace=m.workspace
         AND v.project=m.project AND v.id=m.id AND v.revision=m.revision AND v.model=?4)"
    } else {
        "AND ?4 IS NOT NULL"
    };
    let sql = format!(
        "SELECT {FIELDS} {CURRENT} AND m.author=?3 AND m.kind!='procedure'
        {exclude} ORDER BY m.rowid LIMIT {BACKFILL}"
    );
    for m in db.prepare(&sql)?.query_map(
        params![p.workspace_id, p.scope_id, p.principal_id, model],
        Memory::from_row,
    )? {
        let m = m?;
        missing.insert((m.id, m.revision), format!("{}\n{}", m.title, m.body));
    }
    let keys = anchors
        .iter()
        .map(|m| (m.id.as_str(), m.revision))
        .collect::<Vec<_>>();
    for (m, cache) in anchors.iter().zip(vectors(p, &keys)?) {
        if cache["model"] != model || cache["values"].as_array().map(Vec::len) != Some(dims) {
            missing.insert(
                (m.id.clone(), m.revision),
                format!("{}\n{}", m.title, m.body),
            );
        }
    }
    drop(db);
    if !missing.is_empty() {
        let input = missing.values().map(String::as_str).collect::<Vec<_>>();
        let keys = missing
            .keys()
            .map(|(id, r)| (id.as_str(), *r))
            .collect::<Vec<_>>();
        let encoded = encode(&input)?;
        ensure!(
            encoded.len() == keys.len() && encoded.iter().all(|v| v.len() == dims),
            "invalid memory vectors"
        );
        let rows = encoded
            .into_iter()
            .map(|v| json!({"model":model,"values":v}))
            .collect::<Vec<_>>();
        cache_vectors(p, &keys, &rows)?;
    }
    let queries = vectors(p, &keys)?
        .into_iter()
        .filter(|v| v["model"] == model)
        .filter_map(|v| serde_json::from_value::<Vec<f32>>(v["values"].clone()).ok())
        .filter(|v| v.len() == dims)
        .collect::<Vec<_>>();
    if queries.is_empty() {
        return Ok((vec![], missing.len()));
    }
    let db = reader(p)?.ok_or(Fault("scope_changed"))?;
    let seen = if db.table_exists(None, "reading_seen")? {
        "coalesce((SELECT stamp FROM reading_seen WHERE scope=?5 AND id=m.id AND rev=m.revision),0)"
    } else {
        "0*length(?5)"
    };
    // Stream blobs without materializing a project-wide vector matrix or fetching note bodies.
    let mut stmt=db.prepare(&format!("SELECT m.id,m.revision,v.vector,{seen} AS last_seen
        FROM memory_vectors v JOIN memory_heads h USING(workspace,project,id,revision)
        JOIN memory_revisions m USING(workspace,project,id,revision)
        WHERE m.workspace=?1 AND m.project=?2 AND m.author=?3 AND v.model=?4
        AND m.state='active' AND m.kind!='procedure' AND (m.expires IS NULL OR m.expires>unixepoch())
        AND (last_seen>=0 OR -last_seen<=unixepoch()-86400) ORDER BY m.id"))?;
    let mut rows = stmt.query(params![
        p.workspace_id,
        p.scope_id,
        p.principal_id,
        model,
        scope
    ])?;
    let mut best = vec![Vec::new(); queries.len()];
    let mut values = vec![0f32; dims];
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        if ids.contains(&id) {
            continue;
        }
        let bytes = row.get_ref(2)?.as_blob()?;
        if bytes.len() != 4 * dims {
            continue;
        }
        for (slot, chunk) in values.iter_mut().zip(bytes.chunks_exact(4)) {
            *slot = f32::from_le_bytes(chunk.try_into().unwrap());
        }
        for (q, top) in queries.iter().zip(&mut best) {
            let score = q.iter().zip(&values).map(|(a, b)| a * b).sum::<f32>();
            if !score.is_finite() || score < 0.70 {
                continue;
            }
            let pos = top.partition_point(|e: &(f32, String, i64, bool)| e.0 >= score);
            if pos < NEIGHBORS {
                top.insert(
                    pos,
                    (score, id.clone(), row.get(1)?, row.get::<_, i64>(3)? > 0),
                );
                top.truncate(NEIGHBORS);
            }
        }
    }
    let mut chosen = BTreeSet::new();
    let mut out = Vec::new();
    for rank in 0..NEIGHBORS {
        for top in &best {
            if let Some((_, id, rev, seen)) = top.get(rank)
                && chosen.insert(id)
                && let Ok(m) = current(p, id)
                && m.revision == *rev
            {
                out.push((m, *seen));
                if out.len() >= NEIGHBORS {
                    return Ok((out, missing.len()));
                }
            }
        }
    }
    Ok((out, missing.len()))
}
