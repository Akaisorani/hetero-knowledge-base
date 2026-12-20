//! Bounded connected-subset enumeration. Stop at non-inner joins, expressions,
//! opaque inputs, and missing statistics. A native island is costed once at
//! its output boundary, not as a series of remote table downloads.
use super::*;
use datafusion::logical_expr::{Join, JoinConstraint, Projection};
use kb_engine_sdk::OptimizerProfile;

#[derive(Clone)]
struct Alternative {
    plan: Arc<LogicalPlan>,
    rows: f64,
    total: f64,
    boundary: f64,
    site: Option<Source>,
    link: (f64, f64),
    ndv: HashMap<LogicalColumn, f64>,
}
type Edge = (LogicalColumn, LogicalColumn);

fn leaf(plan: &LogicalPlan) -> Option<Alternative> {
    let line = lineage(plan)?;
    let mut node = plan;
    let mut factor = 1.;
    let scan = loop {
        match node {
            LogicalPlan::SubqueryAlias(v) => node = &v.input,
            LogicalPlan::Projection(v) => node = &v.input,
            LogicalPlan::Filter(v) => {
                factor *= 0.25;
                node = &v.input;
            }
            LogicalPlan::TableScan(v) => break v,
            _ => return None,
        }
    };
    let t = native_table(scan)?;
    let OptimizerProfile {
        rows,
        scan_us,
        rtt_us,
        bandwidth_mib_s,
        keys,
        ..
    } = t.optimizer?;
    let rows = rows as f64 * factor;
    let link = (rtt_us as f64, bandwidth_mib_s as f64 * 1.048576);
    let boundary = link.0 + rows * line.columns.len() as f64 * 8. / link.1;
    let ndv = plan
        .schema()
        .columns()
        .into_iter()
        .zip(line.columns)
        .filter_map(|(c, name)| Some((c, (keys.get(&name?)?.distinct as f64).min(rows))))
        .collect();
    Some(Alternative {
        plan: Arc::new(plan.clone()),
        rows,
        total: scan_us as f64 + boundary,
        boundary,
        site: Some(compile(plan, &mut vec![])?.source),
        link,
        ndv,
    })
}
fn collect(plan: &LogicalPlan, leaves: &mut Vec<Alternative>, edges: &mut Vec<Edge>) -> Option<()> {
    if leaves.len() >= 6 {
        return None;
    }
    if let LogicalPlan::Join(j) = plan {
        if j.join_type != JoinType::Inner
            || j.join_constraint != JoinConstraint::On
            || j.on.is_empty()
            || j.filter.is_some()
            || j.null_equality != NullEquality::NullEqualsNothing
        {
            return None;
        }
        for (x, y) in &j.on {
            let (Expr::Column(x), Expr::Column(y)) = (x, y) else {
                return None;
            };
            if x.relation.is_none() || y.relation.is_none() {
                return None;
            }
            edges.push((x.clone(), y.clone()));
        }
        collect(&j.left, leaves, edges)?;
        collect(&j.right, leaves, edges)
    } else if let LogicalPlan::Projection(p) = plan
        && matches!(p.input.as_ref(), LogicalPlan::Join(_))
        && p.expr.iter().all(|e| matches!(e, Expr::Column(_)))
    {
        collect(&p.input, leaves, edges)
    } else {
        leaves.push(leaf(plan)?);
        Some(())
    }
}
fn combine(a: &Alternative, b: &Alternative, edges: &[Edge]) -> Option<Alternative> {
    let mut on = vec![];
    let mut denom = 1_f64;
    for (x, y) in edges {
        let (x, y) = if a.plan.schema().has_column(x) && b.plan.schema().has_column(y) {
            (x, y)
        } else if b.plan.schema().has_column(x) && a.plan.schema().has_column(y) {
            (y, x)
        } else {
            continue;
        };
        denom = denom.max(a.ndv.get(x)?.max(*b.ndv.get(y)?));
        on.push((Expr::Column(x.clone()), Expr::Column(y.clone())));
    }
    if on.is_empty() {
        return None;
    }
    let plan = Arc::new(LogicalPlan::Join(
        Join::try_new(
            a.plan.clone(),
            b.plan.clone(),
            on,
            None,
            JoinType::Inner,
            JoinConstraint::On,
            NullEquality::NullEqualsNothing,
            false,
        )
        .ok()?,
    ));
    let rows = (a.rows * b.rows / denom).max(1.);
    let mut ndv = a.ndv.clone();
    ndv.extend(b.ndv.clone());
    for n in ndv.values_mut() {
        *n = n.min(rows);
    }
    let native = a.site == b.site
        && a.site
            .as_ref()
            .is_some_and(|s| s.supports(Capability::SameConnectionInnerEquiJoin));
    let mut total = a.total + b.total + (a.rows + b.rows + rows) * 0.08;
    let mut boundary = 0.;
    if native {
        boundary = a.link.0 + rows * plan.schema().fields().len() as f64 * 8. / a.link.1;
        total += boundary - a.boundary - b.boundary;
    }
    Some(Alternative {
        plan,
        rows,
        total,
        boundary,
        link: a.link,
        site: if native { a.site.clone() } else { None },
        ndv,
    })
}
fn freeze(plan: &LogicalPlan) -> Option<LogicalPlan> {
    let mut params = vec![];
    if let Some(fragment) = compile(plan, &mut params) {
        let query = NativeQuery {
            source: fragment.source,
            sql: fragment.sql,
            params,
            lineage: lineage(plan),
        };
        return Some(LogicalPlan::Extension(Extension {
            node: Arc::new(NativePlan {
                query,
                schema: plan.schema().clone(),
            }),
        }));
    }
    let LogicalPlan::Join(j) = plan else {
        return None;
    };
    let mut j = j.clone();
    j.left = Arc::new(freeze(&j.left)?);
    j.right = Arc::new(freeze(&j.right)?);
    Some(LogicalPlan::Join(j))
}

pub(super) fn enumerate(plan: &LogicalPlan) -> Option<LogicalPlan> {
    let (mut leaves, mut edges) = (vec![], vec![]);
    collect(plan, &mut leaves, &mut edges)?;
    if leaves.len() < 3 {
        return None;
    }
    let n = 1usize << leaves.len();
    let mut best = vec![None; n];
    for (i, v) in leaves.into_iter().enumerate() {
        best[1 << i] = Some(v);
    }
    for mask in 3..n {
        let mut sub = (mask - 1) & mask;
        while sub > 0 {
            let rem = mask ^ sub;
            if sub < rem
                && let (Some(a), Some(b)) = (&best[sub], &best[rem])
                && let Some(v) = if a.rows <= b.rows {
                    combine(a, b, &edges)
                } else {
                    combine(b, a, &edges)
                }
                && best[mask].as_ref().is_none_or(|old| old.total > v.total)
            {
                best[mask] = Some(v);
            }
            sub = (sub - 1) & mask;
        }
    }
    let best = best.pop()??;
    let cols = plan
        .schema()
        .columns()
        .into_iter()
        .map(Expr::Column)
        .collect();
    let restored =
        LogicalPlan::Projection(Projection::try_new(cols, Arc::new(freeze(&best.plan)?)).ok()?);
    (restored.schema().as_ref() == plan.schema().as_ref()).then_some(restored)
}
