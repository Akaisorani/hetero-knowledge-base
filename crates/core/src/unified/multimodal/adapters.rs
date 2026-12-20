use std::collections::{HashSet, VecDeque};

use arrow_array::{Array, Float32Array, cast::AsArray};
use datafusion::{
    catalog::MemorySchemaProvider,
    common::TableReference,
    logical_expr::{Join, Operator},
};
use lancedb::query::{ExecutableQuery, QueryBase};
use lbug::{LogicalType, Value as Cypher};
use rusqlite::params;

use super::{
    super::dialect::{Graph, Projection},
    *,
};

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(super) struct BoundGraph {
    fraud: bool,
    memory: bool,
    cypher: String,
    projections: Vec<String>,
    types: Vec<DataType>,
    two_keys: bool,
    depth: Option<usize>,
    reverse: bool,
}

impl BoundGraph {
    pub(super) fn shape(&self) -> (bool, bool, usize, bool) {
        (
            self.fraud,
            self.reverse,
            self.depth.unwrap_or(1),
            self.two_keys,
        )
    }
    pub(super) fn frontier(&self) -> bool {
        matches!(self.depth, Some(1..=4))
            && !self.two_keys
            && self
                .projections
                .iter()
                .all(|p| matches!(p.as_str(), "a.id" | "b.id" | "length(e)"))
            && std::env::var("KB_SQL_GRAPH").as_deref() != Ok("native")
    }
    pub(super) fn detail(&self) -> String {
        format!(
            "graph={}, {} {}, {} endpoint key(s)",
            if self.fraud {
                "fraud.social"
            } else if self.memory {
                "knowledge.memory_graph"
            } else {
                "knowledge.graph"
            },
            self.depth.map_or_else(
                || "one hop".into(),
                |depth| format!(
                    "shortest up to {depth} hops ({})",
                    if self.frontier() {
                        "shared frontier"
                    } else {
                        "native"
                    }
                )
            ),
            if self.reverse { "incoming" } else { "outgoing" },
            1 + usize::from(self.two_keys)
        )
    }
}

type GraphBinding = (BoundGraph, Vec<(Argument, DataType)>, SchemaRef);

pub(super) fn bind_graph(
    name: &str,
    pattern: Graph,
    fraud_available: bool,
) -> Result<GraphBinding> {
    let (fraud, node, edge, key_type) = match name {
        "fraud.social" if fraud_available => (true, "Person", "Knows", DataType::Int64),
        "knowledge.graph" | "knowledge.memory_graph" => (false, "Object", "Link", DataType::Utf8),
        _ => bail!("unknown graph {name}; see kb catalog"),
    };
    ensure!(
        pattern.source_label.eq_ignore_ascii_case(node)
            && pattern.target_label.eq_ignore_ascii_case(node)
            && pattern.edge.eq_ignore_ascii_case(edge),
        "{name} expects ({node})-[:{edge}]->({node})"
    );
    let aliases = [&pattern.source, &pattern.target]
        .into_iter()
        .chain(pattern.edge_alias.iter())
        .chain(pattern.path.iter().map(|(alias, _)| alias))
        .collect::<Vec<_>>();
    ensure!(
        aliases.iter().copied().collect::<HashSet<_>>().len() == aliases.len(),
        "graph variables must be distinct"
    );
    let mut source = None;
    let mut target = None;
    for (variable, property, argument) in pattern.keys {
        ensure!(
            property == "id",
            "graph WHERE may bind only endpoint id keys"
        );
        if let Argument::Column(alias, _) = &argument {
            ensure!(
                !aliases.contains(&alias),
                "graph locals cannot supply outer parameters"
            );
        }
        let slot = if variable == pattern.source {
            &mut source
        } else if variable == pattern.target {
            &mut target
        } else {
            bail!("unknown graph endpoint {variable}");
        };
        ensure!(
            slot.replace((argument, key_type.clone())).is_none(),
            "duplicate endpoint binding"
        );
    }
    let mut arguments = vec![source.context("GRAPH_TABLE requires a start endpoint id binding")?];
    arguments.extend(target);
    let two_keys = arguments.len() == 2;
    let depth = pattern.path.as_ref().map(|(_, depth)| *depth);
    let mut projections = vec![];
    let mut fields = vec![];
    let mut names = HashSet::new();
    for (projection, alias) in pattern.columns {
        ensure!(
            names.insert(alias.clone()),
            "duplicate graph output column {alias}"
        );
        let (native, kind) = match projection {
            Projection::Length(path)
                if pattern
                    .path
                    .as_ref()
                    .is_some_and(|(alias, _)| *alias == path) =>
            {
                ("length(e)".into(), DataType::Int64)
            }
            Projection::Length(_) => bail!("PATH_LENGTH requires the bound shortest path variable"),
            Projection::Property(variable, property) => {
                let endpoint = if variable == pattern.source {
                    Some("a")
                } else if variable == pattern.target {
                    Some("b")
                } else {
                    None
                };
                match (endpoint, property.as_str()) {
                    (Some(endpoint), "id") => (format!("{endpoint}.id"), key_type.clone()),
                    (Some(endpoint), "kind") if !fraud => {
                        (format!("{endpoint}.kind"), DataType::Utf8)
                    }
                    (None, "relation" | "evidence" | "method" | "confidence")
                        if !fraud
                            && depth.is_none()
                            && pattern.edge_alias.as_ref() == Some(&variable) =>
                    {
                        (
                            format!("e.{property}"),
                            if property == "confidence" {
                                DataType::Float64
                            } else {
                                DataType::Utf8
                            },
                        )
                    }
                    _ => bail!("unknown or unsupported graph property {variable}.{property}"),
                }
            }
        };
        projections.push(native);
        fields.push(Field::new(alias, kind, false));
    }
    let relationship = depth.map_or_else(
        || format!("[e:{edge}]"),
        |depth| format!("[e:{edge}* SHORTEST 1..{depth}]"),
    );
    let link = if pattern.reverse {
        format!("<-{relationship}-")
    } else {
        format!("-{relationship}->")
    };
    let pair = if two_keys {
        " AND b.id = request.target"
    } else {
        ""
    };
    let distinct = if depth.is_some() { "DISTINCT " } else { "" };
    // Keep endpoint identities in the native result so DISTINCT does not collapse projected ties across endpoints.
    let cypher = format!(
        "UNWIND $requests AS request MATCH (a:{node}){link}(b:{node}) WHERE a.id = request.source{pair} RETURN {distinct}request.request_id,a.id,b.id,{} LIMIT {}",
        projections.join(","),
        MAX_BATCH_OUTPUT + 1
    );
    let types = fields
        .iter()
        .map(|field| field.data_type().clone())
        .collect();
    Ok((
        BoundGraph {
            fraud,
            memory: name == "knowledge.memory_graph",
            cypher,
            projections,
            types,
            two_keys,
            depth,
            reverse: pattern.reverse,
        },
        arguments,
        Arc::new(Schema::new(fields)),
    ))
}

