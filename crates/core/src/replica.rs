//! Private, local stdio interface for the connection service. No commands,
//! SQL, model URLs or replica paths are accepted from network requests.
mod graph;
use crate::{
    embedding::{E5_ID, LocalModel, Provider},
    vision::{self, Profile},
};
use anyhow::{Context, Result, bail, ensure};
use arrow_array::{
    Array, FixedSizeListArray, Float32Array, RecordBatch, RecordBatchIterator, StringArray,
};
use arrow_schema::{ArrowError, DataType, Field, Schema};
use base64::{Engine, engine::general_purpose::STANDARD};
use futures::TryStreamExt;
use lance::{
    dataset::Dataset,
    index::{DatasetIndexExt, vector::VectorIndexParams},
};
use lance_index::IndexType;
use lance_linalg::distance::MetricType;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    path::{Path, PathBuf},
    sync::Arc,
};

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Export {
        path: PathBuf,
    },
    Embed {
        model: PathBuf,
        profile: String,
        text: String,
    },
    Build {
        path: PathBuf,
        dim: usize,
        model: Option<PathBuf>,
    },
    ArchiveNearest {
        path: PathBuf,
        vector: Vec<f32>,
        take: usize,
    },
    Nearest {
        path: PathBuf,
        vector: Vec<f32>,
        take: usize,
        exact: bool,
    },
    BuildGraph {
        path: PathBuf,
    },
    OpenGraphs {
        paths: Vec<PathBuf>,
    },
    Adjacent {
        source: usize,
        oid: String,
    },
    CloseGraphs,
}

fn read<T: serde::de::DeserializeOwned>() -> Result<Option<T>> {
    const MAX: u64 = 16 << 20;
    let mut buf = Vec::new();
    if io::stdin().lock().take(MAX).read_until(b'\n', &mut buf)? == 0 {
        return Ok(None);
    }
    ensure!(
        buf.last() == Some(&b'\n'),
        "incomplete or oversized replica frame"
    );
    Ok(Some(serde_json::from_slice(&buf)?))
}
fn send(value: &Value) -> Result<()> {
    let mut out = io::stdout().lock();
    serde_json::to_writer(&mut out, value)?;
    out.write_all(b"\n")?;
    out.flush()?;
    Ok(())
}
fn uri(path: &Path) -> Result<&str> {
    ensure!(path.is_absolute(), "expected local absolute dataset path");
    path.to_str().context("invalid local path")
}
async fn export(path: &Path) -> Result<()> {
    let ds = Dataset::open(uri(path)?).await?;
    let mut stream = ds
        .scan()
        .project(&["object_id", "embedding_model", "vector"])?
        .batch_size(1024)
        .try_into_stream()
        .await?;
    while let Some(batch) = stream.try_next().await? {
        let ids = crate::engines::text_column(&batch, "object_id")?;
        let models = crate::engines::text_column(&batch, "embedding_model")?;
        let vectors = batch
            .column_by_name("vector")
            .and_then(|a| a.as_any().downcast_ref::<FixedSizeListArray>())
            .context("missing vectors")?;
        ensure!(
            vectors.value_length() == 384 && vectors.null_count() == 0,
            "bad E5 shape"
        );
        for i in 0..batch.num_rows() {
            if models[i] != E5_ID {
                continue;
            }
            let v = vectors.value(i);
            let v = v
                .as_any()
                .downcast_ref::<Float32Array>()
                .context("bad vector type")?;
            ensure!(v.null_count() == 0, "null embedding");
            let bytes: Vec<u8> = v.values().iter().flat_map(|v| v.to_le_bytes()).collect();
            send(&json!({"row":[ids[i],STANDARD.encode(bytes)]}))?;
        }
    }
    Ok(())
}

#[derive(Deserialize)]
struct Row(String, String, Option<String>, Option<String>);
fn vector_batch(
    rows: Vec<Row>,
    dim: usize,
    model: Option<&Path>,
    schema: Arc<Schema>,
) -> Result<RecordBatch> {
    ensure!(rows.len() <= 1024, "oversized batch");
    let mut ids = Vec::new();
    let mut keys = Vec::new();
    let mut buf = Vec::with_capacity(dim * rows.len());
    let mut provider = None;
    for Row(oid, key, raw, text) in rows {
        ids.push(oid);
        keys.push(key);
        if let Some(raw) = raw {
            let bytes = STANDARD.decode(raw)?;
            ensure!(bytes.len() == dim * 4, "wrong vector dimension");
            let values = bytes
                .chunks_exact(4)
                .map(|b| f32::from_le_bytes(b.try_into().unwrap()));
            let norm: f64 = values.clone().map(|x| f64::from(x).powi(2)).sum();
            ensure!(norm > 0.95 && norm < 1.05, "invalid embedding");
            buf.extend(values);
        } else {
            ensure!(dim == 384, "missing image vector");
            if provider.is_none() {
                let m = LocalModel::from_directory(model.context("missing E5")?)?;
                provider = Some(Provider::for_model(&m)?);
            }
            buf.extend(
                provider
                    .as_mut()
                    .unwrap()
                    .embed(&text.context("missing passage")?, false)?,
            );
        }
    }
    let vectors = FixedSizeListArray::try_new(
        Arc::new(Field::new("item", DataType::Float32, true)),
        dim as i32,
        Arc::new(Float32Array::from(buf)),
        None,
    )?;
    Ok(RecordBatch::try_new(
        schema,
        vec![
            Arc::new(StringArray::from(ids)),
            Arc::new(StringArray::from(keys)),
            Arc::new(vectors),
        ],
    )?)
}

