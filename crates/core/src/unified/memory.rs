use anyhow::Result;
use arrow_array::{ArrayRef, Int64Array, RecordBatch, StringArray};
use arrow_schema::{DataType, Field, Schema};
use datafusion::{common::TableReference, datasource::MemTable, prelude::SessionContext};
use serde_json::Value;
use std::sync::Arc;

pub(super) fn is_table(name: &TableReference) -> bool {
    matches!(
        (name.schema(), name.table()),
        (
            Some("knowledge"),
            "memories" | "memory_evidence" | "memory_support"
        )
    )
}

fn table(
    ctx: &SessionContext,
    name: &str,
    fields: &[(&str, DataType)],
    arrays: Vec<ArrayRef>,
) -> Result<()> {
    let schema = Arc::new(Schema::new(
        fields
            .iter()
            .map(|(name, ty)| Field::new(*name, ty.clone(), true))
            .collect::<Vec<_>>(),
    ));
    let batch = RecordBatch::try_new(schema.clone(), arrays)?;
    ctx.register_table(
        TableReference::partial("knowledge", name),
        Arc::new(MemTable::try_new(schema, vec![vec![batch]])?),
    )?;
    Ok(())
}

pub(super) fn register(ctx: &SessionContext, rows: &[Value]) -> Result<()> {
    let strings = |key: &str| -> ArrayRef {
        Arc::new(StringArray::from_iter(
            rows.iter().map(|row| row[key].as_str()),
        ))
    };
    let numbers = |key: &str| -> ArrayRef {
        Arc::new(Int64Array::from_iter(
            rows.iter().map(|row| row[key].as_i64()),
        ))
    };
    use DataType::{Int64, Utf8};
    table(
        ctx,
        "memories",
        &[
            ("object_id", Utf8),
            ("file_version", Int64),
            ("title", Utf8),
            ("excerpt", Utf8),
            ("project_id", Utf8),
            ("memory_kind", Utf8),
            ("visibility", Utf8),
            ("expires_at", Int64),
            ("supersedes", Utf8),
        ],
        vec![
            strings("object_id"),
            numbers("file_version"),
            strings("title"),
            strings("text"),
            strings("project_id"),
            strings("memory_kind"),
            strings("visibility"),
            numbers("expires_at"),
            strings("supersedes"),
        ],
    )?;
    let counts = support(rows);
    table(
        ctx,
        "memory_support",
        &[
            ("memory_id", Utf8),
            ("memory_version", Int64),
            ("distinct_citations", Int64),
            ("reused_citations", Int64),
        ],
        vec![
            strings("object_id"),
            numbers("file_version"),
            Arc::new(Int64Array::from_iter_values(counts.iter().map(|x| x.0))),
            Arc::new(Int64Array::from_iter_values(counts.iter().map(|x| x.1))),
        ],
    )?;
    let edges = rows
        .iter()
        .flat_map(|row| {
            row["evidence"]
                .as_array()
                .into_iter()
                .flatten()
                .map(move |edge| (row, edge))
        })
        .collect::<Vec<_>>();
    table(
        ctx,
        "memory_evidence",
        &[
            ("memory_id", Utf8),
            ("memory_version", Int64),
            ("object_id", Utf8),
            ("file_version", Int64),
        ],
        vec![
            Arc::new(StringArray::from_iter(
                edges.iter().map(|(row, _)| row["object_id"].as_str()),
            )),
            Arc::new(Int64Array::from_iter(
                edges.iter().map(|(row, _)| row["file_version"].as_i64()),
            )),
            Arc::new(StringArray::from_iter(
                edges.iter().map(|(_, edge)| edge["object_id"].as_str()),
            )),
            Arc::new(Int64Array::from_iter(
                edges.iter().map(|(_, edge)| edge["file_version"].as_i64()),
            )),
        ],
    )
}

