//! A planning contract, never an additional source of user-visible facts.
use serde_json::{Value, json};

pub(super) struct Strategy {
    pub hint: Value,
    graph: bool,
    candidates: bool,
    global: bool,
    citations: bool,
    peak: bool,
    binary: bool,
    money: bool,
    unrequested_flags: Vec<String>,
    output_width: Option<usize>,
}

impl Strategy {
    pub fn for_question(question: &str) -> Self {
        let q = question.to_lowercase();
        let has = |words: &[&str]| words.iter().any(|w| q.contains(w));
        let graph = has(&[
            "graph_table",
            "最短路径",
            "shortest path",
            "两跳",
            "2跳",
            "two-hop",
            "two hops",
        ]);
        let candidates = has(&[
            "向量检索候选",
            "vector_table",
            "semantic shortlist",
            "vector candidates",
            "向量候选",
        ]);
        let global = !candidates
            && has(&[
                "全表",
                "全国所有",
                "所有地区",
                "across all",
                "entire table",
                "global maximum",
                "whole table",
            ]);
        let citations = has(&[
            "object_id",
            "引用原文",
            "带引用",
            "cite the source",
            "with citations",
        ]);
        let focus = question
            .split_inclusive(['?', '？', '。'])
            .next()
            .unwrap_or(question);
        let focus_lower = focus.to_lowercase();
        let peak = ["highest", "largest", "maximum", "最贵", "最高", "最大"]
            .iter()
            .any(|w| focus_lower.contains(w));
        let binary = has(&["0/1", "binary flag", "布尔标志"]);
        let money = has(&["cents", "分为单位"])
            && [
                "money", "cost", "expense", "spent", "price", "dollar", "金额", "费用",
            ]
            .iter()
            .any(|n| focus_lower.contains(n));
        // User-declared schema glossary, e.g. "ready, active are 0/1 flags".
        // Never treat a category in the glossary as a requested predicate.
        let unrequested_flags = q
            .split(['.', '?', '。', '？'])
            .filter_map(|s| s.trim().strip_suffix(" are 0/1 flags"))
            .flat_map(|s| s.split(','))
            .map(str::trim)
            .filter(|name| {
                !name.is_empty()
                    && name.bytes().all(|c| c.is_ascii_alphabetic() || c == b'_')
                    && !focus_lower.contains(&name.replace('_', " "))
            })
            .map(str::to_owned)
            .collect();
        let mut steps = Vec::new();
        if money {
            steps.push("A monetary amount must come from the money column (e.g. *_cents), never a category indicator. For a date-only question include all categories. If asked for major currency units, use CAST(SUM(measure) AS DOUBLE) / 100.0 with the actual measure. Keep fractional amounts. Never cast the result to integer.");
        }
        if focus_lower.contains("how many") || focus_lower.contains("多少") {
            steps.push("Pick a counting grain. Unless explicitly counting distinct entities, count qualifying rows with COUNT(*). Never invent identifiers by concatenating columns. Use DISTINCT only on an actual entity key.");
        }
        if peak {
            steps.push("For an individual maximum use MAX or ORDER BY descending. SUM alone cannot compute a maximum. Group first only when comparing group totals.");
        }
        if binary {
            steps.push("Binary indicator columns are 0/1. Test the desired value (=1 or =0), not IS NOT NULL. Only constrain flags explicitly relevant to the focus.");
        }
        if candidates {
            steps.push("Start with VECTOR_TABLE using the requested TOP. Preserve rank and join current objects by object_id. Do not expand beyond the requested candidates.");
        }
        if graph {
            steps.push("Use directed GRAPH_TABLE, bind each distinct start key. For shortest distance use ANY SHORTEST and retain seed, endpoint and hop count, then deduplicate per seed before joining facts.");
        }
        if global {
            steps.push("Compute on the full eligible population. No semantic shortlist before ranking. Attach evidence after ranking.");
        }
        steps.push("Use only sources and filters required by the actual question. Schema definitions, examples and unit conventions do NOT add tasks or filters. Aggregate facts at their original grain before a fan-out join. For integer minor units sum first then divide by a floating point factor e.g. 100.0. Use BIGINT, DOUBLE or VARCHAR for SQL types.");
        if citations {
            steps.push("Return verified current object_id and file_version, not a fabricated reference. Do not multiply sums by the number of chunks.");
        }
        let output_width = ["依次返回", "依次给出", "仅返回"]
            .into_iter()
            .find_map(|word| question.rsplit_once(word))
            .map(|(_, tail)| tail.trim().trim_end_matches(['。', '！', '？']))
            .filter(|tail| tail.contains('、') && !tail.contains(['。', '，', ',', '（', '(']))
            .map(|tail| tail.split('、').count());
        if output_width.is_some() {
            steps.push("Project only the explicitly requested fields, in the exact order specified. Keep other join keys, filenames, ranks and metadata internal.");
        }
        let hint = json!({"scope":if candidates{"semantic_candidates"}else if global{"full_relation"}else{"as_requested"},
          "output_column_count":output_width,"focus":focus,"steps":steps,"graph":graph,"citations":citations});
        Self {
            hint,
            graph,
            candidates,
            global,
            citations,
            peak,
            binary,
            money,
            unrequested_flags,
            output_width,
        }
    }

