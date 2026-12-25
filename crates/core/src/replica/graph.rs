//! Only fixed tables and bound values cross the Ladybug boundary. The
//! private derived cache is rebuilt from a consistent published snapshot.
use super::{Context, Path, Result, ensure, json, read};
use lbug::{Connection, Database, LogicalType as T, Value as V};

pub(super) fn build(path: &Path) -> Result<()> {
    ensure!(path.is_absolute() && !path.exists(), "invalid graph cache");
    let db = crate::engines::graph(path, false)?;
    let c = Connection::new(&db)?;
    for query in [
        "CREATE NODE TABLE Item(oid STRING,PRIMARY KEY(oid))",
        "CREATE REL TABLE Link(FROM Item TO Item,rel STRING)",
        "CREATE NODE TABLE Anchor(code STRING,PRIMARY KEY(code))",
        "CREATE REL TABLE Mention(FROM Item TO Anchor)",
    ] {
        c.query(query)?;
    }
    for (table, columns) in [
        ("Item", &["oid"][..]),
        ("Anchor", &["code"][..]),
        ("Mention", &["src", "dst"][..]),
        ("Link", &["src", "dst", "rel"][..]),
    ] {
        let fields = columns.iter().map(|s| (s.to_string(), T::String)).collect();
        let ty = T::Struct { fields };
        let projection = columns
            .iter()
            .map(|s| format!("entry.{s}"))
            .collect::<Vec<_>>()
            .join(",");
        let mut stmt = c.prepare(&format!(
            "COPY {table} FROM (UNWIND $rows AS entry RETURN {projection})"
        ))?;
        while let Some(rows) = read::<Option<Vec<Vec<String>>>>()?.context("graph input closed")? {
            ensure!((1..=4096).contains(&rows.len()), "invalid graph batch");
            let mut batch = Vec::with_capacity(rows.len());
            for row in rows {
                ensure!(row.len() == columns.len(), "invalid graph row");
                batch.push(V::Struct(
                    columns
                        .iter()
                        .zip(row)
                        .map(|(k, v)| (k.to_string(), V::String(v)))
                        .collect(),
                ));
            }
            c.execute(&mut stmt, vec![("rows", V::List(ty.clone(), batch))])?;
        }
    }
    Ok(())
}

fn strings(graph: &Database, query: &str, key: &str, arg: V) -> Result<Vec<Vec<String>>> {
    let conn = Connection::new(graph)?;
    let mut stmt = conn.prepare(query)?;
    let mut rows = Vec::new();
    for row in conn.execute(&mut stmt, vec![(key, arg)])? {
        let mut cells = Vec::new();
        for v in row {
            let V::String(text) = v else {
                anyhow::bail!("invalid graph column")
            };
            cells.push(text);
        }
        rows.push(cells);
    }
    Ok(rows)
}
pub(super) fn adjacent(graphs: &[Database], source: usize, oid: &str) -> Result<serde_json::Value> {
    let graph = graphs.get(source).context("unknown graph")?;
    let codes = strings(
        graph,
        "MATCH (a:Item)-[:Mention]->(b:Anchor) WHERE a.oid=$oid RETURN b.code LIMIT 16",
        "oid",
        V::String(oid.into()),
    )?;
    let mut result = Vec::new();
    if !codes.is_empty() {
        for (i, other) in graphs.iter().enumerate() {
            if i == source {
                continue;
            }
            let list = V::List(
                T::String,
                codes.iter().map(|row| V::String(row[0].clone())).collect(),
            );
            for row in strings(
                other,
                "MATCH (a:Item)-[:Mention]->(b:Anchor) WHERE b.code IN $codes RETURN a.oid,b.code LIMIT 8",
                "codes",
                list,
            )? {
                result.push(json!([i, row[0], "SHARED_IDENTIFIER", row[0], row[1], 0.5]));
            }
        }
    }
    for row in strings(
        graph,
        "MATCH (a:Item)-[r:Link]-(b:Item) WHERE a.oid=$oid RETURN b.oid,r.rel LIMIT 16",
        "oid",
        V::String(oid.into()),
    )? {
        let (rel, evidence, method, confidence): (String, String, String, f64) =
            serde_json::from_str(&row[1])?;
        result.push(json!([source, row[0], rel, evidence, method, confidence]));
    }
    Ok(serde_json::Value::Array(result))
}