fn string(value: &ScalarValue) -> Result<&str> {
    match value {
        ScalarValue::Utf8(Some(s))
        | ScalarValue::Utf8View(Some(s))
        | ScalarValue::LargeUtf8(Some(s)) => Ok(s),
        _ => bail!("expected text parameter"),
    }
}

fn integer_value(value: &ScalarValue) -> Result<i64> {
    if let ScalarValue::Int64(Some(value)) = value {
        return Ok(*value);
    }
    bail!("expected Int64 parameter")
}

fn vector(value: &ScalarValue, dimensions: usize) -> Result<Vec<f32>> {
    let values = match value {
        ScalarValue::List(array) => array.value(0),
        ScalarValue::LargeList(array) => array.value(0),
        ScalarValue::FixedSizeList(array) => array.value(0),
        _ => bail!("expected vector array"),
    };
    ensure!(
        values.len() == dimensions,
        "vector dimension {}, expected {dimensions}",
        values.len()
    );
    let values = datafusion::arrow::compute::cast(values.as_ref(), &DataType::Float32)?;
    let values = values.as_primitive::<arrow_array::types::Float32Type>();
    ensure!(
        values.null_count() == 0 && values.values().iter().all(|v| v.is_finite()),
        "vector requires finite non-NULL elements"
    );
    Ok(values.values().to_vec())
}

pub(super) async fn vectors(
    resources: Arc<Resources>,
    requests: Rows,
    text: bool,
    k: usize,
) -> Result<GroupedRows> {
    if text && requests.len() == 1 && k <= 100 {
        let input = string(&requests[0][0])?;
        if input.len() <= 4096 {
            let key = (input.to_owned(), k);
            let slot = {
                let mut memo = resources
                    .vector_memo
                    .lock()
                    .map_err(|_| anyhow::anyhow!("vector memo unavailable"))?;
                if memo.len() < 64 {
                    Some(memo.entry(key).or_default().clone())
                } else {
                    memo.get(&key).cloned()
                }
            };
            if let Some(slot) = slot {
                return slot
                    .get_or_try_init(|| execute_vectors(resources, requests, text, k))
                    .await
                    .cloned();
            }
        }
    }
    execute_vectors(resources, requests, text, k).await
}