    // Treat linguistic heuristics as guidance, not an authorization check.
    // Inspect the compiled operators instead of searching the SQL for keywords.
    pub fn check_sql(&self, sql: &str) -> Option<&'static str> {
        let sql = sql
            .to_lowercase()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        if self.money
            && sql.contains("/ 100")
            && [" as integer)", " as bigint)", " as int)", "::int"]
                .iter()
                .any(|part| sql.contains(part))
        {
            return Some(
                "Preserve fractional currency when converting minor units. Use CAST(aggregate AS DOUBLE) / 100.0 without integer conversion.",
            );
        }
        if self.money && (sql.contains("sum(") || sql.contains("max(")) && !sql.contains("cent") {
            return Some(
                "Check the monetary measure. Aggregate the amount expressed in cents, not a flag. Use a relevant category only as a predicate.",
            );
        }
        if self.money
            && let Some((_, predicates)) = sql.split_once(" where ")
            && predicates
                .split(|ch: char| !ch.is_alphanumeric() && ch != '_')
                .any(|w| self.unrequested_flags.iter().any(|f| f == w))
        {
            return Some(
                "A glossary flag was added as a filter. Remove unrelated predicates unless the question requires that category. For date-only totals keep only the date predicate.",
            );
        }
        if self.peak && sql.contains("sum(") && !sql.contains("max(") && !sql.contains("order by") {
            return Some(
                "The question asks for a maximum. Check the aggregation grain. Avoid unrequested category filters and preserve fractional units.",
            );
        }
        if sql.contains("count(distinct") && (sql.contains("||") || sql.contains("concat(")) {
            return Some(
                "Concatenating attributes may collapse separate events. Use the true entity key or count rows for an event count.",
            );
        }
        if self.binary && sql.contains(" is not null") {
            return Some(
                "Check each binary indicator in the WHERE clause. IS NOT NULL includes zero and one. Use equality for positive flags.",
            );
        }
        None
    }
    pub fn check_width(&self, width: usize) -> Option<&'static str> {
        self.output_width.is_some_and(|n| n!=width).then_some("Wrong number of projected columns. Follow output_column_count and the explicit return list. Do not add filenames, ranks or any internal columns.")
    }
    pub fn mismatch(&self, physical: &str) -> Option<&'static str> {
        let vector = physical.contains("VectorApplyExec");
        if self.graph && !physical.contains("GraphApplyExec") {
            return Some(
                "The requested graph traversal is absent. Check the graph catalog and direction.",
            );
        }
        if self.candidates && !vector {
            return Some(
                "The requested semantic shortlist is absent. Use VECTOR_TABLE before ranking.",
            );
        }
        if self.global && vector {
            return Some(
                "Make sure global ranking covers every eligible row before any vector step.",
            );
        }
        if self.citations && !physical.contains("current_objects") {
            return Some("Use knowledge.current_objects for current source evidence and version.");
        }
        None
    }
}

#[test]
fn scopes_are_distinct() {
    let amount = Strategy::for_question(
        "Total expense for yesterday? Units cents. travel, tax are 0/1 flags.",
    );
    assert!(amount.check_sql("SELECT SUM(travel) FROM t").is_some());
    assert!(
        amount
            .check_sql("SELECT SUM(cost_cents) FROM t WHERE travel=1")
            .is_some()
    );
    assert!(
        amount
            .check_sql("SELECT SUM(cost_cents) FROM t WHERE day_id=$1")
            .is_none()
    );
    assert!(
        amount
            .check_sql("SELECT CAST(SUM(cost_cents) / 100.0 AS INTEGER) FROM t")
            .is_some()
    );
    let fields = Strategy::for_question("仅依次返回地区编号、增长金额、object_id、file_version。");
    assert!(fields.check_width(5).is_some() && fields.check_width(4).is_none());
    let s = Strategy::for_question("只在向量检索候选中，按全表合计列出前五名，回读 object_id");
    assert!(s.candidates && !s.global && s.citations);
    assert!(
        s.mismatch("VectorApplyExec knowledge.current_objects")
            .is_none()
    );
    assert!(
        Strategy::for_question("两跳图上的人")
            .mismatch("VectorApplyExec")
            .is_some()
    );
    assert!(
        Strategy::for_question("全表销售排名")
            .mismatch("AggregateExec")
            .is_none()
    );
}
