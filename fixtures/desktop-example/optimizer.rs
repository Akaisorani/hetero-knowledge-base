/// A tiny example of comparing the estimated costs of two SQL Server join plans.
fn choose_join_plan(left_cost: u64, right_cost: u64) -> &'static str {
    if left_cost <= right_cost { "left-first" } else { "right-first" }
}