// Counts are scoped to the already authorized input. Reuse is not independent confirmation.
fn support(rows: &[Value]) -> Vec<(i64, i64)> {
    use std::collections::{HashMap, HashSet};
    let citations: Vec<_> = rows
        .iter()
        .map(|row| {
            row["evidence"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|e| Some((e["object_id"].as_str()?, e["file_version"].as_i64()?)))
                .collect::<HashSet<_>>()
        })
        .collect();
    let mut uses = HashMap::new();
    for key in citations.iter().flatten() {
        *uses.entry(*key).or_insert(0usize) += 1
    }
    citations
        .iter()
        .map(|refs| {
            (
                refs.len() as i64,
                refs.iter().filter(|key| uses[*key] > 1).count() as i64,
            )
        })
        .collect()
}

#[test]
fn support_is_versioned_and_scoped() {
    use serde_json::json;
    let proof = json!({"object_id":"doc","file_version":1});
    let revised = json!({"object_id":"doc","file_version":2});
    let rows = [
        json!({"evidence":[proof,proof,revised]}),
        json!({"evidence":[proof]}),
        json!({}),
    ];
    assert_eq!(support(&rows), vec![(2, 1), (1, 1), (0, 0)]);
    assert_eq!(support(&rows[..1]), vec![(2, 0)]);
}

/// Build the graph only from the authorized and evidence-checked query input.
pub(super) fn graph(rows: &[Value]) -> Result<tempfile::TempDir> {
    use crate::model::Edge;
    use std::collections::{BTreeMap, BTreeSet};
    let mut nodes: BTreeMap<&str, &str> = rows
        .iter()
        .filter_map(|row| row["object_id"].as_str().map(|id| (id, "memory")))
        .collect();
    let mut edges = Vec::new();
    let mut by_proof = BTreeMap::<(&str, i64), BTreeSet<&str>>::new();
    for row in rows {
        let Some(id) = row["object_id"].as_str() else {
            continue;
        };
        for proof in row["evidence"].as_array().into_iter().flatten() {
            let Some(target) = proof["object_id"].as_str() else {
                continue;
            };
            if let Some(version) = proof["file_version"].as_i64() {
                by_proof.entry((target, version)).or_default().insert(id);
            }
            nodes.entry(target).or_insert("evidence");
            edges.push(Edge {
                from: id.into(),
                to: target.into(),
                relation: "CITES".into(),
                evidence: target.into(),
                method: "authorized_memory_reference".into(),
                confidence: 1.0,
            });
        }
    }
    let mut pairs = BTreeMap::<&str, BTreeMap<&str, (f64, &str)>>::new();
    for ((proof, _), memories) in by_proof {
        if !(2..=8).contains(&memories.len()) {
            continue;
        }
        let weight = 0.35 / (memories.len() - 1) as f64;
        for &a in &memories {
            for &b in memories.iter().filter(|&&b| a != b) {
                let (total, _) = pairs.entry(a).or_default().entry(b).or_insert((0.0, proof));
                *total += weight;
            }
        }
    }
    for (from, neighbors) in pairs {
        let mut neighbors: Vec<_> = neighbors.into_iter().collect();
        neighbors.sort_by(|a, b| (b.1).0.total_cmp(&(a.1).0).then_with(|| a.0.cmp(b.0)));
        for (to, (weight, proof)) in neighbors.into_iter().take(3) {
            edges.push(Edge {
                from: from.into(),
                to: to.into(),
                relation: "SHARES_EVIDENCE".into(),
                evidence: proof.into(),
                method: "authorized_shared_evidence_v1".into(),
                confidence: weight.min(0.65),
            });
        }
    }
    let mut builder = tempfile::Builder::new();
    builder.prefix("heterokb-memory-graph-");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        builder.permissions(std::fs::Permissions::from_mode(0o700));
    }
    let dir = builder.tempdir()?;
    crate::engines::write_graph_rows(
        &dir.path().join("memory.lbdb"),
        &nodes.into_iter().map(|(id,kind)| (id,kind,String::new())).collect::<Vec<_>>(),
        &edges,
    )?;
    Ok(dir)
}
