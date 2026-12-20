//! Binds specialty relations to the same logical and physical plan as SQL.
mod adapters;
mod cost;
pub(super) use cost::ApplyCost;
mod fact_tables;
mod im_table;
pub(super) mod relational;

use std::{
    collections::{BTreeMap, HashMap},
    path::PathBuf,
    sync::atomic::AtomicUsize,
};

use anyhow::Context;
use arrow_array::UInt32Array;
use arrow_schema::{DataType, Field, Schema};
use datafusion::{
    common::{Column as LogicalColumn, DFSchema, DFSchemaRef, tree_node::Transformed},
    dataframe::DataFrame,
    datasource::MemTable,
    execution::{SessionState, SessionStateBuilder, context::QueryPlanner},
    logical_expr::{
        EmptyRelation, Extension, JoinType, LogicalPlan, UserDefinedLogicalNode,
        UserDefinedLogicalNodeCore,
    },
    physical_plan::coalesce_partitions::CoalescePartitionsExec,
    physical_plan::metrics::{Count, ExecutionPlanMetricsSet, MetricBuilder},
    physical_planner::{DefaultPhysicalPlanner, ExtensionPlanner, PhysicalPlanner},
};
use futures::{StreamExt, stream};
use serde_json::{Value, json};

use super::{
    dialect::{self, Argument, Clause, Relation},
    *,
};
use crate::SearchView;

pub(super) const BATCH_ROWS: usize = 32;
const MAX_BATCH_OUTPUT: usize = 100_000;

#[derive(Debug, Default)]
struct Counter {
    peak_input_rows: AtomicUsize,
    output_arrow_bytes: AtomicUsize,
    embedding_prepare_us: AtomicUsize,
    embedding_encode_us: AtomicUsize,
    batches: AtomicUsize,
    input_rows: AtomicUsize,
    parameter_sets: AtomicUsize,
    native_calls: AtomicUsize,
    native_keys: AtomicUsize,
    peak_output_rows: AtomicUsize,
}

#[derive(Debug, Default, Serialize)]
struct StageStats {
    peak_input_rows: usize,
    output_arrow_bytes: usize,
    embedding_prepare_us: usize,
    embedding_encode_us: usize,
    batches: usize,
    input_rows: usize,
    parameter_sets: usize,
    native_calls: usize,
    native_keys: usize,
    peak_output_rows: usize,
}