async fn execute_vectors(
    resources: Arc<Resources>,
    requests: Rows,
    text: bool,
    k: usize,
) -> Result<GroupedRows> {
    let view = resources.view().await?;
    let count = requests.len();
    let dimensions = view.model_snapshot.dimensions();
    let requests = if text {
        let prepare_started = Instant::now();
        let provider = resources
            .embedding
            .get_or_try_init(|| async {
                let model = view.model_snapshot.clone();
                tokio::task::spawn_blocking(move || {
                    crate::embedding::Provider::open(&model)
                        .map(|provider| Arc::new(std::sync::Mutex::new(provider)))
                })
                .await?
            })
            .await?
            .clone();
        resources.vector.embedding_prepare_us.fetch_add(
            prepare_started.elapsed().as_micros() as usize,
            Ordering::Relaxed,
        );
        let encode_started = Instant::now();
        let control = resources.control.clone();
        let vectors = tokio::task::spawn_blocking(move || -> Result<Vec<_>> {
            let mut provider = provider
                .lock()
                .map_err(|_| anyhow::anyhow!("local embedding worker failed"))?;
            requests
                .iter()
                .map(|args| {
                    control.remaining_ms()?;
                    let input = string(&args[0])?;
                    ensure!(
                        !input.trim().is_empty() && input.len() <= 4096,
                        "vector query text requires 1..4096 nonblank bytes"
                    );
                    provider.embed(input, true)
                })
                .collect()
        })
        .await??;
        resources.vector.embedding_encode_us.fetch_add(
            encode_started.elapsed().as_micros() as usize,
            Ordering::Relaxed,
        );
        vectors
    } else {
        requests
            .iter()
            .map(|args| vector(&args[0], dimensions))
            .collect::<Result<Vec<_>>>()?
    };
    if view.empty {
        return Ok(vec![vec![]; count]);
    }
    let mut grouped = vec![Vec::<(String, f32)>::new(); count];
    let table = resources
        .vector_table
        .get_or_try_init(|| async {
            let path = view
                .workspace
                .generation_dir(view.generation)
                .join("vectors");
            ensure!(path.is_dir(), "vector generation missing; run repair");
            let db = lancedb::connect(path.to_str().context("non-Unicode vector path")?)
                .execute()
                .await?;
            Ok::<_, anyhow::Error>(db.open_table("chunks").execute().await?)
        })
        .await?;
    let mut iter = requests.into_iter();
    let mut query = table
        .query()
        .limit(k)
        .nearest_to(iter.next().context("empty vector request batch")?)?
        .distance_type(lancedb::DistanceType::L2)
        .bypass_vector_index();
    for input in iter {
        query = query.add_query_vector(input)?;
    }
    resources.control.remaining_ms()?;
    resources
        .vector
        .native_calls
        .fetch_add(1, Ordering::Relaxed);
    resources
        .vector
        .native_keys
        .fetch_add(count, Ordering::Relaxed);
    let mut batches = query.execute().await?;
    while let Some(batch) = batches.try_next().await? {
        let ids = crate::engines::text_column(&batch, "object_id")?;
        let distances = batch
            .column_by_name("_distance")
            .and_then(|c| c.as_any().downcast_ref::<Float32Array>())
            .context("missing vector distances")?;
        let indexes = batch.column_by_name("query_index");
        ensure!(
            count == 1 || indexes.is_some(),
            "LanceDB did not associate vector results with their parameters"
        );
        for (row, id) in ids.into_iter().enumerate() {
            let index = match indexes {
                Some(values) => match ScalarValue::try_from_array(values, row)? {
                    ScalarValue::Int32(Some(index)) => usize::try_from(index)?,
                    _ => bail!("unexpected vector query index type"),
                },
                None => 0,
            };
            let distance = distances.value(row);
            ensure!(
                !distances.is_null(row) && distance.is_finite() && distance >= 0.0,
                "invalid vector distance"
            );
            grouped
                .get_mut(index)
                .context("LanceDB returned an invalid query index")?
                .push((id, distance));
        }
    }
    grouped
        .into_iter()
        .map(|mut group| {
            ensure!(
                group.len() <= k,
                "LanceDB returned more than {k} matches for one input"
            );
            group.sort_by(|(left, a), (right, b)| a.total_cmp(b).then_with(|| left.cmp(right)));
            Ok(group
                .into_iter()
                .enumerate()
                .map(|(rank, (id, distance))| {
                    vec![
                        ScalarValue::Utf8(Some(id)),
                        ScalarValue::Float32(Some(distance)),
                        ScalarValue::Int64(Some(rank as i64 + 1)),
                    ]
                })
                .collect())
        })
        .collect()
}

