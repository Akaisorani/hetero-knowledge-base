use super::*;

fn ledger() -> View {
    let csv = "单号,区域,状态,金额
001,华南,撤销,2000.00
002,华南,完成,100.00
003,华北,完成,-30.20
004,华南,完成,-1.50
004,华南,完成,-1.50
006,华南,,30.00
007,华北,完成,
";
    let sheets = parse("csv", csv.as_bytes(), csv).unwrap();
    View::new(&sheets[0]).unwrap()
}

fn check(q: &str, count: i64, total: &str, params: Value) -> Value {
    let view = ledger().report(q, false).unwrap();
    let lines = view["lines"]
        .as_array()
        .unwrap_or_else(|| panic!("{q}: {view}"));
    assert!(
        lines[0]
            .as_str()
            .unwrap()
            .ends_with(&format!(" · {count} 行")),
        "{q}: {lines:?}"
    );
    assert!(
        lines.iter().any(|l| l
            .as_str()
            .unwrap()
            .starts_with(&format!("金额 · 合计 {total} ·"))),
        "{q}: {lines:?}"
    );
    assert_eq!(view["params"], params);
    assert_eq!(view["matched_rows"], count);
    for statement in view["sql"].as_array().unwrap() {
        let sql = statement.as_str().unwrap();
        assert!(sql.contains("FROM records WHERE "), "{q}: {sql}");
        assert_eq!(sql.matches('?').count(), params.as_array().unwrap().len());
        assert!(!sql.contains("撤销"));
    }
    view
}

#[test]
fn exclusion_preserves_missing_categories_and_duplicate_transactions() {
    for q in [
        "排除撤销，金额合计是多少？",
        "剔除状态为撤销后金额总额",
        "状态不等于撤销的金额总和",
        "除了撤销之外金额合计",
        "除状态为撤销外的金额合计",
        "未撤销的金额合计",
        "非撤销记录金额合计",
    ] {
        let view = check(q, 6, "96.80", json!(["撤销"]));
        assert_eq!(view["conditions"], json!(["状态≠撤销（含空值）"]));
        assert!(view["lines"].to_string().contains("非空 5 · 空 1"));
    }
    let v = check(
        "华南排除撤销后金额合计",
        4,
        "127.00",
        json!(["华南", "撤销"]),
    );
    assert!(!v["lines"].to_string().contains("华北"));
}

#[test]
fn fixed_point_comparisons_scope_every_aggregate() {
    check("金额为100的笔数", 1, "100.00", json!(["10000"]));
    check("金额大于100的笔数", 1, "2000.00", json!(["10000"]));
    check("金额为负的笔数和金额合计", 3, "-33.20", json!(["0"]));
    check(
        "金额>=-1.50且金额小于0的合计",
        2,
        "-3.00",
        json!(["-150", "0"]),
    );
    check("金额超过2000的合计", 0, "NULL", json!(["200000"]));
    let v = check(
        "华南且状态不为撤销且金额<0的最高金额",
        2,
        "-3.00",
        json!(["华南", "撤销", "0"]),
    );
    assert!(v["lines"].to_string().contains("状态 · 去重计数 1"));
    assert!(v["lines"].to_string().contains("金额最大 · #5"));
    assert!(v["lines"].to_string().contains("金额最大 · #6"));
}

#[test]
fn unsupported_and_partial_conditions_never_return_unfiltered_totals() {
    let view = ledger();
    for q in [
        "状态为待审的金额合计",
        "排除待审的金额合计",
        "上月到本月金额合计",
        "华南排除撤销后金额>0.001的合计",
        "华南金额大于的总额",
        "华南金额>1万元的合计",
        "华南或华北排除撤销后的金额合计",
        "排除撤销和完成的金额合计",
        "排除状态不为撤销的金额合计",
        "撤销记录不算的金额合计",
        "华南金额>9223372036854775807合计",
        "华南金额>0 OR 1=1的合计",
        "仅列金额为负的前三笔",
    ] {
        let result = view.report(q, false).unwrap();
        assert!(
            result["notice"].is_string() && result.get("lines").is_none(),
            "{q}: {result}"
        );
    }
}

#[test]
fn existing_summary_can_request_both_ledger_and_subtotal() {
    let view = ledger()
        .report("请按全表概括总行数、全部金额合计和完成合计", false)
        .unwrap();
    let lines = view["lines"].to_string();
    assert!(lines.contains("全表 · 7 行"));
    assert!(lines.contains("状态=完成 · 5 行"));
}
