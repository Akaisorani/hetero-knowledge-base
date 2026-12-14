use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::Arc,
};

use anyhow::{Context, Result, ensure};
use arrow_array::{
    Array, ArrayRef, FixedSizeListArray, Float32Array, RecordBatch, StringArray, types::Float32Type,
};
use arrow_schema::{DataType, Field, Schema};
use futures::TryStreamExt;
use lancedb::query::{ExecutableQuery, QueryBase};

use crate::model::*;

#[derive(Debug, Clone)]
pub struct Hit {
    pub id: String,
    pub score: f32,
}

pub(crate) async fn previous_vectors(
    path: &Path,
    model: &str,
    dimensions: usize,
) -> Result<BTreeMap<String, Vec<f32>>> {
    ensure!(path.is_dir(), "previous vector index is unavailable");
    let db = lancedb::connect(path.to_str().context("invalid vector path")?)
        .execute()
        .await?;
    let table = db.open_table("chunks").execute().await?;
    let mut stream = table
        .query()
        .select(lancedb::query::Select::columns(&[
            "content_hash",
            "embedding_model",
            "vector",
        ]))
        .execute()
        .await?;
    let mut cached = BTreeMap::new();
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
        }
    }
    Ok(cached)
}

#[derive(Debug, serde::Serialize, serde::Deserialize)]
pub struct VectorBuild {
    pub encoded: usize,
    pub reused: usize,
    pub previous_index_unavailable: bool,
}

pub async fn write_vectors(
    path: &Path,
    snapshot: &Snapshot,
    previous: Option<&Path>,
) -> Result<VectorBuild> {
    write_vectors_using(path, snapshot, previous, None).await
}

pub(crate) type ProviderCache = Arc<std::sync::Mutex<Option<crate::embedding::Provider>>>;

pub(crate) async fn write_vectors_using(
    path: &Path,
    snapshot: &Snapshot,
    previous: Option<&Path>,
    provider: Option<ProviderCache>,
) -> Result<VectorBuild> {
    let (mut cached, previous_index_unavailable) = if let Some(previous) = previous {
        match previous_vectors(previous, &snapshot.model, snapshot.dimensions()).await {
            Ok(vectors) => (vectors, false),
            Err(_) => (BTreeMap::new(), true),
        }
    } else {
        (BTreeMap::new(), false)
    };
    let copy = snapshot.clone();
    let provider = provider.unwrap_or_default();
    let (dimensions, embeddings, build) = tokio::task::spawn_blocking(move || -> Result<_> {
        let mut provider = provider
            .lock()
            .map_err(|_| anyhow::anyhow!("embedding worker interrupted"))?;
        let mut vectors = Vec::new();
        let mut encoded = 0;
        for object in copy.objects().filter(|o| o.searchable()) {
            let key = hash(object.text.as_bytes());
            if let Some(vector) = cached.get(&key) {
                vectors.push(vector.clone());
                continue;
            }
            if provider.is_none() {
                *provider = Some(crate::embedding::Provider::open(&copy)?);
            }
            let vector = provider
                .as_mut()
                .context("embedding provider unavailable")?
                .embed(&object.text, false)?;
            cached.insert(key, vector.clone());
            encoded += 1;
            vectors.push(vector);
        }
        let stats = VectorBuild {
            encoded,
            reused: vectors.len() - encoded,
            previous_index_unavailable,
        };
        Ok((copy.dimensions(), vectors, stats))
    })
    .await??;
    let objects = snapshot
        .objects()
        .filter(|o| o.searchable())
        .collect::<Vec<_>>();
    let schema = Arc::new(Schema::new(vec![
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
    ]));
    let db = lancedb::connect(path.to_str().context("non-Unicode vector path")?)
        .execute()
        .await?;
    if objects.is_empty() {
        db.create_empty_table("chunks", schema).execute().await?;
    } else {
        let batch = RecordBatch::try_new(
            schema,
            vec![
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|o| o.id.as_str()),
                )),
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|o| o.source.source_id.as_str()),
                )),
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|o| hash(o.text.as_bytes())),
                )),
                Arc::new(StringArray::from_iter_values(
                    objects.iter().map(|_| snapshot.model.as_str()),
                )),
                Arc::new(
                    FixedSizeListArray::from_iter_primitive::<Float32Type, _, _>(
                        embeddings
                            .into_iter()
                            .map(|vector| Some(vector.into_iter().map(Some).collect::<Vec<_>>())),
                        dimensions as i32,
                    ),
                ),
            ],
        )?;
        db.create_table("chunks", batch).execute().await?;
    }
    Ok(build)
}