async fn build(path: &Path, dim: usize, model: Option<PathBuf>) -> Result<()> {
    ensure!(
        matches!(dim, 384 | 768) && !path.exists(),
        "invalid staging dataset"
    );
    let schema = Arc::new(Schema::new(vec![
        Field::new("oid", DataType::Utf8, false),
        Field::new("key", DataType::Utf8, false),
        Field::new(
            "vector",
            DataType::FixedSizeList(
                Arc::new(Field::new("item", DataType::Float32, true)),
                dim as i32,
            ),
            false,
        ),
    ]));
    let fields = schema.clone();
    let mut done = false;
    let batches = std::iter::from_fn(move || {
        if done {
            return None;
        }
        match read::<Option<Vec<Row>>>() {
            Ok(Some(Some(rows))) => Some(
                vector_batch(rows, dim, model.as_deref(), fields.clone())
                    .map_err(|e| ArrowError::ExternalError(e.into())),
            ),
            Ok(Some(None)) => {
                done = true;
                None
            }
            _ => {
                done = true;
                Some(Err(ArrowError::ParseError(
                    "incomplete replica batch".into(),
                )))
            }
        }
    });
    let reader = RecordBatchIterator::new(batches, schema);
    let mut ds = Dataset::write(reader, uri(path)?, None).await?;
    let count = ds.count_rows(None).await?;
    if count >= 2048 {
        let params = VectorIndexParams::ivf_flat(count.isqrt(), MetricType::Cosine);
        ds.create_index(&["vector"], IndexType::Vector, None, &params, true)
            .await?;
    }
    Ok(())
}
async fn nearest(
    path: &Path,
    vector: Vec<f32>,
    take: usize,
    exact: bool,
    archive: bool,
) -> Result<Value> {
    ensure!(
        matches!(vector.len(), 384 | 768) && take > 0 && vector.iter().all(|v| v.is_finite()),
        "bad query"
    );
    let ds = Dataset::open(uri(path)?).await?;
    let count = ds.count_rows(None).await?;
    if count == 0 {
        return Ok(json!([0, []]));
    }
    let mut scan = ds.scan();
    let columns: &[&str] = if archive {
        &["object_id"]
    } else {
        &["oid", "key"]
    };
    scan.project(columns)?
        .nearest("vector", &Float32Array::from(vector), take.min(count))?
        .distance_metric(MetricType::Cosine)
        .use_index(!exact && count >= 2048)
        .nprobes(16.max(count.isqrt() / 4));
    let batch = scan.try_into_batch().await?;
    let ids = crate::engines::text_column(&batch, columns[0])?;
    if archive {
        return Ok(json!([count, ids]));
    }
    let keys = crate::engines::text_column(&batch, "key")?;
    let dist = batch
        .column_by_name("_distance")
        .and_then(|a| a.as_any().downcast_ref::<Float32Array>())
        .context("no distance")?;
    let hits = (0..batch.num_rows())
        .map(|i| (dist.value(i), &ids[i], &keys[i]))
        .collect::<Vec<_>>();
    Ok(json!([count, hits]))
}

pub async fn serve() -> Result<()> {
    crate::embedding::enable_model_reuse();
    let mut graphs = Vec::new();
    while let Some(request) = read::<Request>()? {
        let result = match request {
            Request::Embed {
                model,
                profile,
                text,
            } => {
                ensure!(
                    !text.is_empty() && text.chars().count() <= 4096,
                    "invalid query"
                );
                let vector = match profile.as_str() {
                    "e5" => Provider::for_model(&LocalModel::from_directory(&model)?)?
                        .embed(&text, true)?,
                    "fixed" => vision::replica_query(&model, &text, Profile::Fixed)?,
                    "naflex" => vision::replica_query(&model, &text, Profile::NaFlexInt8)?,
                    _ => bail!("invalid replica model"),
                };
                json!(vector)
            }
            Request::Export { path } => {
                export(&path).await?;
                Value::Null
            }
            Request::Build { path, dim, model } => {
                build(&path, dim, model).await?;
                Value::Null
            }
            Request::ArchiveNearest { path, vector, take } => {
                ensure!(vector.len() == 384 && take <= 4096, "invalid archive query");
                nearest(&path, vector, take, true, true).await?
            }
            Request::Nearest {
                path,
                vector,
                take,
                exact,
            } => nearest(&path, vector, take, exact, false).await?,
            Request::BuildGraph { path } => {
                graph::build(&path)?;
                Value::Null
            }
            Request::OpenGraphs { paths } => {
                ensure!((1..=16).contains(&paths.len()), "invalid scope");
                graphs = paths
                    .iter()
                    .map(|p| crate::engines::graph(p, true))
                    .collect::<Result<_>>()?;
                Value::Null
            }
            Request::Adjacent { source, oid } => graph::adjacent(&graphs, source, &oid)?,
            Request::CloseGraphs => {
                graphs.clear();
                Value::Null
            }
        };
        send(&json!({"result":result}))?;
    }
    Ok(())
}
