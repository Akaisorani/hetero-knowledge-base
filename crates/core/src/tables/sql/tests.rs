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

fn sheet(csv: &str) -> View {
    View::new(&parse("csv", csv.as_bytes(), csv).unwrap()[0]).unwrap()
}

#[test]
fn csv_row_numbers_follow_physical_lines_with_quoted_and_blank_lines() {
    for eol in ["\r\n", "\n", "\r"] {
        let raw = "编号,金额\n001,88\n\n\"two\nlines\",70\n005,15\n".replace('\n', eol);
        let report = sheet(&raw).report("按金额降序前3条", false).unwrap();
        assert_eq!(
            report["ranking"],
            json!([
                {"rank":1,"line":2,"value":"88"},
                {"rank":2,"line":4,"value":"70"},
                {"rank":3,"line":6,"value":"15"}
            ]),
            "{eol:?}"
        );
    }
}

#[test]
fn calendar_days_are_closed_and_bound_to_every_query() {
    let v = sheet(
        "日期,区域,状态,金额\n2024-02-28,华南,入账,-0.10\n2024-02-29,华南,入账,0.00\n2024-03-01,华北,撤销,8.00\n,华北,入账,99.00\n",
    );
    let result = v
        .report("日期从2024-02-27至2024-02-29金额合计", false)
        .unwrap();
    assert_eq!(result["params"], json!(["2024-02-27", "2024-02-29"]));
    assert_eq!(result["matched_rows"], 2);
    assert!(result["lines"].to_string().contains("金额 · 合计 -0.10"));
    assert!(
        result["sql"]
            .as_array()
            .unwrap()
            .iter()
            .all(|s| s.as_str().unwrap().contains("WHERE c0>=? AND c0<=?"))
    );
    assert_eq!(
        result,
        v.report("日期截至2024-02-29近3天金额合计", false).unwrap()
    );
    let exact = v
        .report(
            "仅统计 2024-02-29 当天华南区域、状态为入账的笔数和金额总和。零及负数都计入。",
            false,
        )
        .unwrap();
    assert_eq!(exact["matched_rows"], 1, "{exact}");
    assert_eq!(exact["params"], json!(["2024-02-29", "华南", "入账"]));
    let empty = v.report("日期为2024-02-27的金额合计", false).unwrap();
    assert_eq!(empty["matched_rows"], 0);
    for q in [
        "截至2024-02-29近0天金额合计",
        "2024-02-29后金额合计",
        "2024-02-29之后金额合计",
        "日期为2023-02-29的金额合计",
        "2024年2月合计",
        "按财务月计算金额合计",
        "2024-03-01至2024-02-29金额合计",
        "日期2024-02-29T23:00:00Z金额合计",
        "2024-02-29与2024-03-01之间的金额合计",
        "2024-02-29未指定条件金额合计",
        "金额2024-02-29合计",
        "排除2024-02-29金额合计",
    ] {
        assert!(v.report(q, false).unwrap()["notice"].is_string(), "{q}");
    }
}

#[test]
fn dates_require_one_identified_valid_column() {
    for v in ["2024-02-29", "2024-02-29 09:45:00", "2024-02-30", ""] {
        let table = sheet(&format!("订单日期,付款日期,金额\n2024-02-28,{v},0.05\n"));
        for q in ["2024-02-28至2024-02-29合计", "2024-02-28当天合计"] {
            assert!(table.report(q, false).unwrap()["notice"].is_string());
        }
        assert_eq!(
            table
                .report("订单日期2024-02-28至2024-02-29合计", false)
                .unwrap()["matched_rows"],
            1
        );
        assert_eq!(
            table
                .report("付款日期2024-02-28至2024-02-29合计", false)
                .unwrap()["notice"]
                .is_string(),
            v != "2024-02-29"
        );
    }
}

#[test]
fn ranked_details_are_numeric_stable_and_include_boundary_ties() {
    let v = ledger();
    let asc = v.report("按金额升序前二条", false).unwrap();
    assert_eq!(
        asc["ranking"],
        json!([
            {"rank":1,"line":4,"value":"-30.20"},
            {"rank":2,"line":5,"value":"-1.50"},
            {"rank":2,"line":6,"value":"-1.50"}
        ])
    );
    let desc = v
        .report("请列出按金额降序取前 10 行（含并列）", false)
        .unwrap();
    assert_eq!(desc["matched_rows"], 6);
    assert_eq!(desc["ranking"][0]["line"], 2);
    for q in [
        "金额前2名",
        "按金额降序前0条",
        "按单号降序前3条",
        "华南按金额降序前3条",
        "按金额升序前1条不含并列",
        "按金额降序前51条",
        "金额TOP3合计",
    ] {
        assert!(v.report(q, false).unwrap()["notice"].is_string(), "{q}");
    }
    let many = sheet(&format!("金额\n{}", "1\n".repeat(51)));
    let capped = many.report("按金额降序前1条", false).unwrap();
    assert!(capped["notice"].is_string() && capped.get("ranking").is_none());
}
