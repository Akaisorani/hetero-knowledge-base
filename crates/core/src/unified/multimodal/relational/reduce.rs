//! Compare raw and grouped transfers under an inner join. Preserve multiplicity
//! by retaining the outer aggregate. Never infer uniqueness on the other input.
use super::*;

pub(super) fn partial(plan: &LogicalPlan) -> Option<LogicalPlan> {
    let LogicalPlan::Aggregate(agg) = plan else {
        return None;
    };
    let mut metrics = vec![];
    for expression in &agg.aggr_expr {
        let Expr::AggregateFunction(func) = expression else {
            return None;
        };
        let op = func.func.name();
        let p = &func.params;
        if !matches!(op, "sum" | "max" | "min")
            || p.distinct
            || p.filter.is_some()
            || !p.order_by.is_empty()
            || p.null_treatment.is_some()
        {
            return None;
        }
        let [Expr::Column(metric)] = p.args.as_slice() else {
            return None;
        };
        if metric.relation.is_none()
            || agg
                .group_expr
                .iter()
                .any(|e| !matches!(e,Expr::Column(c) if c!=metric && c.relation.is_some()))
        {
            return None;
        }
        metrics.push((metric, op));
    }
    let metric = metrics.first()?.0;
    let (project, input) = match agg.input.as_ref() {
        LogicalPlan::Projection(proj) if proj.expr.iter().all(|e| matches!(e, Expr::Column(_))) => {
            (Some(proj), proj.input.as_ref())
        }
        other => (None, other),
    };
    let LogicalPlan::Join(join) = input else {
        return None;
    };
    if join.join_type != JoinType::Inner
        || join.on.is_empty()
        || join.filter.is_some()
        || join.null_equality != NullEquality::NullEqualsNothing
    {
        return None;
    }
    let left = join.left.schema().has_column(metric);
    let fact = if left { &join.left } else { &join.right };
    // Expressions of grouping keys remain constant within each partial
    // group. Inspect both sides, including casts inserted by the analyzer.
    fn key(expr: &Expr, schema: &DFSchema, metric: &datafusion::common::Column) -> bool {
        match expr {
            Expr::Column(c) => c != metric && c.relation.is_some() && schema.has_column(c),
            Expr::Literal(..) => true,
            Expr::Cast(c) => key(&c.expr, schema, metric),
            Expr::ScalarFunction(f) if f.func.name() == "concat" => {
                f.args.iter().all(|e| key(e, schema, metric))
            }
            _ => false,
        }
    }
    let mut ops = HashMap::new();
    for (metric, op) in metrics {
        for (a, b) in &join.on {
            if !key(a, join.left.schema(), metric) || !key(b, join.right.schema(), metric) {
                return None;
            }
        }
        let idx = fact.schema().index_of_column(metric).ok()?;
        // Two different aggregates over a single input column require
        // separate output slots. Keep the original plan in that case.
        if ops.insert(idx, op).is_some() {
            return None;
        }
    }
    let mut scan = fact.as_ref();
    let mut filtered = false;
    let table = loop {
        match scan {
            LogicalPlan::SubqueryAlias(a) => scan = &a.input,
            LogicalPlan::Projection(a) => scan = &a.input,
            LogicalPlan::Filter(a) => {
                filtered = true;
                scan = &a.input
            }
            LogicalPlan::TableScan(s) if s.fetch.is_none() => break native_table(s)?,
            _ => return None,
        }
    };
    if table.source.dialect != Dialect::Postgres || table.source.capabilities.is_some() {
        return None;
    }
    let profile = table.optimizer?;
    let mut line = lineage(fact)?;
    for &i in ops.keys() {
        line.columns[i] = None;
    }
    let mut groups = vec![];
    let mut ndv = 1u64;
    for (i, col) in line.columns.iter().enumerate() {
        if !ops.contains_key(&i) {
            let stat = profile.keys.get(col.as_ref()?)?;
            ndv = ndv.saturating_mul(stat.distinct.saturating_add(1));
            groups.push(format!("q.c{i}"));
        }
    }
    let rows = profile.rows as f64 * if filtered { 0.25 } else { 1. };
    let per_row =
        line.columns.len() as f64 * 8. / (profile.bandwidth_mib_s as f64 * 1.048576) + 0.1;
    let raw = rows * per_row;
    let grouped = ndv as f64 * per_row + profile.scan_us as f64 * 0.4;
    if groups.is_empty() || grouped >= raw || rows < 1024. {
        return None;
    }
    let mut params = vec![];
    let f = compile(fact, &mut params)?;
    let select = projection((0..line.columns.len()).map(|i| {
        if let Some(op) = ops.get(&i) {
            format!("CAST({}(q.c{i}) AS BIGINT)", op.to_ascii_uppercase())
        } else {
            format!("q.c{i}")
        }
    }));
    let sql = format!(
        "SELECT {select} FROM ({}) AS q GROUP BY {}",
        f.sql,
        groups.join(", ")
    );
    let query = NativeQuery {
        source: f.source,
        sql,
        params,
        lineage: Some(line),
    };
    let inner = Arc::new(LogicalPlan::Extension(Extension {
        node: Arc::new(NativePlan {
            query,
            schema: fact.schema().clone(),
        }),
    }));
    let mut join = join.clone();
    if left {
        join.left = inner
    } else {
        join.right = inner
    }
    let mut child = Arc::new(LogicalPlan::Join(join));
    if let Some(p) = project {
        let mut p = p.clone();
        p.input = child;
        child = Arc::new(LogicalPlan::Projection(p));
    }
    let mut output = agg.clone();
    output.input = child;
    Some(LogicalPlan::Aggregate(output))
}