pub(super) async fn graph(
    resources: Arc<Resources>,
    graph: BoundGraph,
    requests: Rows,
) -> Result<GroupedRows> {
    let view = if graph.fraud || graph.memory {
        None
    } else {
        Some(resources.view().await?)
    };
    tokio::task::spawn_blocking(move || {
        // The database belongs to this query and snapshot. A separate
        // connection per task avoids sharing timeout or cursor state.
        let slot = if graph.fraud {
            0
        } else if graph.memory {
            1
        } else {
            2
        };
        let db = {
            let mut guard = resources.graph_handles[slot]
                .lock()
                .map_err(|_| anyhow::anyhow!("graph lock poisoned"))?;
            if guard.is_none() {
                let db = if graph.memory {
                    let dir = resources
                        .memory_graph
                        .get()
                        .context("memory graph is unavailable")?;
                    crate::engines::graph(&dir.path().join("memory.lbdb"), true)?
                } else if let Some(view) = &view {
                    crate::engines::graph(
                        &view
                            .workspace
                            .generation_dir(view.generation)
                            .join("graph.lbdb"),
                        true,
                    )?
                } else {
                    let path = resources
                        .fraud
                        .as_deref()
                        .context("a fraud dataset is required")?;
                    fraud::check_fixture(path)?;
                    fraud::open_graph(&path.join("social.lbdb"), true)?
                };
                *guard = Some(Arc::new(db));
            }
            guard.as_ref().context("missing graph handle")?.clone()
        };
        let conn = lbug::Connection::new(&db)?;
        conn.set_query_timeout(resources.control.remaining_ms()?);
        if graph.frontier() {
            return expand_frontier(&resources, &conn, &graph, requests);
        }
        let key_type = if graph.fraud {
            LogicalType::Int64
        } else {
            LogicalType::String
        };
        let mut fields = vec![
            ("request_id".into(), LogicalType::Int64),
            ("source".into(), key_type.clone()),
        ];
        if graph.two_keys {
            fields.push(("target".into(), key_type));
        }
        let mut grouped = vec![vec![]; requests.len()];
        let values = requests
            .iter()
            .enumerate()
            .map(|(index, args)| {
                let mut record = vec![("request_id".into(), Cypher::Int64(index as i64))];
                for (key, arg) in ["source", "target"].into_iter().zip(args) {
                    let value = if graph.fraud {
                        Cypher::Int64(integer_value(arg)?)
                    } else {
                        let key = string(arg)?;
                        ensure!(key.len() <= 4096, "graph key exceeds 4096 bytes");
                        Cypher::String(key.to_owned())
                    };
                    record.push((key.into(), value));
                }
                Ok(Cypher::Struct(record))
            })
            .collect::<Result<Vec<_>>>()?;
        let mut statement = conn.prepare(&graph.cypher)?;
        resources.graph.native_calls.fetch_add(1, Ordering::Relaxed);
        resources
            .graph
            .native_keys
            .fetch_add(requests.len(), Ordering::Relaxed);
        let rows = conn.execute(
            &mut statement,
            vec![(
                "requests",
                Cypher::List(LogicalType::Struct { fields }, values),
            )],
        )?;
        for (index, row) in rows.enumerate() {
            ensure!(
                index < MAX_BATCH_OUTPUT,
                "graph expansion exceeds {MAX_BATCH_OUTPUT} rows per batch"
            );
            let [Cypher::Int64(request), _, _, values @ ..] = row.as_slice() else {
                bail!("unexpected graph result shape");
            };
            ensure!(
                values.len() == graph.types.len(),
                "unexpected graph projection count"
            );
            let output = values
                .iter()
                .zip(&graph.types)
                .map(|(value, expected)| match (value, expected) {
                    (Cypher::Int64(value), DataType::Int64) => Ok(ScalarValue::Int64(Some(*value))),
                    (Cypher::String(value), DataType::Utf8) => {
                        Ok(ScalarValue::Utf8(Some(value.clone())))
                    }
                    (Cypher::Double(value), DataType::Float64) => {
                        Ok(ScalarValue::Float64(Some(*value)))
                    }
                    _ => bail!("unexpected graph result value type"),
                })
                .collect::<Result<Vec<_>>>()?;
            grouped
                .get_mut(usize::try_from(*request)?)
                .context("invalid graph request id")?
                .push(output);
        }
        Ok(grouped)
    })
    .await?
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(super) enum Table {
    Behavior,
    Objects,
    CurrentObjects,
    Messages,
}

impl Table {
    pub(super) fn name(self) -> &'static str {
        match self {
            Self::Behavior => "fraud.user_behavior",
            Self::Objects => "knowledge.objects",
            Self::CurrentObjects => "knowledge.current_objects",
            Self::Messages => "knowledge.messages",
        }
    }

    fn key(self) -> &'static str {
        match self {
            Self::Behavior => "user_id",
            Self::Objects | Self::CurrentObjects | Self::Messages => "object_id",
        }
    }

    fn schema(self) -> SchemaRef {
        let columns = match self {
            Self::Behavior => [
                "user_id",
                "failed_attempts",
                "foreign_spend",
                "behavior_score",
            ]
            .into_iter()
            .map(|name| Field::new(name, DataType::Int64, false))
            .collect::<Vec<_>>(),
            Self::Messages => super::im_table::fields(),
            Self::Objects | Self::CurrentObjects => vec![
                Field::new("object_id", DataType::Utf8, false),
                Field::new("kind", DataType::Utf8, false),
                Field::new("path", DataType::Utf8, false),
                Field::new("page", DataType::Int64, true),
                Field::new("file_version", DataType::Int64, false),
                Field::new("start_line", DataType::Int64, false),
                Field::new("end_line", DataType::Int64, false),
                Field::new("excerpt", DataType::Utf8, false),
                Field::new("source_id", DataType::Utf8, false),
                Field::new("file_id", DataType::Utf8, false),
                Field::new("message_id", DataType::Utf8, true),
                Field::new("file_modified_utc", DataType::Utf8, true),
                Field::new("filename", DataType::Utf8, false),
                Field::new("evidence_key", DataType::Utf8, true),
                Field::new("modality", DataType::Utf8, false),
                Field::new("location_json", DataType::Utf8, true),
                Field::new("start_offset", DataType::Int64, false),
                Field::new("end_offset", DataType::Int64, false),
            ],
        };
        Arc::new(Schema::new(columns))
    }

    fn from_scan(plan: &LogicalPlan) -> Option<Self> {
        let qualified = match plan {
            LogicalPlan::TableScan(scan) => &scan.table_name,
            LogicalPlan::SubqueryAlias(alias) => return Self::from_scan(&alias.input),
            _ => return None,
        };
        match (qualified.schema(), qualified.table()) {
            (Some("fraud"), "user_behavior") => Some(Self::Behavior),
            (Some("knowledge"), "objects") => Some(Self::Objects),
            (Some("knowledge"), "current_objects") => Some(Self::CurrentObjects),
            (Some("knowledge"), "messages") => Some(Self::Messages),
            _ => None,
        }
    }
}

