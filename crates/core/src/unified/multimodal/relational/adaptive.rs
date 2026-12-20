//! Re-plan eligible hash-join boundaries once actual distinct keys are known.
//! No probe results escape before the decision; the original join keeps bag
//! semantics, projections, residual predicates and SQL NULL handling.
use super::*;
use arrow_array::Array;
use datafusion::{
    common::tree_node::TreeNode,
    physical_plan::{ExecutionPlanProperties, joins::HashJoinExec},
};
use kb_engine_sdk::{KeyProfile, OptimizerProfile};
use std::sync::Mutex;
type Plan = Arc<dyn ExecutionPlan>;
const MAX_BYTES: usize = 8 * 1024 * 1024;
const MAX_ROWS: usize = 65536;

#[derive(Debug, Clone)]
struct Target {
    side: usize,
    driver_key: usize,
    remote_key: usize,
    query: NativeQuery,
    profile: OptimizerProfile,
    key: KeyProfile,
    width: usize,
}

impl Target {
    fn candidate(
        plan: &Plan,
        side: usize,
        driver_key: usize,
        remote_key: usize,
        registry: &Registry,
    ) -> Option<Self> {
        let mut leaf = plan;
        while leaf.name() == "CooperativeExec" && leaf.children().len() == 1 {
            leaf = leaf.children()[0];
        }
        let query = leaf.downcast_ref::<Stage>()?.native.as_ref()?;
        if !query.source.supports(Capability::ParameterizedKeys)
            || !query.source.supports(Capability::IntegerFilter)
        {
            return None;
        }
        let schema = plan.schema();
        let lineage = query.lineage.as_ref()?;
        let name = lineage.columns.get(remote_key)?.as_ref()?;
        let mut registrations = registry
            .tables
            .values()
            .filter(|t| t.source == query.source && t.name == lineage.table);
        let table = registrations.next()?;
        if registrations.next().is_some() {
            return None;
        }
        let profile = table.optimizer.as_ref()?;
        let key = profile.keys.get(name)?;
        if !key.allow_bind {
            return None;
        }
        Some(Self {
            side,
            driver_key,
            remote_key,
            query: query.clone(),
            profile: profile.clone(),
            key: key.clone(),
            width: schema.fields().len() * 8,
        })
    }
    fn costs(&self, keys: usize) -> (f64, f64) {
        let p = &self.profile;
        let n = keys as f64;
        let bytes = p.rows as f64 * self.width as f64;
        let fraction = (n / self.key.distinct as f64).min(1.);
        let link = p.bandwidth_mib_s as f64 * 1.048576;
        let scan = p.scan_us as f64;
        let lookup = self
            .key
            .lookup_us
            .map_or(scan, |u| (n * u as f64).min(scan))
            // Avoid paying to bind every distinct value even if per-key
            // estimates come from warm single-row probes.
            .max(scan * fraction);
        // One native request either way. Account for bind payload and parsing.
        let base = p.rtt_us as f64;
        (
            base + scan + bytes / link,
            base + lookup + (bytes * fraction + 16. * n) / link + 2. * n,
        )
    }
}

#[derive(Debug)]
struct Adaptive {
    join: Plan,
    target: Target,
    registry: Arc<Registry>,
    control: Control,
    counts: Arc<Counters>,
}

