//! Read-only SQL and engine-backed DataFusion streams.
mod dialect;
mod fraud;
mod knowledge;
mod learning;
mod memory;
mod multimodal;

use std::{
    collections::{BTreeMap, BTreeSet},
    fmt,
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};
use arrow_array::RecordBatch;
use arrow_schema::SchemaRef;
use datafusion::{
    catalog::{Session, TableFunctionArgs, TableFunctionImpl, TableProvider},
    common::{DataFusionError, Result as DfResult, ScalarValue},
    execution::{TaskContext, context::SQLOptions},
    logical_expr::{Expr, TableType},
    physical_expr::{EquivalenceProperties, expressions::Column},
    physical_plan::{
        DisplayAs, DisplayFormatType, ExecutionPlan, Partitioning, PlanProperties,
        SendableRecordBatchStream, displayable, execute_stream,
        execution_plan::{Boundedness, EmissionType},
        projection::ProjectionExec,
        stream::RecordBatchStreamAdapter,
    },
    prelude::{DataFrame, SessionConfig, SessionContext},
};
use futures::TryStreamExt;
use serde::Serialize;

pub use fraud::{benchmark, init_edges, init_fraud};
pub use multimodal::catalog;
pub use multimodal::catalog_with_external;

pub const SQL_DIALECT_VERSION: &str = "multimodal-sql/0.1";

#[derive(Clone, Debug)]
pub(crate) struct Control {
    deadline: Instant,
    cancelled: Arc<AtomicBool>,
}
impl Control {
    fn new(timeout: Duration) -> Self {
        Self {
            deadline: Instant::now() + timeout,
            cancelled: Arc::new(AtomicBool::new(false)),
        }
    }
    fn stopped(&self) -> bool {
        self.cancelled.load(Ordering::Relaxed) || Instant::now() >= self.deadline
    }
    pub(crate) fn remaining_ms(&self) -> Result<u64> {
        ensure!(!self.stopped(), "SQL query cancelled or timed out");
        Ok((self
            .deadline
            .saturating_duration_since(Instant::now())
            .as_millis() as u64)
            .clamp(1, 5_000))
    }
}
struct CancelOnDrop(Control);
impl Drop for CancelOnDrop {
    fn drop(&mut self) {
        self.0.cancelled.store(true, Ordering::Relaxed);
    }
}

#[derive(Debug, Serialize)]
pub struct SqlReport {
    pub elapsed_ms: f64,
    pub columns: Vec<String>,
    pub rows: serde_json::Value,
    pub fraud: fraud::Stats,
    pub multimodal: multimodal::Stats,
    pub operator_metrics: BTreeMap<String, OperatorMetrics>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub executed_plan: Option<SqlPlan>,
}

#[derive(Debug, Serialize)]
pub struct OperatorMetrics {
    pub operator: String,
    pub detail: String,
    pub batches: Option<usize>,
    pub input_rows: Option<usize>,
    pub parameter_sets: Option<usize>,
    pub output_rows: Option<usize>,
}

// Read each physical node's own counters after draining this exact plan.
// None represents an unsupported measurement. A measured empty stream reports zero.
fn operator_metrics(physical: &dyn ExecutionPlan) -> BTreeMap<String, OperatorMetrics> {
    fn visit(plan: &dyn ExecutionPlan, id: String, result: &mut BTreeMap<String, OperatorMetrics>) {
        let metrics = plan.metrics();
        let value = |key: &str| {
            metrics
                .as_ref()?
                .sum(|metric| metric.value().name() == key)
                .map(|v| v.as_usize())
        };
        let entry = OperatorMetrics {
            operator: plan.name().into(),
            detail: displayable(plan).one_line().to_string(),
            batches: value("output_batches"),
            input_rows: value("input_rows"),
            parameter_sets: value("parameter_sets"),
            output_rows: value("output_rows"),
        };
        for (i, child) in plan.children().into_iter().enumerate() {
            visit(child.as_ref(), format!("{id}.{i}"), result);
        }
        result.insert(id, entry);
    }
    let mut result = BTreeMap::new();
    visit(physical, "0".into(), &mut result);
    result
}

