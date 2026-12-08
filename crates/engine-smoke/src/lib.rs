//! V0.0 compatibility probe. This is deliberately separate from production adapters.
use std::{path::Path, sync::Arc};

use anyhow::{Context, Result, ensure};
use arrow_array::{
    Array, FixedSizeListArray, Float32Array, RecordBatch, StringArray, types::Float32Type,
};
use arrow_schema::{DataType, Field, Schema};
use datafusion::prelude::SessionContext;
use futures::TryStreamExt;
use lancedb::query::{ExecutableQuery, QueryBase};
use serde::Serialize;

const SOURCE: &str = "smoke-source";
const FILE: &str = "smoke-file";
const CHUNK: &str = "smoke-chunk";
const SOURCE_PATH: &str = "fixture://smoke/design.md";

#[derive(Debug, Serialize)]
pub struct SmokeReport {
    pub phase: String,
    pub sqlite: bool,
    pub lancedb: bool,
    pub ladybug: bool,
    pub datafusion: bool,
    pub joined_rows: usize,
    pub path: String,
    pub vector_search: &'static str,
    pub ladybug_library_source: &'static str,
    pub ladybug_crate_version: &'static str,
    pub ladybug_link_mode: &'static str,
}

/// Called in a dedicated child process. Refuse to overwrite existing data.
pub async fn write(directory: &Path) -> Result<()> {
    std::fs::create_dir(directory).context("smoke run directory must not already exist")?;
    let root = directory.to_path_buf();
    tokio::task::spawn_blocking(move || -> Result<()> {
        let mut db = kb_catalog::open(&root.join("catalog.db"))?;
        let tx = db.transaction()?;
        tx.execute(
            "INSERT INTO sources VALUES (?1, 'fixture', 'fixture://smoke', 1)",
            [SOURCE],
        )?;
        tx.execute(
            "INSERT INTO files VALUES (?1, ?2, ?3, 'fixture-v1', 1, 'ready')",
            rusqlite::params![FILE, SOURCE, SOURCE_PATH],
        )?;
        tx.execute(
            "INSERT INTO documents VALUES ('smoke-doc', ?1, 'markdown', 'Smoke', 1)",
            [FILE],
        )?;
        tx.execute(
            "INSERT INTO chunks VALUES (?1, 'smoke-doc', 0, 1, 2, 'fixture-v1', 1)",
            [CHUNK],
        )?;
        tx.commit()?;
        Ok(())
    })
    .await??;

    let vectors = directory.join("vectors");
    let connection = lancedb::connect(vectors.to_str().context("non-UTF8 data directory")?)
        .execute()
        .await?;
    let batch = RecordBatch::try_new(
        Arc::new(Schema::new(vec![
            Field::new("chunk_id", DataType::Utf8, false),
            Field::new(
                "vector",
                DataType::FixedSizeList(Arc::new(Field::new("item", DataType::Float32, true)), 3),
                false,
            ),
        ])),
        vec![
            Arc::new(StringArray::from(vec![CHUNK, "distractor-chunk"])),
            Arc::new(
                FixedSizeListArray::from_iter_primitive::<Float32Type, _, _>(
                    [
                        Some(vec![Some(1.0), Some(0.0), Some(0.0)]),
                        Some(vec![Some(0.0), Some(1.0), Some(0.0)]),
                    ],
                    3,
                ),
            ),
        ],
    )?;
    connection
        .create_table("smoke_chunks", batch)
        .execute()
        .await?;

    let root = directory.to_path_buf();
    tokio::task::spawn_blocking(move || -> Result<()> {
        let db = graph(&root, false)?;
        let conn = lbug::Connection::new(&db)?;
        conn.query("CREATE NODE TABLE Chunk(id STRING, PRIMARY KEY(id))")?;
        conn.query("CREATE NODE TABLE File(id STRING, PRIMARY KEY(id))")?;
        conn.query("CREATE REL TABLE CONTAINED_IN(FROM Chunk TO File)")?;
        // Constants are synthetic fixture data, never user input.
        conn.query("CREATE (:Chunk {id: 'smoke-chunk'})")?;
        conn.query("CREATE (:File {id: 'smoke-file'})")?;
        conn.query("MATCH (c:Chunk), (f:File) CREATE (c)-[:CONTAINED_IN]->(f)")?;
        conn.query("CHECKPOINT")?;
        Ok(())
    })
    .await??;
    Ok(())
}

fn graph(directory: &Path, read_only: bool) -> Result<lbug::Database> {
    Ok(lbug::Database::new(
        directory.join("graph.lbdb"),
        lbug::SystemConfig::default()
            .read_only(read_only)
            .buffer_pool_size(64 * 1024 * 1024)
            .max_num_threads(2)
            .max_db_size(1024 * 1024 * 1024),
    )?)
}

fn strings(batch: &RecordBatch, name: &str) -> Result<Vec<String>> {
    let array = batch
        .column_by_name(name)
        .with_context(|| format!("missing column {name}"))?
        .as_any()
        .downcast_ref::<StringArray>()
        .with_context(|| format!("column {name} must be UTF8"))?;
    ensure!(array.null_count() == 0, "column {name} contains NULL");
    Ok(array.iter().flatten().map(str::to_owned).collect())
}