pub async fn vector_search(
    path: &Path,
    query: &str,
    k: usize,
    snapshot: &Snapshot,
    source: Option<&str>,
) -> Result<Vec<Hit>> {
    let copy = snapshot.clone();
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
    let mut query = table.query().limit(k).nearest_to(vector)?;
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

pub(crate) fn graph(path: &Path, read_only: bool) -> Result<lbug::Database> {
    if read_only {
        ensure!(path.is_file(), "graph generation missing; run repair");
    }
    Ok(lbug::Database::new(
        path,
        lbug::SystemConfig::default()
            .read_only(read_only)
            .buffer_pool_size(if read_only { 64 } else { 256 } * 1024 * 1024)
            .max_num_threads(2)
            .max_db_size(4 * 1024 * 1024 * 1024),
    )?)
}

pub fn write_graph(path: &Path, snapshot: &Snapshot) -> Result<()> {
    let nodes = snapshot
        .objects()
        .map(|object| (object.id.as_str(), object.kind.as_str()))
        .collect::<Vec<_>>();
    write_graph_rows(path, &nodes, &snapshot.edges)
}

pub(crate) fn write_graph_rows(
    path: &Path,
    nodes: &[(&str, &str)],
    edges: &[crate::model::Edge],
) -> Result<()> {
    let db = graph(path, false)?;
    let conn = lbug::Connection::new(&db)?;
    conn.query("CREATE NODE TABLE Object(id STRING,kind STRING,PRIMARY KEY(id))")?;
    conn.query("CREATE REL TABLE Link(FROM Object TO Object,relation STRING,evidence STRING,method STRING,confidence DOUBLE)")?;
    let node_ids: BTreeSet<_> = nodes.iter().map(|(id, _)| *id).collect();
    ensure!(node_ids.len() == nodes.len(), "duplicate graph object ID");
    // Native COPY resolves primary keys in bulk. Repeated MATCH/CREATE
    // batches need buffers for scans over the growing node table.
    let node_type = lbug::LogicalType::Struct {
        fields: vec![
            ("id".into(), lbug::LogicalType::String),
            ("kind".into(), lbug::LogicalType::String),
        ],
    };
    let mut node =
        conn.prepare("COPY Object FROM (UNWIND $rows AS item RETURN item.id,item.kind)")?;
    for batch in nodes.chunks(4096) {
        let rows = batch
            .iter()
            .map(|(id, kind)| {
                lbug::Value::Struct(vec![
                    ("id".into(), lbug::Value::String((*id).into())),
                    ("kind".into(), lbug::Value::String((*kind).into())),
                ])
            })
            .collect();
        conn.execute(
            &mut node,
            vec![("rows", lbug::Value::List(node_type.clone(), rows))],
        )
        .context("load graph nodes")?;
    }
    let edge_type = lbug::LogicalType::Struct {
        fields: ["src", "dst", "relation", "evidence", "method"]
            .iter()
            .map(|name| (name.to_string(), lbug::LogicalType::String))
            .chain(std::iter::once((
                "confidence".into(),
                lbug::LogicalType::Double,
            )))
            .collect(),
    };
    let mut edge = conn.prepare("COPY Link FROM (UNWIND $rows AS item RETURN item.src,item.dst,item.relation,item.evidence,item.method,item.confidence)")?;
    for batch in edges.chunks(4096) {
        let rows = batch
            .iter()
            .filter(|edge| {
                node_ids.contains(edge.from.as_str()) && node_ids.contains(edge.to.as_str())
            })
            .map(|edge| {
                lbug::Value::Struct(vec![
                    ("src".into(), lbug::Value::String(edge.from.clone())),
                    ("dst".into(), lbug::Value::String(edge.to.clone())),
                    (
                        "relation".into(),
                        lbug::Value::String(edge.relation.clone()),
                    ),
                    (
                        "evidence".into(),
                        lbug::Value::String(edge.evidence.clone()),
                    ),
                    ("method".into(), lbug::Value::String(edge.method.clone())),
                    ("confidence".into(), lbug::Value::Double(edge.confidence)),
                ])
            })
            .collect::<Vec<_>>();
        if rows.is_empty() {
            continue;
        }
        conn.execute(
            &mut edge,
            vec![("rows", lbug::Value::List(edge_type.clone(), rows))],
        )
        .context("load graph relationships")?;
    }
    conn.query("CHECKPOINT").context("checkpoint graph index")?;
    Ok(())
}

#[derive(Debug, Clone)]
pub struct Link {
    pub root: String,
    pub related: String,
    pub relation: String,
    pub evidence: String,
    pub method: String,
    pub confidence: f64,
    pub depth: usize,
}
#[derive(Default)]
pub struct Expansion {
    pub links: Vec<Link>,
    pub batches: usize,
    pub truncated: bool,
}

pub fn expand(
    path: &Path,
    seeds: &[String],
    hops: usize,
    budget: usize,
    remaining_ms: impl Fn() -> Result<u64>,
) -> Result<Expansion> {
    expand_using(path, seeds, hops, budget, remaining_ms, false)
}

pub(crate) fn expand_context(
    path: &Path,
    seeds: &[String],
    remaining_ms: impl Fn() -> Result<u64>,
) -> Result<Expansion> {
    expand_using(path, seeds, 1, 8, remaining_ms, true)
}

fn expand_using(
    path: &Path,
    seeds: &[String],
    hops: usize,
    budget: usize,
    remaining_ms: impl Fn() -> Result<u64>,
    context_only: bool,
) -> Result<Expansion> {
    ensure!(
        hops <= 3 && budget > 0 && budget <= 500,
        "invalid graph budget"
    );
    let db = graph(path, true)?;
    let conn = lbug::Connection::new(&db)?;
    conn.set_query_timeout(remaining_ms()?);
    let filter = if context_only {
        " AND e.relation IN ['REPLIES_TO','IN_THREAD','NEXT_MESSAGE','PREVIOUS_MESSAGE','HAS_ATTACHMENT']"
    } else {
        " AND NOT e.relation IN ['NEXT_MESSAGE','PREVIOUS_MESSAGE']"
    };
    let query = format!(
        "MATCH (a:Object)-[e:Link]->(b:Object) WHERE a.id IN $ids{filter} RETURN a.id,b.id,e.relation,e.evidence,e.method,e.confidence ORDER BY a.id,b.id,e.relation LIMIT 20001"
    );
    let mut statement = conn.prepare(&query)?;
    let mut result = Expansion::default();
    let mut frontier = seeds
        .iter()
        .map(|id| (id.clone(), id.clone()))
        .collect::<BTreeSet<_>>();
    let mut visited = frontier.clone();
    let mut seen_edges = BTreeSet::new();
    let mut per_root = BTreeMap::<String, usize>::new();
    for depth in 1..=hops {
        if frontier.is_empty() {
            break;
        }
        let ids = frontier
            .iter()
            .map(|(_, id)| id.clone())
            .collect::<BTreeSet<_>>();
        let mut adjacent = BTreeMap::<String, Vec<Edge>>::new();
        conn.set_query_timeout(remaining_ms()?);
        let query = conn.execute(
            &mut statement,
            vec![(
                "ids",
                lbug::Value::List(
                    lbug::LogicalType::String,
                    ids.into_iter().map(lbug::Value::String).collect(),
                ),
            )],
        )?;
        result.batches += 1;
        let mut rows = 0;
        for row in query {
            rows += 1;
            if rows > 20_000 {
                result.truncated = true;
                break;
            }
            match row.as_slice() {
                [
                    lbug::Value::String(from),
                    lbug::Value::String(to),
                    lbug::Value::String(relation),
                    lbug::Value::String(evidence),
                    lbug::Value::String(method),
                    lbug::Value::Double(confidence),
                ] => {
                    adjacent.entry(from.clone()).or_default().push(Edge {
                        from: from.clone(),
                        to: to.clone(),
                        relation: relation.clone(),
                        evidence: evidence.clone(),
                        method: method.clone(),
                        confidence: *confidence,
                    });
                }
                _ => anyhow::bail!("unexpected graph result schema"),
            }
        }
        if context_only {
            for edges in adjacent.values_mut() {
                edges.sort_by(|a, b| {
                    let weight = |edge: &Edge| {
                        crate::graph_weight::strength(&edge.relation, edge.confidence)
                    };
                    weight(b).total_cmp(&weight(a))
                });
            }
        }
        let mut next = BTreeSet::new();
        for (root, current) in &frontier {
            remaining_ms()?;
            for edge in adjacent.get(current).into_iter().flatten() {
                if !seen_edges.insert((root.clone(), edge.to.clone(), edge.relation.clone())) {
                    continue;
                }
                let count = per_root.entry(root.clone()).or_default();
                if *count >= budget {
                    result.truncated = true;
                    continue;
                }
                *count += 1;
                result.links.push(Link {
                    root: root.clone(),
                    related: edge.to.clone(),
                    relation: edge.relation.clone(),
                    evidence: edge.evidence.clone(),
                    method: edge.method.clone(),
                    confidence: edge.confidence,
                    depth,
                });
                if visited.insert((root.clone(), edge.to.clone())) {
                    next.insert((root.clone(), edge.to.clone()));
                }
            }
        }
        frontier = next;
    }
    Ok(result)
}

pub fn text_column(batch: &RecordBatch, name: &str) -> Result<Vec<String>> {
    let array = batch
        .column_by_name(name)
        .with_context(|| format!("missing column {name}"))?
        .as_any()
        .downcast_ref::<StringArray>()
        .context("expected UTF8 column")?;
    ensure!(array.null_count() == 0, "unexpected NULL string");
    Ok(array.iter().flatten().map(str::to_owned).collect())
}

pub async fn join(
    hits: &[Hit],
    links: &[Link],
    objects: &[Object],
) -> Result<Vec<(String, String, String, f32)>> {
    use datafusion::prelude::SessionContext;
    let schema = |fields: Vec<(&str, DataType)>| {
        Arc::new(Schema::new(
            fields
                .into_iter()
                .map(|(name, t)| Field::new(name, t, false))
                .collect::<Vec<_>>(),
        ))
    };
    let strings = |values: Vec<String>| Arc::new(StringArray::from(values)) as ArrayRef;
    let hit_batch = RecordBatch::try_new(
        schema(vec![
            ("root_id", DataType::Utf8),
            ("score", DataType::Float32),
        ]),
        vec![
            strings(hits.iter().map(|h| h.id.clone()).collect()),
            Arc::new(Float32Array::from(
                hits.iter().map(|h| h.score).collect::<Vec<_>>(),
            )),
        ],
    )?;
    let link_batch = RecordBatch::try_new(
        schema(vec![
            ("root_id", DataType::Utf8),
            ("related_id", DataType::Utf8),
            ("relation", DataType::Utf8),
            ("factor", DataType::Float32),
        ]),
        vec![
            strings(links.iter().map(|l| l.root.clone()).collect()),
            strings(links.iter().map(|l| l.related.clone()).collect()),
            strings(links.iter().map(|l| l.relation.clone()).collect()),
            Arc::new(Float32Array::from(
                links
                    .iter()
                    .map(|l| 0.9_f32.powi(l.depth as i32))
                    .collect::<Vec<_>>(),
            )),
        ],
    )?;
    let metadata = RecordBatch::try_new(
        schema(vec![("object_id", DataType::Utf8)]),
        vec![strings(objects.iter().map(|o| o.id.clone()).collect())],
    )?;
    let context = SessionContext::new();
    context.register_batch("hits", hit_batch)?;
    context.register_batch("links", link_batch)?;
    context.register_batch("metadata", metadata)?;
    let batches = context.sql("SELECT DISTINCT h.root_id,l.related_id,l.relation,h.score*l.factor AS score FROM hits h JOIN links l ON h.root_id=l.root_id JOIN metadata m ON l.related_id=m.object_id ORDER BY score DESC,h.root_id,l.related_id,l.relation").await?.collect().await?;
    let mut rows = vec![];
    for batch in batches {
        let roots = text_column(&batch, "root_id")?;
        let ids = text_column(&batch, "related_id")?;
        let relations = text_column(&batch, "relation")?;
        let scores = batch
            .column_by_name("score")
            .context("missing score")?
            .as_any()
            .downcast_ref::<Float32Array>()
            .context("score must be Float32")?;
        for index in 0..batch.num_rows() {
            rows.push((
                roots[index].clone(),
                ids[index].clone(),
                relations[index].clone(),
                scores.value(index),
            ));
        }
    }
    Ok(rows)
}