pub(super) fn lookup_join(join: &Join) -> Option<Apply> {
    if !matches!(join.join_type, JoinType::Left | JoinType::Inner) {
        return None;
    }
    let table = Table::from_scan(&join.right)?;
    let (left, right) = match (&join.on[..], &join.filter) {
        ([(Expr::Column(left), Expr::Column(right))], None) => (left, right),
        ([], Some(Expr::BinaryExpr(binary))) if binary.op == Operator::Eq => {
            let (Expr::Column(left), Expr::Column(right)) = (&*binary.left, &*binary.right) else {
                return None;
            };
            (left, right)
        }
        _ => return None,
    };
    let (left, right) =
        if join.left.schema().has_column(left) && join.right.schema().has_column(right) {
            (left, right)
        } else if join.left.schema().has_column(right) && join.right.schema().has_column(left) {
            (right, left)
        } else {
            return None;
        };
    let left_type = join
        .left
        .schema()
        .field(join.left.schema().index_of_column(left).ok()?)
        .data_type();
    if right.name != table.key() || !compatible(left_type, table.schema().field(0).data_type()) {
        return None;
    }
    Some(Apply {
        left: join.left.clone(),
        operation: Operation::Lookup(table),
        bindings: vec![Binding::Column(left.clone())],
        schema: join.schema.clone(),
        outer: join.join_type == JoinType::Left,
    })
}

fn behavior_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<Vec<ScalarValue>> {
    (0..4)
        .map(|index| {
            row.get::<_, i64>(index)
                .map(|value| ScalarValue::Int64(Some(value)))
        })
        .collect()
}

