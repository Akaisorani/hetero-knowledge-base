//! Bounded physical alternatives for correlated operators. The coefficients
//! are priors in microseconds, not observed timing or result limits.
use super::*;

#[derive(Clone, Debug, serde::Serialize)]
pub(in crate::unified) struct ApplyCost {
    pub batch: usize,
    pub fanout: u64,
    pub rounds: u64,
    pub constant: bool,
    pub startup: u64,
    pub per_key: u64,
    pub per_row: u64,
    pub basis: &'static str,
}

impl ApplyCost {
    pub(super) fn choose(resources: &Resources, op: &Operation, constant: bool) -> Self {
        let mut cap = 128;
        let mut c = Self {
            batch: BATCH_ROWS,
            fanout: 1,
            rounds: 1,
            constant,
            startup: 250,
            per_key: 6,
            per_row: 2,
            basis: "indexed lookup",
        };
        match op {
            Operation::Lookup(_) => {}
            Operation::Vector { k, text, .. } => {
                c.basis = "vector top-k";
                c.startup = 1800;
                c.per_key = if *text { 5500 } else { 80 };
                c.fanout = *k as u64;
                // Cap simultaneous embedding work and Arrow candidate buffers.
                cap = if *text { 32 } else { 64 };
            }
            Operation::Graph(g) => {
                let (fixture, reverse, depth, target) = g.shape();
                let profile = resources.degree.as_ref().filter(|_| fixture);
                let statistic = |name: &str| {
                    profile
                        .and_then(|v| v[name].as_u64())
                        .map(|n| n.clamp(1, 50000))
                };
                let degree = statistic(if reverse { "incoming" } else { "out" }).unwrap_or(6);
                let peak = statistic(if reverse { "max_in" } else { "max_out" });
                // ANY SHORTEST produces at most one record per reachable
                // vertex. Degree products badly overestimate small cyclic graphs.
                let ceiling = if g.frontier() {
                    statistic("vertices").unwrap_or(100000)
                } else {
                    100000
                };
                let reach = |d: u64| {
                    (1..=depth).fold(0u64, |n, _| {
                        n.saturating_add(1).saturating_mul(d).min(ceiling)
                    })
                };
                c.basis = if peak.is_some() {
                    "graph p95 degree"
                } else {
                    "graph prior"
                };
                c.startup = 2200;
                c.per_key = 12;
                c.rounds = if g.frontier() { depth as u64 } else { 1 };
                c.fanout = if target { 1 } else { reach(degree) };
                // Never enlarge a graph batch without a bounded peak degree.
                cap = if target {
                    BATCH_ROWS
                } else {
                    peak.map_or(32, |d| {
                        (MAX_BATCH_OUTPUT / (reach(d) as usize + 1)).clamp(1, 128)
                    })
                };
            }
        }
        if resources.strategy == ApplyStrategy::Scalar {
            c.batch = 1
        } else if resources.strategy == ApplyStrategy::Batched && !resources.explore {
            // The legacy comparison must respect the same peak-output bound.
            c.batch = BATCH_ROWS.min(cap);
        } else if resources.strategy == ApplyStrategy::Batched && resources.explore && !constant {
            // Compare request startup against rising working-set pressure.
            c.batch = [1, 4, 8, 16, 32, 64, 128]
                .into_iter()
                .filter(|&n| n <= cap)
                .min_by_key(|&n| {
                    let n = n as u64;
                    let calls = 1024u64.div_ceil(n);
                    let spill = (n * c.fanout).saturating_sub(32768);
                    calls * (c.startup * c.rounds + spill * spill / 2048)
                })
                .unwrap_or(1);
        }
        c
    }
}