#[cfg(test)]
mod metric_tests {
    use super::*;

    #[tokio::test]
    async fn two_graph_applies_report_independent_metrics_on_the_executed_plan() -> Result<()> {
        let scratch = tempfile::tempdir()?;
        let fraud = scratch.path().join("fraud");
        let data = scratch.path().join("data");
        init_fraud(&fraud, 256)?;
        let sql = include_str!("../../../fixtures/fraud/two-graph-applies.sql");

        fn check(plan: &PlanNode, metrics: &BTreeMap<String, OperatorMetrics>) {
            let value = &metrics[&plan.id];
            assert_eq!(value.operator, plan.operator);
            assert_eq!(value.detail, plan.detail);
            for child in &plan.children {
                check(child, metrics);
            }
        }

        let analyzed =
            query_analyzed_with_params(&data, Some(&fraud), sql, 30_000, &[], 16).await?;
        let plan = analyzed.executed_plan.as_ref().unwrap();
        check(&plan.root, &analyzed.operator_metrics);
        let prepared = prepare_agent(&data, Some(&fraud), sql, 30_000, &[]).await?;
        let agent = prepared.execute(16).await?;
        assert_eq!(analyzed.rows, agent.rows);
        for report in [&analyzed, &agent] {
            let mut graph = report
                .operator_metrics
                .values()
                .filter(|m| m.operator == "GraphApplyExec")
                .map(|m| (m.batches, m.input_rows, m.parameter_sets, m.output_rows))
                .collect::<Vec<_>>();
            graph.sort();
            assert_eq!(
                graph,
                [
                    (Some(1), Some(2), Some(1), Some(2)),
                    (Some(1), Some(4), Some(2), Some(2)),
                ]
            );
        }
        Ok(())
    }
}

#[derive(Debug, Serialize)]
pub struct SqlPlan {
    pub root: PlanNode,
    pub node_count: usize,
    pub physical_text: String,
    pub logical_text: String,
}

#[derive(Debug, Serialize)]
pub struct PlanNode {
    pub id: String,
    pub operator: String,
    pub engines: Vec<&'static str>,
    pub detail: String,
    pub partitions: usize,
    pub columns: Vec<PlanColumn>,
    pub children: Vec<PlanNode>,
}

#[derive(Debug, Serialize)]
pub struct PlanColumn {
    pub name: String,
    pub data_type: String,
    pub nullable: bool,
}

fn plan_node(plan: &dyn ExecutionPlan, id: String, count: &mut usize) -> PlanNode {
    *count += 1;
    let operator = plan.name();
    let detail = displayable(plan).one_line().to_string();
    let engines = match operator {
        "VectorSearchExec" => vec!["LanceDB"],
        "BatchApplyExec" => vec!["LadybugDB"],
        "BatchLookupExec" | "SqliteCandidateScanExec" => vec!["SQLite"],
        "VectorApplyExec" => vec!["LanceDB"],
        "GraphApplyExec" => vec!["LadybugDB"],
        "SqliteApplyExec" | "SqliteRelationScanExec" | "SqliteQueryExec" => vec!["SQLite"],
        "PostgresQueryExec" => vec!["PostgreSQL"],
        "KnowledgeFactScanExec" => vec!["SQLite"],
        "ExternalQueryExec" => vec!["External Plugin"],
        "KnowledgeEvidenceExec" if detail.contains("hops=0,") => vec!["SQLite", "DataFusion"],
        "KnowledgeEvidenceExec" => vec!["LadybugDB", "SQLite", "DataFusion"],
        _ => vec!["DataFusion"],
    };
    PlanNode {
        children: plan
            .children()
            .into_iter()
            .enumerate()
            .map(|(index, child)| plan_node(child.as_ref(), format!("{id}.{index}"), count))
            .collect(),
        id,
        operator: operator.into(),
        engines,
        detail,
        partitions: plan.properties().output_partitioning().partition_count(),
        columns: plan
            .schema()
            .fields()
            .iter()
            .map(|field| PlanColumn {
                name: field.name().clone(),
                data_type: field.data_type().to_string(),
                nullable: field.is_nullable(),
            })
            .collect(),
    }
}

