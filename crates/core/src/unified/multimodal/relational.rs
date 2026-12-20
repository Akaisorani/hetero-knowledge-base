//! Exact pushdown of bound, single-source relational subtrees.
pub(super) mod adaptive;
pub(in crate::unified) mod estimate;
mod order;
mod process;
mod reduce;
mod registry;

use kb_engine_sdk::Capability;
use std::collections::BTreeSet;
use std::time::Instant;

use arrow_array::{Int64Array, RecordBatchOptions};
use datafusion::{
    catalog::TableProvider,
    common::{NullEquality, TableReference, tree_node::Transformed},
    datasource::source_as_provider,
    logical_expr::{Operator, TableScan},
    optimizer::{ApplyOrder, OptimizerConfig, OptimizerRule},
    physical_plan::metrics::{
        BaselineMetrics, ExecutionPlanMetricsSet, MetricBuilder, RecordOutput,
    },
};

use super::*;

pub(super) use registry::Registry;

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
enum Dialect {
    Sqlite,
    Postgres,
}

impl Dialect {
    fn parameter(self, index: usize) -> String {
        format!("{}{index}", if self == Self::Sqlite { '?' } else { '$' })
    }

    fn operator(self) -> &'static str {
        match self {
            Self::Sqlite => "SqliteQueryExec",
            Self::Postgres => "PostgresQueryExec",
        }
    }
}

#[derive(Debug, Clone, Eq, PartialEq, Hash)]
struct Source {
    dialect: Dialect,
    connection: String,
    capabilities: Option<BTreeSet<Capability>>,
}

impl Source {
    fn supports(&self, capability: Capability) -> bool {
        self.capabilities
            .as_ref()
            .is_none_or(|capabilities| capabilities.contains(&capability))
    }
    fn operator(&self) -> &'static str {
        if self.capabilities.is_some() {
            "ExternalQueryExec"
        } else {
            self.dialect.operator()
        }
    }
}

#[derive(Debug, Clone, Eq, PartialEq, Hash)]
pub(in crate::unified) struct NativeQuery {
    lineage: Option<Lineage>,
    source: Source,
    sql: String,
    params: Vec<Option<i64>>,
}

trait Adapter: fmt::Debug + Send + Sync {
    fn execute(
        &self,
        query: NativeQuery,
        schema: SchemaRef,
        control: Control,
    ) -> SendableRecordBatchStream;
}

#[derive(Debug, Default)]
pub(super) struct Counters {
    decisions: std::sync::Mutex<Vec<Value>>,
    requests: AtomicUsize,
    rows: AtomicUsize,
    bytes: AtomicUsize,
    elapsed_us: AtomicUsize,
}

impl Counters {
    pub(super) fn record_elapsed(&self, micros: usize) {
        self.elapsed_us.fetch_add(micros, Ordering::Relaxed);
    }
    pub(super) fn record_request(&self) {
        self.requests.fetch_add(1, Ordering::Relaxed);
    }

    pub(super) fn record_batch(&self, batch: &RecordBatch) {
        self.rows.fetch_add(batch.num_rows(), Ordering::Relaxed);
        self.bytes
            .fetch_add(batch.get_array_memory_size(), Ordering::Relaxed);
    }

    pub(super) fn report(&self) -> RelationStats {
        let load = |value: &AtomicUsize| value.load(Ordering::Relaxed);
        RelationStats {
            decisions: self.decisions.lock().unwrap().clone(),
            native_requests: load(&self.requests),
            output_rows: load(&self.rows),
            arrow_memory_bytes: load(&self.bytes),
            boundary_elapsed_ms: load(&self.elapsed_us) as f64 / 1000.0,
        }
    }
}

#[derive(Debug, Serialize)]
pub struct RelationStats {
    decisions: Vec<Value>,
    native_requests: usize,
    output_rows: usize,
    arrow_memory_bytes: usize,
    pub(super) boundary_elapsed_ms: f64,
}

#[derive(Debug, Clone)]
struct NativeTable {
    insight_rollup:bool,
    optimizer: Option<kb_engine_sdk::OptimizerProfile>,
    source: Source,
    name: String,
    fields: SchemaRef,
    condition: Option<&'static str>,
}