fn object_row(object: crate::model::Object) -> Vec<ScalarValue> {
    let anchor = crate::preparation::units::keys(&object).into_iter().next();
    let modality = crate::preparation::units::modality(&object);
    let source = object.source;
    let filename = std::path::Path::new(&source.path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or_default()
        .to_owned();
    vec![
        ScalarValue::Utf8(Some(object.id)),
        ScalarValue::Utf8(Some(object.kind)),
        ScalarValue::Utf8(Some(source.path)),
        ScalarValue::Int64(source.page.map(|page| page as i64)),
        ScalarValue::Int64(Some(source.version)),
        ScalarValue::Int64(Some(source.start_line as i64)),
        ScalarValue::Int64(Some(source.end_line as i64)),
        ScalarValue::Utf8(Some(object.text.chars().take(600).collect())),
        ScalarValue::Utf8(Some(source.source_id)),
        ScalarValue::Utf8(Some(source.file_id)),
        ScalarValue::Utf8(source.message_id),
        ScalarValue::Utf8(source.file_modified_utc),
        ScalarValue::Utf8(Some(filename)),
        ScalarValue::Utf8(anchor),
        ScalarValue::Utf8(Some(modality.into())),
        ScalarValue::Utf8(
            source
                .visual
                .as_ref()
                .and_then(|v| serde_json::to_string(v).ok()),
        ),
        ScalarValue::Int64(Some(source.start_offset as i64)),
        ScalarValue::Int64(Some(source.end_offset as i64)),
    ]
}

const LOOKUP_CACHE_ROWS: usize = 4096;
type LookupKey = (Table, ScalarValue);

#[derive(Default)]
pub(super) struct LookupCache {
    rows: HashMap<LookupKey, Rows>,
    order: VecDeque<LookupKey>,
}

impl LookupCache {
    fn insert(&mut self, key: LookupKey, rows: Rows) {
        if self.order.len() == LOOKUP_CACHE_ROWS
            && let Some(old) = self.order.pop_front()
        {
            self.rows.remove(&old);
        }
        self.order.push_back(key.clone());
        self.rows.insert(key, rows);
    }
}

pub(super) async fn lookup(
    resources: Arc<Resources>,
    table: Table,
    requests: Rows,
) -> Result<GroupedRows> {
    let view = if table != Table::Behavior {
        Some(resources.view().await?)
    } else {
        None
    };
    tokio::task::spawn_blocking(move || -> Result<GroupedRows> {
        resources.control.remaining_ms()?;
        let keys = requests
            .into_iter()
            .map(|args| {
                let key = match table {
                    Table::Behavior => ScalarValue::Int64(Some(integer_value(&args[0])?)),
                    Table::Objects | Table::CurrentObjects | Table::Messages => {
                        ScalarValue::Utf8(Some(string(&args[0])?.to_owned()))
                    }
                };
                Ok((table, key))
            })
            .collect::<Result<Vec<_>>>()?;
        let mut cache = resources
            .lookup_cache
            .lock()
            .map_err(|_| anyhow::anyhow!("SQLite lookup cache unavailable"))?;
        let mut output = vec![vec![]; keys.len()];
        let mut missing = vec![];
        for (position, key) in keys.into_iter().enumerate() {
            if let Some(rows) = cache.rows.get(&key) {
                output[position] = rows.clone();
            } else {
                missing.push((position, key));
            }
        }
        if missing.is_empty() {
            return Ok(output);
        }
        resources
            .lookup
            .native_calls
            .fetch_add(1, Ordering::Relaxed);
        resources
            .lookup
            .native_keys
            .fetch_add(missing.len(), Ordering::Relaxed);
        let mut found = read_keys(
            &resources,
            table,
            view.as_deref(),
            missing.iter().map(|(_, (_, key))| key),
        )?;
        for (position, key) in missing {
            let rows = found.remove(&key.1).into_iter().collect::<Rows>();
            output[position] = rows.clone();
            cache.insert(key, rows);
        }
        Ok(output)
    })
    .await?
}

fn read_keys<'a>(
    resources: &Resources,
    table: Table,
    view: Option<&SearchView>,
    keys: impl Iterator<Item = &'a ScalarValue>,
) -> Result<HashMap<ScalarValue, Vec<ScalarValue>>> {
    if let Some(view) = view {
        let keys = keys
            .map(|key| string(key).map(str::to_owned))
            .collect::<Result<BTreeSet<_>>>()?;
        return Ok(visible_objects(
            resources,
            table,
            view,
            view.workspace.lookup(view.generation, &keys)?,
        )?
        .into_iter()
        .map(|o| {
            if table == Table::Messages {
                super::im_table::row(o)
            } else {
                object_row(o)
            }
        })
        .map(|row| (row[0].clone(), row))
        .collect());
    }
    let ids = keys.map(integer_value).collect::<Result<Vec<_>>>()?;
    let conn = fraud::open_sqlite(
        resources
            .fraud
            .as_deref()
            .context("fraud dataset required")?,
        &resources.control,
    )?;
    let mut statement = conn.prepare("SELECT b.user_id,b.failed_attempts,b.foreign_spend,b.behavior_score FROM json_each(?1) e JOIN user_behavior b ON b.user_id=e.value")?;
    Ok(statement
        .query_map([serde_json::to_string(&ids)?], behavior_row)?
        .map(|row| row.map(|row| (row[0].clone(), row)))
        .collect::<rusqlite::Result<HashMap<_, _>>>()?)
}

pub(super) fn row_batch(schema: &SchemaRef, rows: &Rows) -> Result<RecordBatch> {
    if rows.is_empty() {
        return Ok(RecordBatch::new_empty(schema.clone()));
    }
    let arrays = (0..schema.fields().len())
        .map(|index| ScalarValue::iter_to_array(rows.iter().map(|row| row[index].clone())))
        .collect::<DfResult<Vec<_>>>()?;
    Ok(RecordBatch::try_new(schema.clone(), arrays)?)
}

fn table_plan(resources: Arc<Resources>, table: Table) -> Arc<Stage> {
    let schema = table.schema();
    Stage::new(
        "SqliteRelationScanExec",
        format!("{}, keyset scan", table.name()),
        schema.clone(),
        None,
        move |_| {
            let state = (resources.clone(), schema.clone(), None::<ScalarValue>);
            let output = stream::try_unfold(state, move |(resources, schema, cursor)| async move {
                let start = Instant::now();
                let next_resources = resources.clone();
                let view = if table != Table::Behavior {
                    Some(resources.view().await.map_err(external)?)
                } else {
                    None
                };
                let rows = tokio::task::spawn_blocking(move || -> Result<Rows> {
                resources.control.remaining_ms()?;
                resources.relation_stats.record_request();
                if let Some(view) = view {
                    let mut after = cursor.as_ref().map(string).transpose()?.unwrap_or("").to_owned();
                    loop {
                        resources.control.remaining_ms()?;
                        let page = view.workspace.objects_page(view.generation,&after,256)?;
                        let Some(last)=page.last() else { return Ok(vec![]); };
                        after=last.id.clone();
                        let valid=visible_objects(&resources,table,&view,page)?;
                        if !valid.is_empty() { return Ok(valid.into_iter().map(|o| if table == Table::Messages {super::im_table::row(o)} else {object_row(o)}).collect()); }
                    }
                }
                let after = cursor.as_ref().map(integer_value).transpose()?.unwrap_or(0);
                let conn = fraud::open_sqlite(resources.fraud.as_deref().context("fraud dataset required")?, &resources.control)?;
                let mut stmt = conn.prepare("SELECT user_id,failed_attempts,foreign_spend,behavior_score FROM user_behavior WHERE user_id>?1 ORDER BY user_id LIMIT ?2")?;
                Ok(stmt.query_map(params![after, 256], behavior_row)?.collect::<rusqlite::Result<_>>()?)
            }).await.map_err(external)?.map_err(external)?;
                let Some(last) = rows.last() else {
                    next_resources
                        .relation_stats
                        .record_elapsed(start.elapsed().as_micros() as usize);
                    return Ok(None);
                };
                let cursor = last[0].clone();
                let batch = row_batch(&schema, &rows).map_err(external)?;
                next_resources.relation_stats.record_batch(&batch);
                next_resources
                    .relation_stats
                    .record_elapsed(start.elapsed().as_micros() as usize);
                Ok(Some((batch, (next_resources, schema, Some(cursor)))))
            });
            Box::pin(RecordBatchStreamAdapter::new(schema.clone(), output))
        },
    )
}