pub async fn inspect(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
) -> Result<SqlPlan> {
    inspect_with_params(data, fraud_data, sql, timeout_ms, &[]).await
}

pub async fn inspect_with_params(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
) -> Result<SqlPlan> {
    let timeout = query_timeout(sql, timeout_ms)?;
    let control = Control::new(timeout);
    let _cancel = CancelOnDrop(control.clone());
    let resources = multimodal::Resources::new(data, fraud_data, control.clone(), false)?;
    let (ctx, _) = context(data, fraud_data, control);
    tokio::time::timeout(timeout, async {
        let frame = multimodal::frame(ctx, resources, sql, params, false).await?;
        let physical = frame.clone().create_physical_plan().await?;
        describe_plan(frame, physical.as_ref())
    })
    .await
    .map_err(|_| anyhow::anyhow!("SQL planning timed out after {timeout_ms} ms"))?
}

fn describe_plan(frame: DataFrame, physical: &dyn ExecutionPlan) -> Result<SqlPlan> {
    let logical_text = frame.into_optimized_plan()?.display_indent().to_string();
    let physical_text = displayable(physical).indent(false).to_string();
    let mut node_count = 0;
    let root = plan_node(physical, "0".into(), &mut node_count);
    Ok(SqlPlan {
        root,
        node_count,
        physical_text,
        logical_text,
    })
}

pub struct PreparedAgentQuery {
    trial: Option<learning::Trial>,
    report: SqlPlan,
    physical: Arc<dyn ExecutionPlan>,
    task: Arc<TaskContext>,
    columns: Vec<String>,
    resources: Arc<multimodal::Resources>,
    stats: Arc<fraud::Counters>,
    start: Instant,
    cancel: CancelOnDrop,
}

impl PreparedAgentQuery {
    pub fn output_columns(&self) -> &[String] {
        &self.columns
    }

    pub fn plan(&self) -> &SqlPlan {
        &self.report
    }

    pub async fn execute(self, max_rows: usize) -> Result<SqlReport> {
        let started = Instant::now();
        let rows = tokio::time::timeout_at(self.cancel.0.deadline.into(), async {
            let stream = execute_stream(self.physical.clone(), self.task)?;
            collect_sql(stream, max_rows).await
        })
        .await
        .map_err(|_| anyhow::anyhow!("SQL query exceeded the Agent deadline"))??;
        let multimodal = self.resources.stats();
        if let Some(t) = self.trial {
            let _ = t.record(
                started.elapsed().as_micros() as u64,
                rows.as_array().map_or(0, Vec::len),
                multimodal.boundary_us(),
            );
        }
        Ok(SqlReport {
            elapsed_ms: self.start.elapsed().as_secs_f64() * 1000.0,
            columns: self.columns,
            rows,
            fraud: self.stats.snapshot(),
            multimodal,
            operator_metrics: operator_metrics(self.physical.as_ref()),
            executed_plan: None,
        })
    }
}

pub async fn inspect_agent(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
) -> Result<SqlPlan> {
    Ok(prepare_agent(data, fraud_data, sql, timeout_ms, params)
        .await?
        .report)
}

pub async fn prepare_agent(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
) -> Result<PreparedAgentQuery> {
    prepare_scoped(data, fraud_data, sql, timeout_ms, params, false, None, true).await
}

pub async fn prepare_agent_remote(
    data: &Path,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
) -> Result<PreparedAgentQuery> {
    prepare_scoped(data, None, sql, timeout_ms, params, true, None, true).await
}

/// Only the MCP worker supplies already authorized current memory rows.
pub async fn prepare_agent_memory_view(
    data: &Path,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
    memories: &[serde_json::Value],
) -> Result<PreparedAgentQuery> {
    prepare_scoped(
        data,
        None,
        sql,
        timeout_ms,
        params,
        true,
        Some(memories),
        true,
    )
    .await
}