pub(in crate::unified::multimodal) fn optimize(
    plan: Plan,
    resources: &Resources,
) -> DfResult<Plan> {
    plan.transform_up(|node| {
        let Some(join) = node.downcast_ref::<HashJoinExec>() else {
            return Ok(Transformed::no(node));
        };
        let children = node.children();
        if join.join_type() != &JoinType::Inner
            || join.null_equality() != NullEquality::NullEqualsNothing
            || join.on().len() != 1
            || children
                .iter()
                .any(|p| p.output_partitioning().partition_count() != 1)
        {
            return Ok(Transformed::no(node));
        }
        let (a, b) = &join.on()[0];
        let (Some(a), Some(b)) = (a.downcast_ref::<Column>(), b.downcast_ref::<Column>()) else {
            return Ok(Transformed::no(node));
        };
        let (i, j) = (a.index(), b.index());
        if children[0].schema().field(i).data_type() != &DataType::Int64
            || children[1].schema().field(j).data_type() != &DataType::Int64
        {
            return Ok(Transformed::no(node));
        }
        let best = [
            Target::candidate(children[0], 0, j, i, &resources.registry),
            Target::candidate(children[1], 1, i, j, &resources.registry),
        ]
        .into_iter()
        .flatten()
        .max_by(|a, b| {
            let savings = |t: &Target| {
                let (full, bind) = t.costs(1);
                full - bind
            };
            savings(a).total_cmp(&savings(b))
        });
        let Some(target) = best else {
            return Ok(Transformed::no(node));
        };
        Ok(Transformed::yes(Arc::new(Adaptive {
            join: node,
            target,
            registry: resources.registry.clone(),
            control: resources.control.clone(),
            counts: resources.relation_stats.clone(),
        }) as Plan))
    })
    .map(|t| t.data)
}
impl DisplayAs for Adaptive {
    fn fmt_as(&self, mode: DisplayFormatType, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let t = &self.target;
        write!(
            f,
            "AdaptiveKeyJoinExec: target={} c{}, rows={}, ndv={}, max_keys={}, scan vs bind; ",
            t.query.source.connection,
            t.remote_key,
            t.profile.rows,
            t.key.distinct,
            t.profile.max_bind_keys
        )?;
        self.join.fmt_as(mode, f)
    }
}
impl ExecutionPlan for Adaptive {
    fn name(&self) -> &str {
        "AdaptiveKeyJoinExec"
    }
    fn properties(&self) -> &Arc<PlanProperties> {
        self.join.properties()
    }
    fn children(&self) -> Vec<&Plan> {
        self.join.children()
    }
    fn with_new_children(self: Arc<Self>, children: Vec<Plan>) -> DfResult<Plan> {
        // Bindings belong to the original probe, never reuse after a rewrite.
        self.join.clone().with_new_children(children)
    }
    fn execute(
        &self,
        partition: usize,
        ctx: Arc<TaskContext>,
    ) -> DfResult<SendableRecordBatchStream> {
        if partition != 0 {
            return Err(plan_error("adaptive join requires one partition"));
        }
        let t = self.target.clone();
        let join = self.join.clone();
        let control = self.control.clone();
        let registry = self.registry.clone();
        let counts = self.counts.clone();
        let run = async move {
            let mut children: Vec<Plan> = join.children().into_iter().cloned().collect();
            let driver = 1 - t.side;
            let mut input = children[driver].execute(0, ctx.clone())?;
            let mut prefix = Vec::new();
            let mut keys = BTreeSet::new();
            let (mut bytes, mut rows) = (0, 0);
            let mut complete = true;
            while let Some(batch) = input.try_next().await? {
                if control.stopped() {
                    return Err(external("adaptive join cancelled"));
                }
                bytes += batch.get_array_memory_size();
                rows += batch.num_rows();
                let col = batch
                    .column(t.driver_key)
                    .as_any()
                    .downcast_ref::<Int64Array>()
                    .ok_or_else(|| plan_error("expected BIGINT key"))?;
                for key in col.iter().flatten() {
                    keys.insert(key);
                    if keys.len() > t.profile.max_bind_keys as usize {
                        break;
                    }
                }
                prefix.push(Ok(batch));
                if bytes > MAX_BYTES
                    || rows > MAX_ROWS
                    || keys.len() > t.profile.max_bind_keys as usize
                {
                    complete = false;
                    break;
                }
            }
            let (full, bind) = t.costs(keys.len());
            let mode = if !complete {
                "budget_scan"
            } else if keys.is_empty() {
                "empty"
            } else if bind >= full {
                "cost_scan"
            } else {
                "bind"
            };
            let payload = if mode == "bind" { keys.len() * 8 } else { 0 };
            let log = json!({
                "target":t.query.source.connection,
                "strategy":mode,
                "sample_rows":rows,
                "distinct_keys":keys.len(),
                "complete":complete,
                "estimated_scan_us":full.round(),
                "estimated_bind_us":bind.round(),
                "bind_values_bytes":payload
            });
            if let Ok(mut trace) = counts.decisions.lock()
                && trace.len() < 128
            {
                trace.push(log);
            }
            if mode == "empty" {
                return Ok(Box::pin(RecordBatchStreamAdapter::new(
                    join.schema(),
                    stream::empty(),
                )) as SendableRecordBatchStream);
            }
            if mode == "bind" {
                let mut q = t.query;
                let placeholders = keys
                    .iter()
                    .map(|k| {
                        q.params.push(Some(*k));
                        q.source.dialect.parameter(q.params.len())
                    })
                    .collect::<Vec<_>>()
                    .join(",");
                q.sql = format!(
                    "SELECT * FROM ({}) AS k WHERE k.c{} IN ({placeholders})",
                    q.sql, t.remote_key
                );
                children[t.side] =
                    registry.execution(q, children[t.side].schema(), control, counts, true)?;
            }
            let schema = input.schema();
            let replay = Mutex::new(Some(RecordBatchStreamAdapter::new(
                schema.clone(),
                stream::iter(prefix).chain(input),
            )));
            let err_schema = schema.clone();
            children[driver] = Stage::new(
                "KeyReplayExec",
                "bounded driver",
                schema,
                None,
                move |_| match replay.lock().ok().and_then(|mut r| r.take()) {
                    Some(stream) => Box::pin(stream),
                    None => Box::pin(RecordBatchStreamAdapter::new(
                        err_schema.clone(),
                        stream::once(async { Err(plan_error("driver replay already consumed")) }),
                    )),
                },
            );
            join.with_new_children(children)?.execute(0, ctx)
        };
        let stream = stream::once(run).try_flatten();
        Ok(Box::pin(RecordBatchStreamAdapter::new(
            self.schema(),
            stream,
        )))
    }
}