#[derive(Debug)]
struct RelationProvider {
    table: NativeTable,
    registry: Arc<Registry>,
    control: Control,
    counts: Arc<Counters>,
}

#[async_trait::async_trait]
impl TableProvider for RelationProvider {
    fn schema(&self) -> SchemaRef {
        self.table.fields.clone()
    }
    fn table_type(&self) -> TableType {
        TableType::Base
    }
    async fn scan(
        &self,
        _: &dyn Session,
        projection: Option<&Vec<usize>>,
        filters: &[Expr],
        limit: Option<usize>,
    ) -> DfResult<Arc<dyn ExecutionPlan>> {
        if !filters.is_empty() {
            return Err(plan_error(
                "unexpected filters for native relation fallback",
            ));
        }
        let schema = match projection {
            Some(indices) => Arc::new(self.table.fields.project(indices)?),
            None => self.table.fields.clone(),
        };
        let mut sql = select_table(
            &self.table,
            schema.fields().iter().map(|field| ident(field.name())),
        );
        if let Some(limit) = limit {
            sql.push_str(&format!(" LIMIT {limit}"));
        }
        self.registry.execution(
            NativeQuery {
                lineage: limit.is_none().then(|| Lineage {
                    table: self.table.name.clone(),
                    columns: schema
                        .fields()
                        .iter()
                        .map(|f| Some(f.name().clone()))
                        .collect(),
                }),
                source: self.table.source.clone(),
                sql,
                params: vec![],
            },
            schema,
            self.control.clone(),
            self.counts.clone(),
            false,
        )
    }
}

fn ident(value: &str) -> String {
    format!("\"{}\"", value.replace('"', "\"\""))
}

fn projection(items: impl Iterator<Item = String>) -> String {
    let items = items
        .enumerate()
        .map(|(index, item)| format!("{item} AS c{index}"))
        .collect::<Vec<_>>();
    if items.is_empty() {
        "1 AS kb_row".into()
    } else {
        items.join(", ")
    }
}

fn select_table(table: &NativeTable, items: impl Iterator<Item = String>) -> String {
    let mut sql = format!("SELECT {} FROM {}", projection(items), table.name);
    if let Some(condition) = table.condition {
        sql.push_str(condition);
    }
    sql
}