/// Build at most two *equivalent* plans for a validated draft. No candidate
/// is executed for scoring, and the original deadline covers both planners.
pub async fn prepare_costed_agent(
    data: &Path,
    fraud: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
) -> Result<(PreparedAgentQuery, serde_json::Value)> {
    use multimodal::relational::estimate::estimate;
    use serde_json::json;
    let mut first = prepare_agent(data, fraud, sql, timeout_ms, params).await?;
    let cost = estimate(first.physical.as_ref(), &first.resources);
    let mut report = json!({"selected":"global","global":cost});
    first.trial = learning::Trial::new(data, sql, params, first.plan(), &cost);
    let score = learning::prediction(&first, cost.estimated_us, &mut report["global"]);
    if (cost.has_alternative
        || (cost.external_queries > 0 && sql.to_ascii_lowercase().contains("join")))
        && cost.unknown == 0
        && first.cancel.0.remaining_ms()? > 250
        && let Ok(mut other) = prepare_scoped(
            data,
            fraud,
            sql,
            first.cancel.0.remaining_ms()?,
            params,
            false,
            None,
            false,
        )
        .await
        && other.columns == first.columns
    {
        let baseline = estimate(other.physical.as_ref(), &other.resources);
        report["native_only"] = json!(baseline);
        other.trial = learning::Trial::new(data, sql, params, other.plan(), &baseline);
        let alt = learning::prediction(&other, baseline.estimated_us, &mut report["native_only"]);
        if baseline.unknown == 0
            && first
                .trial
                .as_ref()
                .zip(other.trial.as_ref())
                .is_none_or(|_| first.plan().physical_text != other.plan().physical_text)
            && learning::alternative(score, alt)
            && baseline.boundary_bytes <= cost.boundary_bytes
        {
            report["selected"] = json!("native_only");
            // Report both planning attempts regardless of which candidate won.
            other.start = first.start;
            return Ok((other, report));
        }
    }
    Ok((first, report))
}

async fn prepare_scoped(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
    remote: bool,
    memories: Option<&[serde_json::Value]>,
    explore: bool,
) -> Result<PreparedAgentQuery> {
    let start = Instant::now();
    let control = Control::new(query_timeout(sql, timeout_ms)?);
    let cancel = CancelOnDrop(control.clone());
    let mut resources =
        multimodal::Resources::scoped(data, fraud_data, control.clone(), true, remote)?;
    Arc::get_mut(&mut resources)
        .context("shared planning resources")?
        .explore = explore;
    let deadline = control.deadline;
    let (ctx, stats) = if remote {
        (
            SessionContext::new_with_config(SessionConfig::new().with_target_partitions(1)),
            Arc::new(fraud::Counters::default()),
        )
    } else {
        context(data, fraud_data, control)
    };
    tokio::time::timeout_at(deadline.into(), async move {
        let frame =
            multimodal::frame_scoped(ctx, resources.clone(), sql, params, true, memories).await?;
        let columns = result_columns(&frame)?;
        let task = Arc::new(frame.task_ctx());
        let physical = frame.clone().create_physical_plan().await?;
        let report = describe_plan(frame, physical.as_ref())?;
        Ok(PreparedAgentQuery {
            trial: None,
            report,
            physical,
            task,
            columns,
            resources,
            stats,
            start,
            cancel,
        })
    })
    .await
    .map_err(|_| anyhow::anyhow!("SQL planning timed out after {timeout_ms} ms"))?
}

fn query_timeout(sql: &str, timeout_ms: u64) -> Result<Duration> {
    ensure!(
        (1..=300_000).contains(&timeout_ms),
        "timeout must be 1..300000 milliseconds"
    );
    ensure!(
        !sql.trim().is_empty() && sql.len() <= 65_536,
        "SQL must contain 1..65536 bytes"
    );
    Ok(Duration::from_millis(timeout_ms))
}

pub async fn query(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
) -> Result<SqlReport> {
    query_with_params(data, fraud_data, sql, timeout_ms, &[], 100_000).await
}

pub async fn query_with_params(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
    max_rows: usize,
) -> Result<SqlReport> {
    execute_query(data, fraud_data, sql, timeout_ms, params, max_rows, false).await
}

