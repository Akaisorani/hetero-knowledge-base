//! Synthetic indexing fixture; not the production planner.
use std::collections::{BTreeMap, BTreeSet};

/// Stable IDs are bound once per batch, not once per graph edge.
pub fn bind_parameters(ids: &[&str]) -> Vec<String> {
    ids.iter().map(|id| id.to_string()).collect::<BTreeSet<_>>().into_iter().collect()
}

/// Deduplicate within each root while retaining shared neighbours across roots.
pub fn group_by_root(edges: &[(&str, &str)]) -> BTreeMap<String, BTreeSet<String>> {
    let mut grouped = BTreeMap::new();
    for (root, neighbour) in edges {
        grouped.entry(root.to_string()).or_insert_with(BTreeSet::new).insert(neighbour.to_string());
    }
    grouped
}