fn native_table(scan: &TableScan) -> Option<NativeTable> {
    let provider = source_as_provider(&scan.source).ok()?;
    if let Some(remote) = provider.as_ref().downcast_ref::<RelationProvider>() {
        return Some(remote.table.clone());
    }
    let provider = provider.as_ref().downcast_ref::<Provider>()?;
    if provider.0.name != "SqliteRelationScanExec"
        || scan.table_name.schema() != Some("fraud")
        || scan.table_name.table() != "user_behavior"
    {
        return None;
    }
    Some(NativeTable {
        insight_rollup:false,
        optimizer: None,
        source: Source {
            dialect: Dialect::Sqlite,
            connection: "fraud".into(),
            capabilities: None,
        },
        name: ident("user_behavior"),
        fields: provider.schema(),
        condition: Some(" WHERE \"user_id\" > 0"),
    })
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
struct Lineage {
    table: String,
    columns: Vec<Option<String>>,
}

// Never infer permission from SQL text, aliases or a coincidentally matching name.
fn lineage(plan: &LogicalPlan) -> Option<Lineage> {
    fn resolve(expr: &Expr, schema: &DFSchema, input: &Lineage) -> Option<String> {
        match expr {
            Expr::Alias(a) => resolve(&a.expr, schema, input),
            Expr::Column(c) => input.columns.get(schema.index_of_column(c).ok()?)?.clone(),
            _ => None,
        }
    }
    match plan {
        LogicalPlan::TableScan(s) if s.fetch.is_none() => Some(Lineage {
            table: native_table(s)?.name,
            columns: s
                .projected_schema
                .fields()
                .iter()
                .map(|f| Some(f.name().clone()))
                .collect(),
        }),
        LogicalPlan::SubqueryAlias(a) => lineage(&a.input),
        LogicalPlan::Filter(f) => lineage(&f.input),
        LogicalPlan::Projection(p) => {
            let mut input = lineage(&p.input)?;
            input.columns = p
                .expr
                .iter()
                .map(|e| resolve(e, p.input.schema(), &input))
                .collect();
            Some(input)
        }
        LogicalPlan::Aggregate(a) => {
            let mut input = lineage(&a.input)?;
            input.columns = a
                .group_expr
                .iter()
                .map(|e| resolve(e, a.input.schema(), &input))
                .chain(a.aggr_expr.iter().map(|_| None))
                .collect();
            Some(input)
        }
        _ => None,
    }
}

struct Fragment {
    source: Source,
    sql: String,
}

fn column(expr: &Expr, schema: &DFSchema, qualifier: &str) -> Option<String> {
    match expr {
        Expr::Alias(alias) => column(&alias.expr, schema, qualifier),
        Expr::Column(value) => {
            let index = schema.index_of_column(value).ok()?;
            (schema.field(index).data_type() == &DataType::Int64)
                .then(|| format!("{qualifier}.c{index}"))
        }
        _ => None,
    }
}

fn operand(
    expr: &Expr,
    schema: &DFSchema,
    source: &Source,
    params: &mut Vec<Option<i64>>,
) -> Option<String> {
    if let Expr::BinaryExpr(binary) = expr
        && binary.op == Operator::Modulo
        && source.capabilities.is_none()
        && matches!(binary.right.as_ref(),Expr::Literal(ScalarValue::Int64(Some(v)),_) if *v>0)
    {
        return Some(format!(
            "({} % {})",
            column(&binary.left, schema, "q")?,
            operand(&binary.right, schema, source, params)?
        ));
    }
    if let Expr::Literal(ScalarValue::Int64(value), _) = expr {
        params.push(*value);
        Some(source.dialect.parameter(params.len()))
    } else {
        column(expr, schema, "q")
    }
}

fn predicate(
    expr: &Expr,
    schema: &DFSchema,
    source: &Source,
    params: &mut Vec<Option<i64>>,
) -> Option<String> {
    if let Expr::BinaryExpr(expr) = expr {
        let (left, right) = match expr.op {
            Operator::And | Operator::Or => (
                predicate(&expr.left, schema, source, params)?,
                predicate(&expr.right, schema, source, params)?,
            ),
            Operator::Eq
            | Operator::NotEq
            | Operator::Lt
            | Operator::LtEq
            | Operator::Gt
            | Operator::GtEq => (
                operand(&expr.left, schema, source, params)?,
                operand(&expr.right, schema, source, params)?,
            ),
            _ => return None,
        };
        return Some(format!("({left} {} {right})", expr.op));
    }
    match expr {
        Expr::InList(list)
            if source.capabilities.is_none() && (1..=512).contains(&list.list.len()) =>
        {
            let values = list
                .list
                .iter()
                .map(|e| operand(e, schema, source, params))
                .collect::<Option<Vec<_>>>()?;
            Some(format!(
                "({} {}IN ({}))",
                column(&list.expr, schema, "q")?,
                if list.negated { "NOT " } else { "" },
                values.join(",")
            ))
        }
        Expr::Between(b) if source.capabilities.is_none() => Some(format!(
            "({} {}BETWEEN {} AND {})",
            column(&b.expr, schema, "q")?,
            if b.negated { "NOT " } else { "" },
            operand(&b.low, schema, source, params)?,
            operand(&b.high, schema, source, params)?
        )),
        Expr::IsNull(expr) => Some(format!("({} IS NULL)", column(expr, schema, "q")?)),
        Expr::IsNotNull(expr) => Some(format!("({} IS NOT NULL)", column(expr, schema, "q")?)),
        Expr::Not(expr) => Some(format!(
            "(NOT {})",
            predicate(expr, schema, source, params)?
        )),
        _ => None,
    }
}

fn aggregate(
    expr: &Expr,
    schema: &DFSchema,
    source: &Source,
    binds: &mut Vec<Option<i64>>,
) -> Option<String> {
    // DataFusion rewrites mixed DISTINCT aggregates as two groups with
    // generated aliases. Output positions are already named by projection().
    if let Expr::Alias(alias) = expr {
        return aggregate(&alias.expr, schema, source, binds);
    }
    let Expr::AggregateFunction(expr) = expr else {
        return None;
    };
    let params = &expr.params;
    if params.filter.is_some() || !params.order_by.is_empty() || params.null_treatment.is_some() {
        return None;
    }
    let name = expr.func.name();
    if name != "count" || params.distinct {
        let [arg] = params.args.as_slice() else {
            return None;
        };
        // A filtered measure is not a filter on the relation. Keep the
        // CASE inside SUM, including the NULL produced for an empty bucket.
        let value = match arg {
            Expr::Case(c)
                if name == "sum"
                    && source.dialect == Dialect::Postgres
                    && source.capabilities.is_none()
                    && c.expr.is_none()
                    && c.when_then_expr.len() == 1 =>
            {
                let (when, then) = &c.when_then_expr[0];
                let condition = predicate(when, schema, source, binds)?;
                let measure = column(then, schema, "q")?;
                let otherwise = match &c.else_expr {
                    Some(value) => format!(" ELSE {}", operand(value, schema, source, binds)?),
                    None => String::new(),
                };
                format!("CASE WHEN {condition} THEN {measure}{otherwise} END")
            }
            _ => column(arg, schema, "q")?,
        };
        return match name {
            "count" if source.supports(Capability::CountDistinct) => {
                Some(format!("COUNT(DISTINCT {value})"))
            }
            "min" | "max" if !params.distinct && source.supports(Capability::IntegerExtrema) => {
                Some(format!("{}({value})", name.to_ascii_uppercase()))
            }
            "sum"
                if !params.distinct
                    && source.dialect == Dialect::Postgres
                    && source.supports(Capability::CheckedIntegerSum) =>
            {
                Some(format!("CAST(SUM({value}) AS BIGINT)"))
            }
            _ => None,
        };
    }
    match params.args.as_slice() {
        [] | [Expr::Literal(ScalarValue::Int64(Some(1)), _)] => Some("COUNT(*)".into()),
        [expr] => Some(format!("COUNT({})", column(expr, schema, "q")?)),
        _ => None,
    }
}

fn compile(plan: &LogicalPlan, params: &mut Vec<Option<i64>>) -> Option<Fragment> {
    let (mut input, sql) = match plan {
        LogicalPlan::TableScan(scan) => {
            if !scan.filters.is_empty() {
                return None;
            }
            let table = native_table(scan)?;
            let mut sql = select_table(
                &table,
                scan.projected_schema
                    .fields()
                    .iter()
                    .map(|field| ident(field.name())),
            );
            if let Some(fetch) = scan.fetch {
                sql.push_str(&format!(" LIMIT {fetch}"));
            }
            return Some(Fragment {
                source: table.source,
                sql,
            });
        }
        LogicalPlan::SubqueryAlias(alias) => return compile(&alias.input, params),
        LogicalPlan::Filter(filter) => {
            let input = compile(&filter.input, params)?;
            if !input.source.supports(Capability::IntegerFilter) {
                return None;
            }
            let predicate = predicate(
                &filter.predicate,
                filter.input.schema(),
                &input.source,
                params,
            )?;
            let sql = format!("SELECT * FROM ({}) AS q WHERE {predicate}", input.sql);
            (input, sql)
        }
        LogicalPlan::Projection(node) => {
            let input = compile(&node.input, params)?;
            if !input.source.supports(Capability::Projection) {
                return None;
            }
            let items = node
                .expr
                .iter()
                .map(|expr| column(expr, node.input.schema(), "q"))
                .collect::<Option<Vec<_>>>()?;
            let sql = format!(
                "SELECT {} FROM ({}) AS q",
                projection(items.into_iter()),
                input.sql
            );
            (input, sql)
        }
        LogicalPlan::Aggregate(node) => {
            let input = compile(&node.input, params)?;
            if !input.source.supports(Capability::Count)
                || (!node.group_expr.is_empty()
                    && !input.source.supports(Capability::IntegerGroupBy))
            {
                return None;
            }
            let schema = node.input.schema();
            let groups = node
                .group_expr
                .iter()
                .map(|expr| column(expr, schema, "q"))
                .collect::<Option<Vec<_>>>()?;
            let aggregates = node
                .aggr_expr
                .iter()
                .map(|expr| aggregate(expr, schema, &input.source, params))
                .collect::<Option<Vec<_>>>()?;
            if aggregates.is_empty() && groups.is_empty() {
                return None;
            }
            let selected = projection(groups.iter().cloned().chain(aggregates));
            let group = if groups.is_empty() {
                String::new()
            } else {
                format!(" GROUP BY {}", groups.join(", "))
            };
            let sql = format!("SELECT {selected} FROM ({}) AS q{group}", input.sql);
            (input, sql)
        }
        LogicalPlan::Sort(node) => {
            let take = node.fetch?;
            let input = compile(&node.input, params)?;
            if !input.source.supports(Capability::OrderedLimit) {
                return None;
            }
            let order = node
                .expr
                .iter()
                .map(|sort| {
                    let key = column(&sort.expr, node.input.schema(), "q")?;
                    Some(format!(
                        "{} {} NULLS {}",
                        key,
                        if sort.asc { "ASC" } else { "DESC" },
                        if sort.nulls_first { "FIRST" } else { "LAST" }
                    ))
                })
                .collect::<Option<Vec<_>>>()?
                .join(", ");
            let sql = format!(
                "SELECT * FROM ({}) AS q ORDER BY {order} LIMIT {take}",
                input.sql
            );
            (input, sql)
        }
        LogicalPlan::Join(join) => {
            if join.join_type != JoinType::Inner
                || join.filter.is_some()
                || join.on.is_empty()
                || join.null_equality != NullEquality::NullEqualsNothing
                || join.schema.fields().len()
                    != join.left.schema().fields().len() + join.right.schema().fields().len()
            {
                return None;
            }
            let left = compile(&join.left, params)?;
            let right = compile(&join.right, params)?;
            if left.source != right.source
                || !left
                    .source
                    .supports(Capability::SameConnectionInnerEquiJoin)
            {
                return None;
            }
            let conditions = join
                .on
                .iter()
                .map(|(lhs, rhs)| {
                    Some(format!(
                        "{} = {}",
                        column(lhs, join.left.schema(), "l")?,
                        column(rhs, join.right.schema(), "r")?
                    ))
                })
                .collect::<Option<Vec<_>>>()?;
            let items = (0..join.left.schema().fields().len())
                .map(|i| format!("l.c{i}"))
                .chain((0..join.right.schema().fields().len()).map(|i| format!("r.c{i}")));
            let sql = format!(
                "SELECT {} FROM ({}) AS l INNER JOIN ({}) AS r ON {}",
                projection(items),
                left.sql,
                right.sql,
                conditions.join(" AND ")
            );
            (left, sql)
        }
        _ => return None,
    };
    input.sql = sql;
    Some(input)
}

pub(super) fn same_source(left: &LogicalPlan, right: &LogicalPlan) -> bool {
    compile(left, &mut vec![])
        .zip(compile(right, &mut vec![]))
        .is_some_and(|(left, right)| left.source == right.source)
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub(super) struct NativePlan {
    query: NativeQuery,
    schema: DFSchemaRef,
}

impl PartialOrd for NativePlan {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        (self == other).then_some(std::cmp::Ordering::Equal)
    }
}

impl NativePlan {
    pub(super) fn physical(&self, resources: &Resources) -> DfResult<Arc<dyn ExecutionPlan>> {
        resources.registry.execution(
            self.query.clone(),
            Arc::new(self.schema.as_arrow().clone()),
            resources.control.clone(),
            resources.relation_stats.clone(),
            true,
        )
    }
}

impl UserDefinedLogicalNodeCore for NativePlan {
    fn name(&self) -> &str {
        "NativeRelation"
    }
    fn inputs(&self) -> Vec<&LogicalPlan> {
        vec![]
    }
    fn schema(&self) -> &DFSchemaRef {
        &self.schema
    }
    fn expressions(&self) -> Vec<Expr> {
        vec![]
    }
    fn fmt_for_explain(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "NativeRelation {:?}: {}",
            self.query.source.dialect, self.query.sql
        )
    }
    fn with_exprs_and_inputs(&self, exprs: Vec<Expr>, inputs: Vec<LogicalPlan>) -> DfResult<Self> {
        if !exprs.is_empty() || !inputs.is_empty() {
            return Err(plan_error("unexpected native relation inputs"));
        }
        Ok(self.clone())
    }
}