pub async fn query_analyzed_with_params(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
    max_rows: usize,
) -> Result<SqlReport> {
    execute_query(data, fraud_data, sql, timeout_ms, params, max_rows, true).await
}

async fn execute_query(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
    max_rows: usize,
    include_plan: bool,
) -> Result<SqlReport> {
    let timeout = query_timeout(sql, timeout_ms)?;
    let control = Control::new(timeout);
    let _cancel = CancelOnDrop(control.clone());
    let start = Instant::now();
    let resources = multimodal::Resources::new(data, fraud_data, control.clone(), false)?;
    let (ctx, stats) = context(data, fraud_data, control);
    let report = tokio::time::timeout(timeout, async {
        let frame = multimodal::frame(ctx, resources.clone(), sql, params, false).await?;
        let columns = result_columns(&frame)?;
        let task = Arc::new(frame.task_ctx());
        let physical = frame.clone().create_physical_plan().await?;
        let executed_plan = include_plan
            .then(|| describe_plan(frame, physical.as_ref()))
            .transpose()?;
        let rows = collect_sql(execute_stream(physical.clone(), task)?, max_rows).await?;
        Ok::<_, anyhow::Error>((
            columns,
            rows,
            operator_metrics(physical.as_ref()),
            executed_plan,
        ))
    })
    .await;
    match report {
        Ok(result) => {
            let (columns, rows, operator_metrics, executed_plan) = result?;
            Ok(SqlReport {
                elapsed_ms: start.elapsed().as_secs_f64() * 1000.0,
                columns,
                rows,
                fraud: stats.snapshot(),
                multimodal: resources.stats(),
                operator_metrics,
                executed_plan,
            })
        }
        Err(_) => bail!("SQL query timed out after {timeout_ms} ms"),
    }
}

/// Replay one query against its pinned read view, including the first model load.
pub async fn benchmark_query(
    data: &Path,
    fraud_data: Option<&Path>,
    sql: &str,
    timeout_ms: u64,
    params: &[serde_json::Value],
    repeats: usize,
) -> Result<serde_json::Value> {
    ensure!(
        (1..=10).contains(&repeats),
        "benchmark repeats must be 1..10"
    );
    let timeout = query_timeout(sql, timeout_ms)?;
    let control = Control::new(timeout);
    let _cancel = CancelOnDrop(control.clone());
    let resources = multimodal::Resources::new(data, fraud_data, control.clone(), false)?;
    let (ctx, _stats) = context(data, fraud_data, control);
    tokio::time::timeout(timeout,async {
        let start=Instant::now();
        let frame=multimodal::frame(ctx,resources.clone(),sql,params,false).await?;
        let planning_ms=start.elapsed().as_secs_f64()*1000.0;
        let mut trials=vec![];
        let mut expected=None;
        for _ in 0..=repeats {
            // Keep the provider warm but never reuse previous trials' query results.
            resources.vector_memo.lock().map_err(|_|anyhow::anyhow!("vector memo unavailable"))?.clear();
            let start=Instant::now();
            let rows=collect_sql(frame.clone().execute_stream().await?,100_000).await?;
            let elapsed_ms=start.elapsed().as_secs_f64()*1000.0;
            let mut keys=rows.as_array().context("benchmark expected a SQL row array")?.iter().map(serde_json::to_string).collect::<std::result::Result<Vec<_>,_>>()?;
            keys.sort_unstable();
            let digest=crate::model::hash(&serde_json::to_vec(&keys)?);
            ensure!(expected.as_ref().is_none_or(|previous|previous==&digest),"benchmark row multiset changed");
            expected=Some(digest);
            trials.push(serde_json::json!({"elapsed_ms":elapsed_ms,"rows":keys.len(),"cumulative_operators":resources.stats()}));
        }
        Ok(serde_json::json!({"planning_ms":planning_ms,"multiset_sha256":expected,"trials":trials}))
    }).await.context("SQL benchmark exceeded total deadline")?
}

