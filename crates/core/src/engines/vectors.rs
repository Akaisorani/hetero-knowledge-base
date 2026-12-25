//! Lance vector generation, incremental reuse and nearest-neighbor reads.
mod delta;
use super::{Hit, text_column};
use crate::model::*;
use anyhow::{Context, Result, ensure};
use arrow_array::{Array, FixedSizeListArray, Float32Array, RecordBatch, StringArray};
use arrow_schema::{DataType, Field, Schema};
use futures::TryStreamExt;
use lancedb::query::{ExecutableQuery, QueryBase};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::Arc,
    time::Instant,
};

pub(crate) async fn archive_sample(
    path: &Path,
    model: &str,
    dimensions: usize,
) -> Result<Vec<Vec<f32>>> {
    Ok(read_vectors(path, model, dimensions, None, 1024)
        .await?
        .into_values()
        .collect())
}

async fn read_vectors(
    path: &Path,
    model: &str,
    dimensions: usize,
    filter: Option<String>,
    limit: usize,
) -> Result<BTreeMap<String, Vec<f32>>> {
    ensure!(path.is_dir(), "previous vector index is unavailable");
    let db = lancedb::connect(path.to_str().context("invalid vector path")?)
        .execute()
        .await?;
    let table = db.open_table("chunks").execute().await?;
    let mut query = table.query();
    if let Some(filter) = filter {
        query = query.only_if(filter);
    }
    let mut stream = query
        .select(lancedb::query::Select::columns(&[
            "content_hash",
            "embedding_model",
            "vector",
        ]))
        .execute()
        .await?;
    let mut cached = BTreeMap::<String, Vec<f32>>::new();
    while let Some(batch) = stream.try_next().await? {
        let hashes = batch
            .column(0)
            .as_any()
            .downcast_ref::<StringArray>()
            .context("invalid hash column")?;
        let models = batch
            .column(1)
            .as_any()
            .downcast_ref::<StringArray>()
            .context("invalid model column")?;
        let vectors = batch
            .column(2)
            .as_any()
            .downcast_ref::<FixedSizeListArray>()
            .context("invalid vectors")?;
        ensure!(
            vectors.value_length() == dimensions as i32,
            "previous vector space has different dimensions"
        );
        for i in 0..batch.num_rows() {
            ensure!(models.value(i) == model, "previous vector space differs");
            if cached.len() == limit
                && cached
                    .last_key_value()
                    .is_some_and(|(key, _)| hashes.value(i) > key.as_str())
            {
                continue;
            }
            let values = vectors.value(i);
            let floats = values
                .as_any()
                .downcast_ref::<Float32Array>()
                .context("invalid vector type")?;
            ensure!(
                floats.null_count() == 0 && floats.values().iter().all(|v| v.is_finite()),
                "invalid vector data"
            );
            cached.insert(hashes.value(i).to_string(), floats.values().to_vec());
            if cached.len() > limit {
                cached.pop_last();
            }
        }
    }
    Ok(cached)
}

#[derive(Default, Debug, serde::Serialize, serde::Deserialize)]
#[serde(default)]
pub struct VectorBuild {
    pub incremental: bool,
    pub linked_bytes: u64,
    pub rows_written: usize,
    pub cached_vectors: usize,
    pub encoded: usize,
    pub reused: usize,
    pub previous_index_unavailable: bool,
    pub backend: String,
    pub model_open_ms: u64,
    pub encode_ms: u64,
    pub write_ms: u64,
    pub total_ms: u64,
    pub workers: usize,
    pub calls: usize,
    pub windows: usize,
    pub max_rows: usize,
    pub tokens: usize,
    pub padding: usize,
}

pub async fn write_vectors(
    path: &Path,
    snapshot: &Arc<Snapshot>,
    previous: Option<&Path>,
) -> Result<VectorBuild> {
    write_impl(path, snapshot, previous, None, false, None).await
}

pub(crate) type ProviderCache = Arc<std::sync::Mutex<Option<crate::embedding::pool::Pool>>>;