fn string_batch(columns: &[(&str, Vec<String>)]) -> Result<RecordBatch> {
    let fields = columns
        .iter()
        .map(|(name, _)| Field::new(*name, DataType::Utf8, false))
        .collect::<Vec<_>>();
    let arrays = columns
        .iter()
        .map(|(_, values)| Arc::new(StringArray::from(values.clone())) as arrow_array::ArrayRef)
        .collect();
    Ok(RecordBatch::try_new(Arc::new(Schema::new(fields)), arrays)?)
}

/// Read only after the writer has exited. No data is repaired or inserted here.
pub async fn verify(directory: &Path) -> Result<SmokeReport> {
    ensure!(
        directory.join("catalog.db").is_file(),
        "missing SQLite database"
    );
    ensure!(
        directory.join("graph.lbdb").is_file(),
        "missing Ladybug database"
    );
    let vectors = directory.join("vectors");
    ensure!(vectors.is_dir(), "missing LanceDB directory");
    let connection = lancedb::connect(vectors.to_str().context("non-UTF8 data directory")?)
        .execute()
        .await?;
    let table = connection.open_table("smoke_chunks").execute().await?;
    let hits: Vec<RecordBatch> = table
        .query()
        .limit(1)
        .nearest_to(&[1.0_f32, 0.0, 0.0])?
        .execute()
        .await?
        .try_collect()
        .await?;
    ensure!(
        hits.iter().map(RecordBatch::num_rows).sum::<usize>() == 1,
        "expected one vector hit"
    );
    let hit = hits
        .into_iter()
        .find(|batch| batch.num_rows() == 1)
        .context("missing nonempty vector result batch")?;
    ensure!(
        strings(&hit, "chunk_id")? == [CHUNK],
        "vector search returned wrong chunk"
    );
    let distance = hit
        .column_by_name("_distance")
        .context("missing vector distance")?
        .as_any()
        .downcast_ref::<Float32Array>()
        .context("expected Float32 distance")?;
    ensure!(
        !distance.is_null(0) && distance.value(0).abs() < 1e-6,
        "unexpected vector distance"
    );

    let root = directory.to_path_buf();
    let (links, metadata) = tokio::task::spawn_blocking(move || -> Result<_> {
        let db = graph(&root, true)?;
        let conn = lbug::Connection::new(&db)?;
        let result = conn.query("MATCH (c:Chunk)-[:CONTAINED_IN]->(f:File) RETURN c.id, f.id")?;
        let mut chunk_ids = vec![];
        let mut file_ids = vec![];
        for row in result {
            match row.as_slice() {
                [lbug::Value::String(chunk), lbug::Value::String(file)] => {
                    chunk_ids.push(chunk.clone());
                    file_ids.push(file.clone());
                }
                _ => anyhow::bail!("unexpected Ladybug result schema"),
            }
        }
        ensure!(
            chunk_ids == [CHUNK] && file_ids == [FILE],
            "graph relationship did not persist"
        );
        let links = string_batch(&[("chunk_id", chunk_ids), ("file_id", file_ids)])?;
        let catalog = rusqlite::Connection::open_with_flags(
            root.join("catalog.db"),
            rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
        )?;
        let path: String =
            catalog.query_row("SELECT path FROM files WHERE file_id = ?1", [FILE], |r| {
                r.get(0)
            })?;
        ensure!(path == SOURCE_PATH, "source metadata changed");
        let metadata = string_batch(&[("file_id", vec![FILE.to_owned()]), ("path", vec![path])])?;
        Ok((links, metadata))
    })
    .await??;

    let context = SessionContext::new();
    context.register_batch("hits", hit)?;
    context.register_batch("links", links)?;
    context.register_batch("metadata", metadata)?;
    let joined = context
        .sql(
            "SELECT h.chunk_id, m.path FROM hits h JOIN links l ON h.chunk_id = l.chunk_id \
         JOIN metadata m ON l.file_id = m.file_id",
        )
        .await?
        .collect()
        .await?;
    let joined_rows = joined.iter().map(RecordBatch::num_rows).sum::<usize>();
    ensure!(
        joined_rows == 1,
        "cross-engine JOIN must return one evidence row"
    );
    let paths = joined
        .iter()
        .map(|b| strings(b, "path"))
        .collect::<Result<Vec<_>>>()?
        .into_iter()
        .flatten()
        .collect::<Vec<_>>();
    ensure!(
        paths == [SOURCE_PATH],
        "JOIN returned incorrect source path"
    );
    Ok(SmokeReport {
        phase: "verified_after_process_restart".into(),
        sqlite: true,
        lancedb: true,
        ladybug: true,
        datafusion: true,
        joined_rows,
        path: SOURCE_PATH.into(),
        vector_search: "exact_top_k_on_two_fixture_vectors_no_ann_index",
        ladybug_library_source: lbug::get_library_source(),
        ladybug_crate_version: lbug::VERSION,
        ladybug_link_mode: if option_env!("LBUG_SHARED").is_some() {
            "dynamic"
        } else {
            "static"
        },
    })
}