fn result_columns(frame: &DataFrame) -> Result<Vec<String>> {
    let columns = frame
        .schema()
        .fields()
        .iter()
        .map(|field| field.name().clone())
        .collect::<Vec<_>>();
    ensure!(
        columns.iter().collect::<BTreeSet<_>>().len() == columns.len(),
        "SQL result contains duplicate column names; use aliases"
    );
    Ok(columns)
}

async fn collect_sql(
    mut stream: SendableRecordBatchStream,
    max_rows: usize,
) -> Result<serde_json::Value> {
    let mut rows = 0;
    let mut writer = datafusion::arrow::json::WriterBuilder::new()
        .with_explicit_nulls(true)
        .build::<_, datafusion::arrow::json::writer::JsonArray>(Vec::new());
    while let Some(batch) = stream.try_next().await? {
        rows += batch.num_rows();
        ensure!(
            rows <= max_rows,
            "SQL result exceeds {max_rows} rows; add a LIMIT"
        );
        writer.write(&batch)?;
        ensure!(
            writer.get_ref().len() <= 32 * 1024 * 1024,
            "SQL result exceeds 32 MiB; select fewer columns or add a LIMIT"
        );
    }
    writer.finish()?;
    Ok(serde_json::from_slice(&writer.into_inner())?)
}

fn read_only() -> SQLOptions {
    SQLOptions::new()
        .with_allow_ddl(false)
        .with_allow_dml(false)
        .with_allow_statements(false)
}
fn context(
    data: &Path,
    fraud_data: Option<&Path>,
    control: Control,
) -> (SessionContext, Arc<fraud::Counters>) {
    let ctx = SessionContext::new_with_config(SessionConfig::new().with_target_partitions(1));
    knowledge::register(&ctx, data, control.clone());
    let stats = Arc::new(fraud::Counters::default());
    if let Some(path) = fraud_data {
        fraud::register(&ctx, path, control, stats.clone());
    }
    (ctx, stats)
}

fn external(error: impl fmt::Display) -> DataFusionError {
    DataFusionError::Execution(error.to_string())
}
fn plan_error(message: &str) -> DataFusionError {
    DataFusionError::Plan(message.into())
}
fn integer(expr: &Expr, min: i64, max: i64, label: &str) -> DfResult<i64> {
    if let Expr::Literal(ScalarValue::Int64(Some(n), ..), _) = expr
        && (min..=max).contains(n)
    {
        return Ok(*n);
    }
    Err(DataFusionError::Plan(format!(
        "{label} must be an integer literal in {min}..{max}"
    )))
}

type Run = dyn Fn(Option<SendableRecordBatchStream>) -> SendableRecordBatchStream + Send + Sync;
struct Stage {
    apply_cost: Option<multimodal::ApplyCost>,
    native: Option<multimodal::relational::NativeQuery>,
    name: &'static str,
    detail: String,
    props: Arc<PlanProperties>,
    child: Option<Arc<dyn ExecutionPlan>>,
    run: Arc<Run>,
    metrics: Option<datafusion::physical_plan::metrics::ExecutionPlanMetricsSet>,
}
impl Stage {
    fn new(
        name: &'static str,
        detail: impl Into<String>,
        schema: SchemaRef,
        child: Option<Arc<dyn ExecutionPlan>>,
        run: impl Fn(Option<SendableRecordBatchStream>) -> SendableRecordBatchStream
        + Send
        + Sync
        + 'static,
    ) -> Arc<Self> {
        Arc::new(Self {
            name,
            detail: detail.into(),
            child,
            apply_cost: None,
            native: None,
            run: Arc::new(run),
            metrics: None,
            props: Arc::new(PlanProperties::new(
                EquivalenceProperties::new(schema),
                Partitioning::UnknownPartitioning(1),
                EmissionType::Incremental,
                Boundedness::Bounded,
            )),
        })
    }