fn visible_objects(
    resources: &Resources,
    table: Table,
    view: &SearchView,
    objects: Vec<crate::model::Object>,
) -> Result<Vec<crate::model::Object>> {
    let mut objects = objects;
    if table == Table::Messages {
        objects.retain(|o| o.message.is_some());
    }
    if !matches!(table, Table::CurrentObjects | Table::Messages) && !resources.verify_objects {
        return Ok(objects);
    }
    let roots = view.workspace.roots()?;
    let mut verified = resources
        .verified_files
        .lock()
        .map_err(|_| anyhow::anyhow!("citation verification cache unavailable"))?;
    let mut valid = Vec::new();
    for mut object in objects {
        resources.control.remaining_ms()?;
        let source = &object.source;
        if let Some(root) = roots.get(&source.source_id) {
            let ok = *verified
                .entry(source.file_id.clone())
                .or_insert_with(|| view.workspace.verify_source(source, root).is_ok());
            if ok {
                if resources.remote {
                    object.source.path = crate::workspace::logical_path(source, root)?;
                }
                valid.push(object);
            }
        }
    }
    Ok(valid)
}

pub(super) fn register(ctx: &SessionContext, resources: Arc<Resources>) -> Result<()> {
    let catalog = ctx
        .catalog("datafusion")
        .context("default SQL catalog unavailable")?;
    for (name, table) in [
        ("knowledge", Table::Objects),
        ("knowledge", Table::CurrentObjects),
        ("knowledge", Table::Messages),
        ("fraud", Table::Behavior),
    ] {
        if table == Table::Behavior && resources.fraud.is_none() {
            continue;
        }
        if catalog.schema(name).is_none() {
            catalog.register_schema(name, Arc::new(MemorySchemaProvider::new()))?;
        }
        ctx.register_table(
            TableReference::partial(
                name,
                table.name().split_once('.').expect("qualified table").1,
            ),
            Arc::new(Provider(table_plan(resources.clone(), table))),
        )?;
    }
    super::fact_tables::register(ctx, resources)
}

pub(super) fn is_registered_table(name: &TableReference) -> bool {
    matches!(
        (name.schema(), name.table()),
        (
            Some("knowledge"),
            "objects" | "current_objects" | "messages" | "entities" | "relations"
        ) | (Some("fraud"), "user_behavior")
    )
}

pub(super) fn catalog(fraud: bool) -> Value {
    let mut tables = [Table::Objects, Table::CurrentObjects, Table::Messages, Table::Behavior].into_iter().filter(|table| fraud || *table != Table::Behavior).map(|table| {
        let columns = table.schema().fields().iter().map(|field| json!({"name":field.name(), "type":field.data_type().to_string(), "nullable":field.is_nullable()})).collect::<Vec<_>>();
        json!({"name": table.name(), "primary_key": table.key(), "columns": columns, "engine":"SQLite"})
    }).collect::<Vec<_>>();
    tables.extend(super::fact_tables::catalog());
    let mut indexes = vec![
        json!({"name":"knowledge.chunks","key":"object_id","columns":["object_id:Utf8","distance:Float32","rank:Int64"],"metric":"L2","engine":"LanceDB","join":"knowledge.objects.object_id"}),
    ];
    let mut graphs = vec![
        json!({"name":"knowledge.graph","node":"Object","key":"id:Utf8","node_properties":["id:Utf8","kind:Utf8"],"edge":"Link(Object -> Object)","edge_properties":["relation:Utf8","evidence:Utf8","method:Utf8","confidence:Float64"],"join":"Object.id = knowledge.objects.object_id","engine":"LadybugDB"}),
    ];
    if fraud {
        indexes.push(json!({"name":"fraud.support_cases","key":"case_object_id","columns":["case_object_id:Utf8","distance:Float32","rank:Int64"],"scope":"configured vector workspace; use a dedicated synthetic support-index workdir","join":"case_object_id = knowledge.objects.object_id"}));
        graphs.push(json!({"name":"fraud.social","node":"Person","key":"id:Int64","edge":"Knows(Person -> Person)","join":"Person.id = fraud.user_behavior.user_id","engine":"LadybugDB"}));
    }
    json!({"dialect":crate::unified::SQL_DIALECT_VERSION, "tables":tables, "vector_indexes":indexes, "graphs":graphs,
        "limits":{"top_k":100,"graph_hops":8,"graph_pattern":"single directed edge or bounded ANY SHORTEST","statements":"read-only","lookup":"JOIN on registered primary key"},
        "vector_space":"current published model of the configured knowledge workspace"})
}