impl Counter {
    fn snapshot(&self) -> StageStats {
        let load = |value: &AtomicUsize| value.load(Ordering::Relaxed);
        StageStats {
            peak_input_rows: load(&self.peak_input_rows),
            output_arrow_bytes: load(&self.output_arrow_bytes),
            embedding_prepare_us: load(&self.embedding_prepare_us),
            embedding_encode_us: load(&self.embedding_encode_us),
            batches: load(&self.batches),
            input_rows: load(&self.input_rows),
            parameter_sets: load(&self.parameter_sets),
            native_calls: load(&self.native_calls),
            native_keys: load(&self.native_keys),
            peak_output_rows: load(&self.peak_output_rows),
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Stats {
    apply_strategy: ApplyStrategy,
    vector: StageStats,
    graph: StageStats,
    lookup: StageStats,
    relational: relational::RelationStats,
}

impl Stats {
    pub(super) fn boundary_us(&self) -> u64 {
        (self.relational.boundary_elapsed_ms * 1000.0) as u64
    }
}

pub(super) struct Resources {
    strategy: ApplyStrategy,
    data: PathBuf,
    verify_objects: bool,
    remote: bool,
    verified_files: std::sync::Mutex<std::collections::HashMap<String, bool>>,
    fraud: Option<PathBuf>,
    degree: Option<Value>,
    control: Control,
    view: tokio::sync::OnceCell<Arc<SearchView>>,
    graph_handles: [std::sync::Mutex<Option<Arc<lbug::Database>>>; 3],
    memory_graph: std::sync::OnceLock<tempfile::TempDir>,
    facts: tokio::sync::OnceCell<Arc<crate::facts::PublishedFacts>>,
    embedding: tokio::sync::OnceCell<Arc<std::sync::Mutex<crate::embedding::Provider>>>,
    // Same-snapshot CTEs can be inlined into several concurrent branches.
    pub(super) vector_memo: std::sync::Mutex<
        std::collections::HashMap<(String, usize), Arc<tokio::sync::OnceCell<GroupedRows>>>,
    >,
    vector_table: tokio::sync::OnceCell<lancedb::Table>,
    vector: Counter,
    graph: Counter,
    lookup: Counter,
    lookup_cache: std::sync::Mutex<adapters::LookupCache>,
    pub(super) registry: Arc<relational::Registry>,
    relation_stats: Arc<relational::Counters>,
    pub(super) explore: bool,
    pushdown: bool,
}

impl Resources {
    pub(super) fn new(
        data: &Path,
        fraud: Option<&Path>,
        control: Control,
        verify_objects: bool,
    ) -> Result<Arc<Self>> {
        Self::scoped(data, fraud, control, verify_objects, false)
    }
    pub(super) fn scoped(
        data: &Path,
        fraud: Option<&Path>,
        control: Control,
        verify_objects: bool,
        remote: bool,
    ) -> Result<Arc<Self>> {
        Ok(Arc::new(Self {
            remote,
            strategy: match std::env::var("KB_SQL_APPLY_STRATEGY").as_deref() {
                Ok("scalar") => ApplyStrategy::Scalar,
                Ok("materialized") => ApplyStrategy::Materialized,
                Ok("batched") | Err(_) => ApplyStrategy::Batched,
                Ok(_) => anyhow::bail!("unknown KB_SQL_APPLY_STRATEGY"),
            },
            data: data.into(),
            verify_objects,
            verified_files: Default::default(),
            fraud: fraud.map(Path::to_path_buf),
            degree: fraud.and_then(|root| {
                let path = root.join("degree.json");
                let meta = path.symlink_metadata().ok()?;
                if !meta.is_file() || meta.len() > 2048 {
                    return None;
                }
                serde_json::from_slice(&std::fs::read(path).ok()?).ok()
            }),
            control,
            view: Default::default(),
            graph_handles: Default::default(),
            memory_graph: Default::default(),
            facts: Default::default(),
            embedding: Default::default(),
            vector_memo: Default::default(),
            vector_table: Default::default(),
            vector: Default::default(),
            graph: Default::default(),
            lookup: Default::default(),
            lookup_cache: Default::default(),
            registry: if remote {
                Arc::default()
            } else {
                relational::Registry::load(fraud)?
            },
            relation_stats: Default::default(),
            explore: true,
            pushdown: std::env::var("KB_SQL_PUSHDOWN").as_deref() != Ok("off"),
        }))
    }

    async fn view(&self) -> Result<Arc<SearchView>> {
        self.control.remaining_ms()?;
        Ok(self
            .view
            .get_or_try_init(|| async { SearchView::open(&self.data).await.map(Arc::new) })
            .await?
            .clone())
    }

    pub(super) fn stats(&self) -> Stats {
        Stats {
            apply_strategy: self.strategy,
            vector: self.vector.snapshot(),
            graph: self.graph.snapshot(),
            lookup: self.lookup.snapshot(),
            relational: self.relation_stats.report(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum ApplyStrategy {
    Batched,
    Scalar,
    Materialized,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
enum Operation {
    Vector {
        support_cases: bool,
        text: bool,
        k: usize,
    },
    Graph(adapters::BoundGraph),
    Lookup(adapters::Table),
}

impl Operation {
    fn operator(&self) -> &'static str {
        match self {
            Self::Vector { .. } => "VectorApplyExec",
            Self::Graph(_) => "GraphApplyExec",
            Self::Lookup(_) => "SqliteApplyExec",
        }
    }

    fn counter<'a>(&self, resources: &'a Resources) -> &'a Counter {
        match self {
            Self::Vector { .. } => &resources.vector,
            Self::Graph(_) => &resources.graph,
            Self::Lookup(_) => &resources.lookup,
        }
    }
}

#[derive(Clone)]
struct ExtensionRelation {
    operation: Operation,
    arguments: Vec<(Argument, DataType)>,
    schema: SchemaRef,
    lateral: bool,
}

fn resolve(relation: Relation, resources: &Resources) -> Result<ExtensionRelation> {
    let (operation, arguments, schema) = match relation.clause {
        Clause::Vector {
            index,
            text,
            input,
            k,
        } => {
            let support_cases = match index.as_str() {
                "knowledge.chunks" => false,
                "fraud.support_cases" if resources.fraud.is_some() => true,
                other => bail!("unknown vector index {other}; see kb catalog"),
            };
            let expected = if text { DataType::Utf8 } else { vector_type() };
            let id = if support_cases {
                "case_object_id"
            } else {
                "object_id"
            };
            (
                Operation::Vector {
                    support_cases,
                    text,
                    k,
                },
                vec![(input, expected)],
                Arc::new(Schema::new(vec![
                    Field::new(id, DataType::Utf8, false),
                    Field::new("distance", DataType::Float32, false),
                    Field::new("rank", DataType::Int64, false),
                ])),
            )
        }
        Clause::Graph { name, pattern } => {
            let (graph, arguments, schema) =
                adapters::bind_graph(&name, pattern, resources.fraud.is_some())?;
            (Operation::Graph(graph), arguments, schema)
        }
    };
    Ok(ExtensionRelation {
        operation,
        arguments,
        schema,
        lateral: relation.lateral,
    })
}

fn vector_type() -> DataType {
    DataType::List(Arc::new(Field::new_list_field(DataType::Float32, true)))
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
enum Binding {
    Column(LogicalColumn),
    Value(ScalarValue),
}

fn compatible(actual: &DataType, expected: &DataType) -> bool {
    if actual == expected || actual == &DataType::Null {
        return true;
    }
    match expected {
        DataType::Utf8 => matches!(actual, DataType::Utf8View | DataType::LargeUtf8),
        DataType::List(_) => match actual {
            DataType::List(field)
            | DataType::LargeList(field)
            | DataType::FixedSizeList(field, _) => matches!(
                field.data_type(),
                DataType::Float32 | DataType::Float64 | DataType::Int64 | DataType::Int32
            ),
            _ => false,
        },
        _ => false,
    }
}

fn json_scalar(value: &Value) -> Result<ScalarValue> {
    Ok(match value {
        Value::Null => ScalarValue::Null,
        Value::String(s) => ScalarValue::Utf8(Some(s.clone())),
        Value::Bool(b) => ScalarValue::Boolean(Some(*b)),
        Value::Number(n) if n.is_i64() => ScalarValue::Int64(n.as_i64()),
        Value::Number(n) => ScalarValue::Float64(n.as_f64()),
        Value::Array(elements) => {
            ensure!(
                (1..=4096).contains(&elements.len()),
                "vector must have 1..4096 elements"
            );
            let elements = elements
                .iter()
                .map(|element| {
                    let value = element
                        .as_f64()
                        .context("vector elements must be numbers")?
                        as f32;
                    ensure!(value.is_finite(), "vector elements must be finite");
                    Ok(ScalarValue::Float32(Some(value)))
                })
                .collect::<Result<Vec<_>>>()?;
            ScalarValue::List(ScalarValue::new_list_nullable(
                &elements,
                &DataType::Float32,
            ))
        }
        _ => bail!("unsupported SQL parameter type"),
    })
}

fn bind(
    arguments: &[(Argument, DataType)],
    left: &DFSchema,
    lateral: bool,
    params: &[Value],
) -> Result<Vec<Binding>> {
    arguments
        .iter()
        .map(|(argument, expected)| {
            let value = match argument {
                Argument::Column(alias, field) => {
                    ensure!(
                        lateral,
                        "column {alias}.{field} requires an explicit LATERAL join"
                    );
                    let column = LogicalColumn::new(Some(alias.clone()), field);
                    let field = left.field(left.index_of_column(&column).with_context(|| {
                        format!("{column} is not visible on the left of LATERAL")
                    })?);
                    ensure!(
                        compatible(field.data_type(), expected),
                        "{column} has type {}, expected {expected}",
                        field.data_type()
                    );
                    return Ok(Binding::Column(column));
                }
                Argument::Text(value) => ScalarValue::Utf8(Some(value.clone())),
                Argument::Integer(value) => ScalarValue::Int64(Some(*value)),
                Argument::Vector(bits) => {
                    let values = bits
                        .iter()
                        .map(|bit| ScalarValue::Float32(Some(f32::from_bits(*bit))))
                        .collect::<Vec<_>>();
                    ScalarValue::List(ScalarValue::new_list_nullable(&values, &DataType::Float32))
                }
                Argument::Parameter(index) => json_scalar(
                    params
                        .get(*index)
                        .with_context(|| format!("missing SQL parameter ${}", index + 1))?,
                )?,
                Argument::Null => ScalarValue::Null,
            };
            ensure!(
                compatible(&value.data_type(), expected),
                "parameter has type {}, expected {expected}",
                value.data_type()
            );
            Ok(Binding::Value(value))
        })
        .collect()
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
struct Apply {
    left: Arc<LogicalPlan>,
    operation: Operation,
    bindings: Vec<Binding>,
    schema: DFSchemaRef,
    outer: bool,
}

impl PartialOrd for Apply {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        (self == other).then_some(std::cmp::Ordering::Equal)
    }
}

impl Apply {
    fn into_plan(self) -> LogicalPlan {
        LogicalPlan::Extension(Extension {
            node: Arc::new(self),
        })
    }

    fn detail(&self) -> String {
        let params = self
            .bindings
            .iter()
            .map(|binding| match binding {
                Binding::Column(column) => column.to_string(),
                Binding::Value(value) => format!("constant {}", value.data_type()),
            })
            .collect::<Vec<_>>()
            .join(", ");
        let operation = match &self.operation {
            Operation::Vector {
                support_cases,
                text,
                k,
            } => format!(
                "index={}, mode={}, top_k={k}",
                if *support_cases {
                    "fraud.support_cases"
                } else {
                    "knowledge.chunks"
                },
                if *text { "text" } else { "vector" }
            ),
            Operation::Graph(graph) => graph.detail(),
            Operation::Lookup(table) => {
                format!("table={}, primary key lookup", table.name())
            }
        };
        format!(
            "{operation}, inputs=[{params}], mode={}",
            if self.outer { "left" } else { "cross" }
        )
    }
}

impl UserDefinedLogicalNodeCore for Apply {
    fn name(&self) -> &str {
        "MultimodalApply"
    }
    fn inputs(&self) -> Vec<&LogicalPlan> {
        vec![&self.left]
    }
    fn schema(&self) -> &DFSchemaRef {
        &self.schema
    }
    fn expressions(&self) -> Vec<Expr> {
        vec![]
    }
    fn fmt_for_explain(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "MultimodalApply: {}", self.detail())
    }
    fn with_exprs_and_inputs(
        &self,
        exprs: Vec<Expr>,
        mut inputs: Vec<LogicalPlan>,
    ) -> DfResult<Self> {
        if !exprs.is_empty() || inputs.len() != 1 {
            return Err(plan_error("invalid multimodal Apply inputs"));
        }
        let left = inputs.pop().expect("one input checked");
        // DISTINCT may be rewritten into an aggregate with different
        // functional dependencies. Parameter slots depend on the full
        // ordered, qualified Arrow fields, not on optimizer annotations.
        if !left.schema().iter().eq(self.left.schema().iter()) {
            return Err(plan_error("multimodal Apply left schema changed"));
        }
        Ok(Self {
            left: Arc::new(left),
            ..self.clone()
        })
    }
}

fn extension_name(plan: &LogicalPlan) -> Option<&str> {
    match plan {
        LogicalPlan::TableScan(scan) => Some(scan.table_name.table()),
        LogicalPlan::SubqueryAlias(alias)
            if matches!(alias.input.as_ref(), LogicalPlan::TableScan(_)) =>
        {
            extension_name(&alias.input)
        }
        _ => None,
    }
}

fn lower(
    plan: LogicalPlan,
    relations: &BTreeMap<String, ExtensionRelation>,
    params: &[Value],
    pushdown: bool,
) -> Result<LogicalPlan> {
    Ok(plan
        .transform_down_with_subqueries(|plan| {
            if let LogicalPlan::Join(join) = &plan {
                if let Some(relation) = extension_name(&join.right)
                    .and_then(|name| relations.get(name))
                    .filter(|relation| relation.lateral)
                {
                    if !matches!(join.join_type, JoinType::Inner | JoinType::Left)
                        || !join.on.is_empty()
                        || !join.filter.as_ref().is_none_or(|filter| {
                            matches!(filter, Expr::Literal(ScalarValue::Boolean(Some(true)), _))
                        })
                    {
                        return Err(plan_error(
                            "use CROSS JOIN LATERAL or LEFT JOIN LATERAL ... ON TRUE",
                        ));
                    }
                    let bindings = bind(&relation.arguments, join.left.schema(), true, params)
                        .map_err(planning)?;
                    return Ok(Transformed::yes(
                        Apply {
                            left: join.left.clone(),
                            operation: relation.operation.clone(),
                            bindings,
                            schema: join.schema.clone(),
                            outer: join.join_type == JoinType::Left,
                        }
                        .into_plan(),
                    ));
                }
                if !(pushdown && relational::same_source(&join.left, &join.right))
                    && let Some(apply) = adapters::lookup_join(join)
                {
                    return Ok(Transformed::yes(apply.into_plan()));
                }
            }
            if let LogicalPlan::TableScan(scan) = &plan
                && let Some(relation) = relations.get(scan.table_name.table())
            {
                if relation.lateral {
                    return Err(plan_error(
                        "LATERAL extension requires a preceding relation in the same FROM clause",
                    ));
                }
                let left = Arc::new(LogicalPlan::EmptyRelation(EmptyRelation {
                    produce_one_row: true,
                    schema: Arc::new(DFSchema::empty()),
                }));
                let bindings =
                    bind(&relation.arguments, left.schema(), false, params).map_err(planning)?;
                return Ok(Transformed::yes(
                    Apply {
                        left,
                        operation: relation.operation.clone(),
                        bindings,
                        schema: scan.projected_schema.clone(),
                        outer: false,
                    }
                    .into_plan(),
                ));
            }
            Ok(Transformed::no(plan))
        })?
        .data)
}

fn planning(error: impl fmt::Display) -> DataFusionError {
    DataFusionError::Plan(error.to_string())
}

pub(super) async fn frame(
    ctx: SessionContext,
    resources: Arc<Resources>,
    sql: &str,
    params: &[Value],
    agent: bool,
) -> Result<DataFrame> {
    frame_scoped(ctx, resources, sql, params, agent, None).await
}

pub(super) async fn frame_scoped(
    ctx: SessionContext,
    resources: Arc<Resources>,
    sql: &str,
    params: &[Value],
    agent: bool,
    memories: Option<&[Value]>,
) -> Result<DataFrame> {
    ensure!(
        params.len() <= 1024,
        "at most 1024 SQL parameters are supported"
    );
    let (rewritten, clauses) = dialect::extract(sql)?;
    if clauses.iter().any(|(_,relation)| matches!(&relation.clause, Clause::Graph{name,..} if name=="knowledge.memory_graph")) {
        let rows = memories.context("memory graph requires a memory-authorized session")?.to_vec();
        let graph = tokio::task::spawn_blocking(move || super::memory::graph(&rows)).await??;
        resources.memory_graph.set(graph).map_err(|_| anyhow::anyhow!("memory graph already initialized"))?;
    }
    let mut relations = BTreeMap::new();
    for (name, relation) in clauses {
        let relation = resolve(relation, &resources)?;
        ctx.register_table(
            name.as_str(),
            Arc::new(MemTable::try_new(relation.schema.clone(), vec![vec![]])?),
        )?;
        relations.insert(name, relation);
    }
    adapters::register(&ctx, resources.clone())?;
    if let Some(rows) = memories {
        super::memory::register(&ctx, rows)?;
    }
    resources.registry.register(&ctx, &resources)?;
    let mut builder = SessionStateBuilder::new_from_existing(ctx.state())
        .with_query_planner(Arc::new(Planner(resources.clone())));
    if resources.pushdown {
        builder = builder.with_optimizer_rule(Arc::new(relational::Pushdown(resources.explore)));
    }
    let state = builder.build();
    let ctx = SessionContext::new_with_state(state);
    let state = ctx.state();
    let statement =
        state.sql_to_statement(&rewritten, &state.config_options().sql_parser.dialect)?;
    if agent {
        use datafusion::sql::{parser::Statement, sqlparser::ast::Statement as Sql};
        ensure!(
            matches!(&statement, Statement::Statement(stmt) if matches!(stmt.as_ref(), Sql::Query(_))),
            "the query Agent requires a single read-only SELECT"
        );
    }
    let plan = state.statement_to_plan(statement).await?;
    read_only().verify_plan(&plan)?;
    if agent {
        use datafusion::common::tree_node::TreeNodeRecursion;
        plan.apply_with_subqueries(|node| {
            if let LogicalPlan::TableScan(scan) = node {
                let name = scan.table_name.table();
                if !(relations.contains_key(name)
                    || adapters::is_registered_table(&scan.table_name)
                    || (memories.is_some() && super::memory::is_table(&scan.table_name))
                    || resources.registry.contains(&scan.table_name)
                    || (!resources.remote
                        && matches!(
                            name,
                            "knowledge_evidence" | "vector_search" | "fraud_neighbors"
                        )))
                {
                    return Err(plan_error("query Agent can only read catalog data"));
                }
            }
            Ok(TreeNodeRecursion::Continue)
        })?;
    }
    // Bind ordinary SQL parameters before Apply captures its left input schema.
    let plan = if params.is_empty() {
        plan
    } else {
        plan.with_param_values(params.iter().map(json_scalar).collect::<Result<Vec<_>>>()?)?
    };
    let plan = lower(plan, &relations, params, resources.pushdown)?;
    Ok(ctx.execute_logical_plan(plan).await?)
}

struct Planner(Arc<Resources>);
impl fmt::Debug for Planner {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("MultimodalPlanner")
    }
}

#[async_trait::async_trait]
impl QueryPlanner for Planner {
    async fn create_physical_plan(
        &self,
        plan: &LogicalPlan,
        state: &SessionState,
    ) -> DfResult<Arc<dyn ExecutionPlan>> {
        let physical =
            DefaultPhysicalPlanner::with_extension_planners(vec![Arc::new(Self(self.0.clone()))])
                .create_physical_plan(plan, state)
                .await?;
        if self.0.pushdown
            && !self.0.remote
            && std::env::var("KB_SQL_ADAPTIVE").as_deref() != Ok("off")
        {
            relational::adaptive::optimize(physical, &self.0)
        } else {
            Ok(physical)
        }
    }
}

#[async_trait::async_trait]
impl ExtensionPlanner for Planner {
    async fn plan_extension(
        &self,
        _: &dyn PhysicalPlanner,
        node: &dyn UserDefinedLogicalNode,
        logical: &[&LogicalPlan],
        physical: &[Arc<dyn ExecutionPlan>],
        _: &SessionState,
    ) -> DfResult<Option<Arc<dyn ExecutionPlan>>> {
        if let Some(native) = node.as_any().downcast_ref::<relational::NativePlan>() {
            return native.physical(&self.0).map(Some);
        }
        let Some(apply) = node.as_any().downcast_ref::<Apply>() else {
            return Ok(None);
        };
        let ([left], [child]) = (logical, physical) else {
            return Err(plan_error("invalid Apply physical inputs"));
        };
        let physical_bindings = apply
            .bindings
            .iter()
            .map(|binding| match binding {
                Binding::Column(column) => left
                    .schema()
                    .index_of_column(column)
                    .map(PhysicalBinding::Column),
                Binding::Value(value) => Ok(PhysicalBinding::Value(value.clone())),
            })
            .collect::<DfResult<Vec<_>>>()?;
        let schema = Arc::new(apply.schema.as_arrow().clone());
        let operation = apply.operation.clone();
        let profile = ApplyCost::choose(
            &self.0,
            &operation,
            physical_bindings
                .iter()
                .all(|b| matches!(b, PhysicalBinding::Value(_))),
        );
        let batch_rows = profile.batch;
        let batching = match self.0.strategy {
            ApplyStrategy::Scalar => "strategy=scalar, batch_rows=1".into(),
            ApplyStrategy::Materialized => "strategy=materialized, full input".into(),
            ApplyStrategy::Batched => format!(
                "strategy=batched, batch_rows={batch_rows}, estimated fanout={}",
                profile.fanout
            ),
        };
        let detail = format!("{}, {batching}", apply.detail());
        let outer = apply.outer;
        let resources = self.0.clone();
        let child = if child.properties().output_partitioning().partition_count() == 1 {
            child.clone()
        } else {
            Arc::new(CoalescePartitionsExec::new(child.clone()))
        };
        let metrics = ExecutionPlanMetricsSet::new();
        let counts = ApplyMetrics {
            batches: MetricBuilder::new(&metrics).output_batches(0),
            input_rows: MetricBuilder::new(&metrics).counter("input_rows", 0),
            parameter_sets: MetricBuilder::new(&metrics).counter("parameter_sets", 0),
            output_rows: MetricBuilder::new(&metrics).output_rows(0),
        };
        let mut stage = Stage::new(
            operation.operator(),
            detail,
            schema.clone(),
            Some(child),
            move |input| {
                let executor = BatchExecutor {
                    schema: schema.clone(),
                    resources: resources.clone(),
                    operation: operation.clone(),
                    bindings: physical_bindings.clone(),
                    outer,
                    counts: counts.clone(),
                };
                let input = input.expect("Apply requires a left input");
                let rows_per_batch = if resources.strategy == ApplyStrategy::Scalar {
                    1
                } else {
                    batch_rows
                };
                let input = if resources.strategy == ApplyStrategy::Materialized {
                    let input_schema = input.schema();
                    let control = resources.control.clone();
                    stream::once(async move {
                        let mut input = input;
                        let mut batches = Vec::new();
                        let (mut rows, mut bytes) = (0usize, 0usize);
                        while let Some(batch) = input.try_next().await? {
                            control.remaining_ms().map_err(external)?;
                            rows = rows.saturating_add(batch.num_rows());
                            bytes = bytes.saturating_add(batch.get_array_memory_size());
                            if rows > MAX_BATCH_OUTPUT || bytes > 64 * 1024 * 1024 {
                                return Err(plan_error(
                                    "materialized comparison exceeds its input budget",
                                ));
                            }
                            batches.push(batch);
                        }
                        Ok(datafusion::arrow::compute::concat_batches(
                            &input_schema,
                            &batches,
                        )?)
                    })
                    .boxed()
                } else {
                    input
                        .map_ok(move |batch| {
                            stream::iter(
                                (0..batch.num_rows())
                                    .step_by(rows_per_batch)
                                    .map(|offset| {
                                        Ok(batch.slice(
                                            offset,
                                            (batch.num_rows() - offset).min(rows_per_batch),
                                        ))
                                    })
                                    .collect::<Vec<_>>(),
                            )
                        })
                        .try_flatten()
                        .boxed()
                };
                let output = input.and_then(move |batch| {
                    let executor = executor.clone();
                    async move { executor.execute(batch).await.map_err(external) }
                });
                Box::pin(RecordBatchStreamAdapter::new(schema.clone(), output))
            },
        );
        Arc::get_mut(&mut stage).expect("unshared apply").apply_cost = Some(profile);
        Ok(Some(Stage::with_metrics(stage, metrics)))
    }
}

#[derive(Clone)]
enum PhysicalBinding {
    Column(usize),
    Value(ScalarValue),
}

type Rows = Vec<Vec<ScalarValue>>;
type GroupedRows = Vec<Rows>;

#[derive(Clone)]
struct ApplyMetrics {
    batches: Count,
    input_rows: Count,
    parameter_sets: Count,
    output_rows: Count,
}

#[derive(Clone)]
struct BatchExecutor {
    schema: SchemaRef,
    resources: Arc<Resources>,
    operation: Operation,
    bindings: Vec<PhysicalBinding>,
    outer: bool,
    counts: ApplyMetrics,
}

impl BatchExecutor {
    async fn execute(&self, batch: RecordBatch) -> Result<RecordBatch> {
        self.resources.control.remaining_ms()?;
        let counter = self.operation.counter(&self.resources);
        self.counts.input_rows.add(batch.num_rows());
        counter
            .peak_input_rows
            .fetch_max(batch.num_rows(), Ordering::Relaxed);
        counter.batches.fetch_add(1, Ordering::Relaxed);
        counter
            .input_rows
            .fetch_add(batch.num_rows(), Ordering::Relaxed);
        let mut unique = HashMap::new();
        let mut arguments = Vec::new();
        let mut origins = Vec::new();
        for row in 0..batch.num_rows() {
            let params = self
                .bindings
                .iter()
                .map(|binding| match binding {
                    PhysicalBinding::Column(index) => {
                        ScalarValue::try_from_array(batch.column(*index), row)
                    }
                    PhysicalBinding::Value(value) => Ok(value.clone()),
                })
                .collect::<DfResult<Vec<_>>>()?;
            if params.iter().any(ScalarValue::is_null) {
                origins.push(None);
                continue;
            }
            let key = *unique.entry(params.clone()).or_insert_with(|| {
                let key = arguments.len();
                arguments.push(params);
                key
            });
            origins.push(Some(key));
        }
        counter
            .parameter_sets
            .fetch_add(arguments.len(), Ordering::Relaxed);
        self.counts.parameter_sets.add(arguments.len());
        let results = if arguments.is_empty() {
            vec![]
        } else {
            match &self.operation {
                Operation::Vector { text, k, .. } => {
                    adapters::vectors(self.resources.clone(), arguments, *text, *k).await?
                }
                Operation::Graph(graph) => {
                    adapters::graph(self.resources.clone(), graph.clone(), arguments).await?
                }
                Operation::Lookup(table) => {
                    adapters::lookup(self.resources.clone(), *table, arguments).await?
                }
            }
        };
        let mut left_ids = Vec::new();
        let right_fields = &self.schema.fields()[batch.num_columns()..];
        let mut right = vec![Vec::new(); right_fields.len()];
        for (left, origin) in origins.into_iter().enumerate() {
            let matches = origin.map_or(&[][..], |index| results[index].as_slice());
            ensure!(
                left_ids.len() + matches.len().max(usize::from(self.outer)) <= MAX_BATCH_OUTPUT,
                "multimodal batch exceeds {MAX_BATCH_OUTPUT} output rows"
            );
            if matches.is_empty() && self.outer {
                left_ids.push(left as u32);
                for (out, field) in right.iter_mut().zip(right_fields) {
                    out.push(ScalarValue::try_from(field.data_type())?);
                }
            }
            for row in matches {
                ensure!(
                    row.len() == right.len(),
                    "multimodal adapter returned incorrect column count"
                );
                left_ids.push(left as u32);
                for (out, value) in right.iter_mut().zip(row) {
                    out.push(value.clone());
                }
            }
        }
        counter
            .peak_output_rows
            .fetch_max(left_ids.len(), Ordering::Relaxed);
        self.counts.batches.add(1);
        self.counts.output_rows.add(left_ids.len());
        if left_ids.is_empty() {
            return Ok(RecordBatch::new_empty(self.schema.clone()));
        }
        let indices = UInt32Array::from(left_ids);
        let mut columns = batch
            .columns()
            .iter()
            .map(|array| datafusion::arrow::compute::take(array, &indices, None))
            .collect::<std::result::Result<Vec<_>, _>>()?;
        for values in right {
            columns.push(ScalarValue::iter_to_array(values)?);
        }
        let output = RecordBatch::try_new(self.schema.clone(), columns)?;
        counter
            .output_arrow_bytes
            .fetch_add(output.get_array_memory_size(), Ordering::Relaxed);
        Ok(output)
    }
}

pub fn catalog(fraud: bool) -> Value {
    adapters::catalog(fraud)
}

pub fn catalog_with_external(fraud: bool) -> Result<Value> {
    let mut summary = catalog(fraud);
    let registry = relational::Registry::load(None)?;
    summary["tables"]
        .as_array_mut()
        .expect("catalog tables are an array")
        .extend(registry.catalog());
    Ok(summary)
}