pub(crate) async fn write_vectors_using(
    path: &Path,
    snapshot: &Arc<Snapshot>,
    previous: Option<&Path>,
    provider: Option<ProviderCache>,
    send: Option<fn(crate::ingestion::ScanProgress<'_>)>,
) -> Result<VectorBuild> {
    write_impl(path, snapshot, previous, provider, true, send).await
}

async fn write_impl(
    path: &Path,
    snapshot: &Arc<Snapshot>,
    previous: Option<&Path>,
    provider: Option<ProviderCache>,
    allow_delta: bool,
    send: Option<fn(crate::ingestion::ScanProgress<'_>)>,
) -> Result<VectorBuild> {
    let started = Instant::now();
    let input = Arc::clone(snapshot);
    let rows: delta::Rows = tokio::task::spawn_blocking(move || {
        input
            .objects()
            .filter(|o| o.searchable())
            .enumerate()
            .map(|(i, o)| (i, hash(o.text.as_bytes())))
            .collect()
    })
    .await?;
    let total = rows.len();
    let mut delta = None;
    let mut cached = BTreeMap::new();
    let mut unavailable = false;
    if let Some(old) = previous {
        if allow_delta && let Ok(Some(plan)) = delta::plan(old, path, snapshot, &rows).await {
            if plan.reuse.is_empty() {
                delta = Some(plan);
            } else if let Ok(filter) = delta::predicate("content_hash", plan.reuse.iter().cloned())
                && let Ok(hits) = read_vectors(
                    old,
                    &snapshot.model,
                    snapshot.dimensions(),
                    Some(filter),
                    usize::MAX,
                )
                .await
                && hits.len() == plan.reuse.len()
            {
                cached = hits;
                delta = Some(plan);
            }
        }
        if delta.is_none() {
            match read_vectors(
                old,
                &snapshot.model,
                snapshot.dimensions(),
                None,
                usize::MAX,
            )
            .await
            {
                Ok(all) => cached = all,
                Err(_) => unavailable = true,
            }
        }
    }
    let rows = if let Some(plan) = &mut delta {
        std::mem::take(&mut plan.rows)
    } else {
        rows
    };
    let linked_bytes = delta.as_ref().map_or(0, |p| p.linked_bytes);
    let provider = provider.unwrap_or_default();
    let snapshot = Arc::clone(snapshot);
    let model = snapshot.model.clone();
    let dimensions = snapshot.dimensions();
    let (batch, mut build) = tokio::task::spawn_blocking(move || -> Result<_> {
        let objects = snapshot
            .objects()
            .filter(|o| o.searchable())
            .collect::<Vec<_>>();
        let (objects, keys): (Vec<_>, Vec<_>) =
            rows.into_iter().map(|(i, key)| (objects[i], key)).unzip();
        let mut seen = BTreeSet::new();
        let missing = keys
            .iter()
            .enumerate()
            .filter_map(|(i, key)| (!cached.contains_key(key) && seen.insert(key)).then_some(i))
            .collect::<Vec<_>>();
        let mut build = VectorBuild {
            encoded: missing.len(),
            reused: total - missing.len(),
            previous_index_unavailable: unavailable,
            incremental: linked_bytes > 0,
            linked_bytes,
            cached_vectors: cached.len(),
            rows_written: keys.len(),
            ..Default::default()
        };
        if !missing.is_empty() {
            let mut progress = crate::ingestion::Progress::new(send);
            let mut encoded = 0;
            progress.update("embed", Path::new(""), encoded, Some(missing.len()));
            let mut slot = provider
                .lock()
                .map_err(|_| anyhow::anyhow!("embedding worker interrupted"))?;
            let start = Instant::now();
            if slot.is_none() {
                *slot = Some(crate::embedding::pool::Pool::open(&snapshot)?);
            }
            let encoder = slot.as_mut().context("embedding provider unavailable")?;
            if let Some(source) = encoder.remote_source() {
                ensure!(snapshot.model == crate::embedding::E5_ID && snapshot.local_model.is_some(),
                    "remote indexing requires the pinned E5 model");
                ensure!(missing.iter().all(|&i| objects[i].source.source_id == source),
                    "refusing to send passages from another source; rebuild that source locally first");
            }
            let input_bytes = missing.iter().map(|&i| objects[i].text.len()).sum();
            encoder.prepare(missing.len(), input_bytes)?;
            build.model_open_ms = start.elapsed().as_millis() as u64;
            encoder.take_stats();
            let start = Instant::now();
            for chunk in missing.chunks(encoder.batch_size()) {
                let texts = chunk
                    .iter()
                    .map(|&i| objects[i].text.as_str())
                    .collect::<Vec<_>>();
                let vectors = encoder.passages(&texts)?;
                ensure!(vectors.len() == chunk.len(), "incomplete embedding batch");
                encoded += vectors.len();
                progress.update("embed", Path::new(""), encoded, Some(missing.len()));
                for (&i, v) in chunk.iter().zip(vectors) {
                    cached.insert(keys[i].clone(), v);
                }
            }
            build.encode_ms = start.elapsed().as_millis() as u64;
            let stats = encoder.take_stats();
            build.calls = stats.calls;
            build.windows = stats.windows;
            build.max_rows = stats.max_rows;
            build.tokens = stats.tokens;
            build.padding = stats.padded;
            build.workers = encoder.len();
            build.backend = encoder.backend();
        }
        // One contiguous Arrow-compatible buffer, with no intermediate Vec<Option<f32>>.
        let mut values = Vec::with_capacity(keys.len() * dimensions);
        for key in &keys {
            let vector = cached.get(key).context("missing generated vector")?;
            ensure!(vector.len() == dimensions, "embedding dimension mismatch");
            values.extend_from_slice(vector);
        }
        let vectors = FixedSizeListArray::try_new(
            Arc::new(Field::new("item", DataType::Float32, true)),
            dimensions as i32,
            Arc::new(Float32Array::from(values)),
            None,
        )?;
        let batch = RecordBatch::try_new(
            schema(dimensions),
            vec![
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|o| o.id.as_str()),
                )),
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|o| o.source.source_id.as_str()),
                )),
                Arc::new(StringArray::from_iter_values(keys.iter())),
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|_| model.as_str()),
                )),
                Arc::new(vectors),
            ],
        )?;
        Ok((batch, build))
    })
    .await??;
    let writing = Instant::now();
    crate::ingestion::Progress::new(send).update("vectors", Path::new(""), 0, None);
    if let Some(plan) = delta {
        plan.commit(path, batch).await?;
    } else {
        let db = lancedb::connect(path.to_str().context("non-Unicode vector path")?)
            .execute()
            .await?;
        if batch.num_rows() == 0 {
            db.create_empty_table("chunks", batch.schema())
                .execute()
                .await?;
        } else {
            db.create_table("chunks", batch).execute().await?;
        }
    }
    build.write_ms = writing.elapsed().as_millis() as u64;
    build.total_ms = started.elapsed().as_millis() as u64;
    Ok(build)
}

