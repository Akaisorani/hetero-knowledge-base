use anyhow::Result;
use arrow_array::{ArrayRef, Int64Array, RecordBatch, StringArray};
use arrow_schema::{DataType, Field, Schema};
use datafusion::{common::TableReference, datasource::MemTable, prelude::SessionContext};
use serde_json::Value;
use std::sync::Arc;

pub(super) fn is_table(name: &TableReference) -> bool {
    matches!(
        (name.schema(), name.table()),
        (Some("knowledge"), "memories" | "memory_evidence")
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
        &nodes.into_iter().collect::<Vec<_>>(),
        &edges,
    )?;
    Ok(dir)
}