// One batched expansion per distance. A vertex is fetched once per batch,
// but its shortest distance and reachability are tracked per input ordinal.
fn expand_frontier(
    resources: &Resources,
    conn: &lbug::Connection<'_>,
    g: &BoundGraph,
    requests: Rows,
) -> Result<GroupedRows> {
    let (node, edge, kind) = if g.fraud {
        ("Person", "Knows", LogicalType::Int64)
    } else {
        ("Object", "Link", LogicalType::String)
    };
    let arc = if g.reverse {
        format!("<-[:{edge}]-")
    } else {
        format!("-[:{edge}]->")
    };
    let sql = format!(
        "UNWIND $ids AS id MATCH (a:{node} {{id:id}}){arc}(b:{node}) RETURN a.id,b.id LIMIT {}",
        MAX_BATCH_OUTPUT + 1
    );
    let mut stmt = conn.prepare(&sql)?;
    let mut values = vec![];
    let mut index = HashMap::new();
    let mut adjacency: HashMap<usize, Vec<usize>> = HashMap::new();
    let mut seen = HashSet::new();
    let mut layer = vec![];
    let mut output = vec![vec![]; requests.len()];
    let mut budget = 0usize;
    for (i, row) in requests.iter().enumerate() {
        let id = if g.fraud {
            ScalarValue::Int64(Some(integer_value(&row[0])?))
        } else {
            let s = string(&row[0])?;
            ensure!(s.len() <= 4096, "graph key exceeds 4096 bytes");
            ScalarValue::Utf8(Some(s.into()))
        };
        let n = *index.entry(id.clone()).or_insert_with(|| {
            values.push(id);
            values.len() - 1
        });
        seen.insert((i, n));
        layer.push((i, n));
    }
    for depth in 1..=g.depth.context("missing traversal depth")? {
        if layer.is_empty() {
            break;
        }
        let mut ids = vec![];
        for &(_, v) in &layer {
            if adjacency.contains_key(&v) {
                continue;
            }
            adjacency.insert(v, vec![]);
            ids.push(if g.fraud {
                Cypher::Int64(integer_value(&values[v])?)
            } else {
                Cypher::String(string(&values[v])?.into())
            });
        }
        for chunk in ids.chunks(2048) {
            conn.set_query_timeout(resources.control.remaining_ms()?);
            resources.graph.native_calls.fetch_add(1, Ordering::Relaxed);
            resources
                .graph
                .native_keys
                .fetch_add(chunk.len(), Ordering::Relaxed);
            let rows = conn.execute(
                &mut stmt,
                vec![("ids", Cypher::List(kind.clone(), chunk.to_vec()))],
            )?;
            for row in rows {
                budget += 1;
                ensure!(budget <= MAX_BATCH_OUTPUT, "graph edge budget exceeded");
                let key = |v: &Cypher| -> Result<ScalarValue> {
                    Ok(match v {
                        Cypher::Int64(k) => ScalarValue::Int64(Some(*k)),
                        Cypher::String(k) if k.len() <= 4096 => ScalarValue::Utf8(Some(k.clone())),
                        _ => bail!("invalid endpoint id"),
                    })
                };
                let [a, b] = row.as_slice() else {
                    bail!("unexpected frontier result")
                };
                let src = index.get(&key(a)?).copied().context("unexpected source")?;
                let dst = key(b)?;
                let target = *index.entry(dst.clone()).or_insert_with(|| {
                    values.push(dst);
                    values.len() - 1
                });
                adjacency
                    .get_mut(&src)
                    .context("unexpected graph source")?
                    .push(target);
            }
        }
        let mut next = vec![];
        for (request, src) in layer {
            resources.control.remaining_ms()?;
            for &dst in &adjacency[&src] {
                if !seen.insert((request, dst)) {
                    continue;
                }
                ensure!(
                    seen.len() <= MAX_BATCH_OUTPUT + requests.len(),
                    "graph pair budget exceeded"
                );
                let record = g
                    .projections
                    .iter()
                    .map(|p| match p.as_str() {
                        "a.id" => requests[request][0].clone(),
                        "b.id" => values[dst].clone(),
                        _ => ScalarValue::Int64(Some(depth as i64)),
                    })
                    .collect();
                output[request].push(record);
                next.push((request, dst));
            }
        }
        layer = next;
    }
    Ok(output)
}