fn schema(dimensions: usize) -> Arc<Schema> {
    Arc::new(Schema::new(vec![
        Field::new("object_id", DataType::Utf8, false),
        Field::new("source_id", DataType::Utf8, false),
        Field::new("content_hash", DataType::Utf8, false),
        Field::new("embedding_model", DataType::Utf8, false),
        Field::new(
            "vector",
            DataType::FixedSizeList(
                Arc::new(Field::new("item", DataType::Float32, true)),
                dimensions as i32,
            ),
            false,
        ),
    ]))
}

pub async fn vector_search(
    path: &Path,
    query: &str,
    k: usize,
    snapshot: &Snapshot,
    source: Option<&str>,
) -> Result<Vec<Hit>> {
    let copy = Snapshot {
        model: snapshot.model.clone(),
        local_model: snapshot.local_model.clone(),
        ..Snapshot::empty()
    };
    let question = query.to_owned();
    let vector = tokio::task::spawn_blocking(move || {
        crate::embedding::Provider::open(&copy)?.embed(&question, true)
    })
    .await??;
    vector_neighbors(path, vector, k, snapshot, source).await
}

pub(crate) async fn vector_neighbors(
    path: &Path,
    vector: Vec<f32>,
    k: usize,
    snapshot: &Snapshot,
    source: Option<&str>,
) -> Result<Vec<Hit>> {
    ensure!(path.is_dir(), "vector generation missing; run repair");
    let db = lancedb::connect(path.to_str().context("non-Unicode vector path")?)
        .execute()
        .await?;
    let table = db.open_table("chunks").execute().await?;
    let mut query =
        table
            .query()
            .limit(k)
            .nearest_to(vector)?
            .select(lancedb::query::Select::columns(&[
                "object_id",
                "embedding_model",
            ]));
    if let Some(source) = source {
        ensure!(
            table.schema().await?.field_with_name("source_id").is_ok(),
            "this vector generation predates source filtering; run kb repair"
        );
        query = query.only_if(format!("source_id = '{}'", source.replace('\'', "''")));
    }
    let batches: Vec<RecordBatch> = query.execute().await?.try_collect().await?;
    let mut hits = vec![];
    for batch in batches {
        let ids = text_column(&batch, "object_id")?;
        let distances = batch
            .column_by_name("_distance")
            .context("missing distance")?
            .as_any()
            .downcast_ref::<Float32Array>()
            .context("invalid distance type")?;
        let models = text_column(&batch, "embedding_model")?;
        for (index, id) in ids.iter().enumerate() {
            ensure!(
                models[index] == snapshot.model && !distances.is_null(index),
                "invalid vector model/distance"
            );
            let distance = distances.value(index);
            ensure!(
                distance.is_finite() && distance >= 0.0,
                "invalid vector distance"
            );
            hits.push(Hit {
                id: id.clone(),
                score: 1.0 / (1.0 + distance),
            });
        }
    }
    hits.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| a.id.cmp(&b.id)));
    Ok(hits)
}