    fn with_metrics(
        mut stage: Arc<Self>,
        metrics: datafusion::physical_plan::metrics::ExecutionPlanMetricsSet,
    ) -> Arc<Self> {
        Arc::get_mut(&mut stage)
            .expect("new stage must be unshared")
            .metrics = Some(metrics);
        stage
    }
}
impl fmt::Debug for Stage {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(&self.name, out)
    }
}
impl DisplayAs for Stage {
    fn fmt_as(&self, _: DisplayFormatType, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(out, "{}: {}", self.name, self.detail)
    }
}
impl ExecutionPlan for Stage {
    fn name(&self) -> &str {
        self.name
    }
    fn properties(&self) -> &Arc<PlanProperties> {
        &self.props
    }
    fn metrics(&self) -> Option<datafusion::physical_plan::metrics::MetricsSet> {
        self.metrics.as_ref().map(|metrics| metrics.clone_inner())
    }
    fn children(&self) -> Vec<&Arc<dyn ExecutionPlan>> {
        self.child.iter().collect()
    }
    fn with_new_children(
        self: Arc<Self>,
        mut children: Vec<Arc<dyn ExecutionPlan>>,
    ) -> DfResult<Arc<dyn ExecutionPlan>> {
        if children.len() != usize::from(self.child.is_some()) {
            return Err(plan_error("unexpected number of operator inputs"));
        }
        Ok(Arc::new(Self {
            name: self.name,
            detail: self.detail.clone(),
            props: self.props.clone(),
            child: children.pop(),
            apply_cost: self.apply_cost.clone(),
            native: self.native.clone(),
            run: self.run.clone(),
            metrics: self.metrics.clone(),
        }))
    }
    fn execute(
        &self,
        partition: usize,
        ctx: Arc<TaskContext>,
    ) -> DfResult<SendableRecordBatchStream> {
        if partition != 0 {
            return Err(external("specialized operator only supports partition 0"));
        }
        let input = self
            .child
            .as_ref()
            .map(|child| child.execute(0, ctx))
            .transpose()?;
        Ok((self.run)(input))
    }
}
#[derive(Debug)]
struct Provider(Arc<Stage>);
#[async_trait::async_trait]
impl TableProvider for Provider {
    fn schema(&self) -> SchemaRef {
        self.0.schema()
    }
    fn table_type(&self) -> TableType {
        TableType::Base
    }
    async fn scan(
        &self,
        _: &dyn Session,
        projection: Option<&Vec<usize>>,
        _: &[Expr],
        _: Option<usize>,
    ) -> DfResult<Arc<dyn ExecutionPlan>> {
        if let Some(indices) = projection {
            let schema = self.schema();
            let exprs = indices.iter().map(|&i| {
                let name = schema.field(i).name();
                (Arc::new(Column::new(name, i)) as _, name.clone())
            });
            Ok(Arc::new(ProjectionExec::try_new(exprs, self.0.clone())?))
        } else {
            Ok(self.0.clone())
        }
    }
}

struct Function<F>(F);
impl<F> fmt::Debug for Function<F> {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        out.write_str("SpecializedTableFunction")
    }
}
impl<F> TableFunctionImpl for Function<F>
where
    F: Fn(&[Expr]) -> DfResult<Arc<Stage>> + Send + Sync + 'static,
{
    fn call_with_args(&self, args: TableFunctionArgs<'_, '_>) -> DfResult<Arc<dyn TableProvider>> {
        Ok(Arc::new(Provider((self.0)(args.exprs())?)))
    }
}
fn table_function(
    ctx: &SessionContext,
    name: &str,
    create: impl Fn(&[Expr]) -> DfResult<Arc<Stage>> + Send + Sync + 'static,
) {
    ctx.register_udtf(name, Arc::new(Function(create)));
}

fn blocking_batches(
    input: SendableRecordBatchStream,
    schema: SchemaRef,
    process: impl Fn(RecordBatch) -> Result<RecordBatch> + Send + Sync + 'static,
) -> SendableRecordBatchStream {
    let process = Arc::new(process);
    Box::pin(RecordBatchStreamAdapter::new(
        schema,
        input.and_then(move |batch| {
            let process = process.clone();
            async move {
                tokio::task::spawn_blocking(move || process(batch))
                    .await
                    .map_err(external)?
                    .map_err(external)
            }
        }),
    ))
}