#[derive(Debug)]
pub(super) struct Pushdown(pub(super) bool);

impl OptimizerRule for Pushdown {
    fn name(&self) -> &str {
        "native_relational_pushdown"
    }
    fn apply_order(&self) -> Option<ApplyOrder> {
        Some(ApplyOrder::TopDown)
    }
    fn rewrite(
        &self,
        plan: LogicalPlan,
        _: &dyn OptimizerConfig,
    ) -> DfResult<Transformed<LogicalPlan>> {
        if !matches!(
            plan,
            LogicalPlan::Sort(_)
                | LogicalPlan::Aggregate(_)
                | LogicalPlan::Filter(_)
                | LogicalPlan::Projection(_)
                | LogicalPlan::Join(_)
        ) {
            return Ok(Transformed::no(plan));
        }
        let mut params = Vec::new();
        let Some(fragment) = compile(&plan, &mut params) else {
            if self.0
                && matches!(plan, LogicalPlan::Aggregate(_))
                && std::env::var("KB_SQL_ADAPTIVE").as_deref() != Ok("off")
                && let Some(reduced) = reduce::partial(&plan)
            {
                return Ok(Transformed::yes(reduced));
            }
            if self.0
                && matches!(plan, LogicalPlan::Join(_))
                && std::env::var("KB_SQL_ADAPTIVE").as_deref() != Ok("off")
                && let Some(optimized) = order::enumerate(&plan)
            {
                return Ok(Transformed::yes(optimized));
            }
            // Only split AND at the outer boundary. Keep OR/NOT and unsupported
            // expressions intact. A failed probe must not consume bind slots.
            if let LogicalPlan::Filter(f) = &plan
                && let Some(base) = compile(&f.input, &mut vec![])
                && base.source.supports(Capability::IntegerFilter)
            {
                use datafusion::logical_expr::{
                    Filter,
                    utils::{conjunction, split_conjunction},
                };
                let (push, residual): (Vec<_>, Vec<_>) = split_conjunction(&f.predicate)
                    .into_iter()
                    .cloned()
                    .partition(|e| {
                        predicate(e, f.input.schema(), &base.source, &mut vec![]).is_some()
                    });
                if let (Some(push), Some(residual)) = (conjunction(push), conjunction(residual)) {
                    let part = LogicalPlan::Filter(Filter::try_new(push, f.input.clone())?);
                    let mut binds = vec![];
                    if let Some(fragment) = compile(&part, &mut binds) {
                        let query = NativeQuery {
                            source: fragment.source,
                            sql: fragment.sql,
                            params: binds,
                            lineage: lineage(&part),
                        };
                        let inner = LogicalPlan::Extension(Extension {
                            node: Arc::new(NativePlan {
                                query,
                                schema: part.schema().clone(),
                            }),
                        });
                        return Ok(Transformed::yes(LogicalPlan::Filter(Filter::try_new(
                            residual,
                            Arc::new(inner),
                        )?)));
                    }
                }
            }
            return Ok(Transformed::no(plan));
        };
        let query = NativeQuery {
            lineage: lineage(&plan),
            source: fragment.source,
            sql: fragment.sql,
            params,
        };
        let schema = plan.schema().clone();
        Ok(Transformed::yes(LogicalPlan::Extension(Extension {
            node: Arc::new(NativePlan { query, schema }),
        })))
    }
}

fn to_batch(
    schema: &SchemaRef,
    columns: Vec<Vec<Option<i64>>>,
    rows: usize,
) -> DfResult<RecordBatch> {
    let columns = columns
        .into_iter()
        .map(|column| Arc::new(Int64Array::from(column)) as arrow_array::ArrayRef)
        .collect();
    Ok(RecordBatch::try_new_with_options(
        schema.clone(),
        columns,
        &RecordBatchOptions::new().with_row_count(Some(rows)),
    )?)
}
