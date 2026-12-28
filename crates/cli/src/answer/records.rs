//! Enumerate only short, structurally matching records in the selected hits.
//! Source indices always refer to the original packet, even after filtering.
use serde_json::{Value, json};
mod comparison;

fn numeric(c: char) -> bool {
    c.is_ascii_digit() || matches!(c, '+' | '-' | '−' | '.' | '/' | '%' | ':')
}

fn literals(s: &str) -> impl Iterator<Item = &str> {
    s.split(|c| !numeric(c))
        .filter(|v| v.bytes().any(|b| b.is_ascii_digit()))
}

fn iso_date(s: &str) -> bool {
    s.len() == 10
        && s.bytes().enumerate().all(|(i, b)| match i {
            4 | 7 => b == b'-',
            _ => b.is_ascii_digit(),
        })
}

pub(super) fn requested(question: &str) -> bool {
    if comparison::Filter::parse(question).is_some() {
        return true;
    }
    let q = question.to_lowercase();
    let mut numbers = literals(&q);
    if numbers.next().is_some_and(|v| !iso_date(v)) || numbers.next().is_some() {
        return false;
    }
    [
        "各份",
        "逐条列",
        "每一份",
        "逐项列",
        "each report",
        "each record",
    ]
    .iter()
    .any(|w| q.contains(w))
        && ![
            "最高",
            "最低",
            "只要",
            "大于",
            "小于",
            "超过",
            "高于",
            "低于",
            "至少",
            "至多",
            "筛选",
            "平均",
            "合计",
            "解释",
            "原因",
            "为什么",
            "差异",
            "汇总",
            "排序",
            "之前",
            "之后",
            "以前",
            "以后",
            "截至",
            "最近",
            "昨天",
            "今天",
            "上周",
            "本月",
            "排除",
            "不含",
            "仅列",
            "只列出",
            "仅限",
            "为空",
            "不为",
            "等于",
            "前十",
            "按日期",
            "为负",
            "为正",
            "负值",
            "正值",
            "compare",
            "average",
            "why",
            "only if",
            "before",
            "after",
            "since",
            "greater",
            "less than",
            "above",
            "below",
            "between",
            "except",
            "positive",
            "negative",
            "sort",
            "total",
        ]
        .iter()
        .any(|w| q.contains(w))
        && !q.contains(['<', '>', '≤', '≥', '='])
}

pub(super) fn distinct_text(question: &str) -> bool {
    if question.contains("不去重")
        || question.contains("不要去重")
        || question.to_lowercase().contains("not deduplicat")
    {
        return false;
    }
    question.contains("只列一次")
        || question.contains("去重")
        || question.to_lowercase().contains("deduplicat")
}

fn subject(text: &str) -> String {
    text.split(numeric)
        .next()
        .unwrap_or_default()
        .trim()
        .to_lowercase()
}

fn layout(text: &str) -> Vec<String> {
    // Keep explicit missing fields visible in the output. Only normalize
    // their placeholders for comparing layouts, never for arithmetic.
    let text = text
        .replace("缺失", "0")
        .replace("未记录", "0")
        .replace("N/A", "0");
    let mut parts = Vec::new();
    let mut start = 0;
    for token in literals(&text) {
        let offset = text[start..].find(token).unwrap() + start;
        parts.push(text[start..offset].to_owned());
        start = offset + token.len();
    }
    parts.push(text[start..].to_owned());
    parts
}

pub(super) fn select(question: &str, packet: &[Value]) -> Option<Vec<Value>> {
    if !(2..=24).contains(&packet.len()) || !requested(question) {
        return None;
    }
    let q = question.to_lowercase();
    let comparison = comparison::Filter::parse(question);
    let date = literals(&q).find(|v| iso_date(v));
    let mut subjects = packet
        .iter()
        .filter_map(|s| s["excerpt"].as_str())
        .map(subject)
        .filter(|s| s.chars().count() >= 2 && q.contains(s))
        .collect::<std::collections::BTreeSet<_>>();
    if subjects.len() != 1 {
        return None;
    }
    let name = subjects.pop_first()?;
    let mut pattern = None;
    let mut count = 0;
    let mut rows = Vec::new();
    let mut seen = std::collections::BTreeSet::new();
    let unique = distinct_text(&q);
    for (i, item) in packet.iter().enumerate() {
        let text = item["excerpt"].as_str()?;
        if !text.to_lowercase().contains(&name) {
            continue;
        }
        if subject(text) != name
            || item.get("machine_transcription").is_some()
            || item.get("worksheet_row").is_some()
            || item.get("truncated_record").is_some()
            || text.chars().count() > 200
            || super::citation_rows(text).count() > 12
            || !text.chars().any(|c| c.is_ascii_digit())
        {
            return None;
        }
        let fields = layout(text);
        if fields.len() < 3 || pattern.as_ref().is_some_and(|old| old != &fields) {
            return None;
        }
        pattern = Some(fields);
        count += 1;
        if let Some(filter) = &comparison
            && !filter.matches(&name, text)?
        {
            continue;
        }
        if let Some(day) = date {
            let mut dates = literals(text).filter(|v| iso_date(v));
            let actual = dates.next()?;
            if dates.next().is_some() {
                return None;
            }
            if actual != day {
                continue;
            }
        }
        if unique && !seen.insert(text) {
            continue;
        }
        rows.push(json!({
            "question_part":question, "statement":text,
            "evidence":[{"source":i,"whole":true}]
        }));
    }
    if count < 2 {
        return None;
    }
    if rows.is_empty() {
        rows.push(json!({"question_part":question, "evidence":[]}));
    }
    Some(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn comparison_requires_one_label_and_matching_units() {
        let packet = [
            json!({"excerpt":"观测站 001，流量 −0.10 升。"}),
            json!({"excerpt":"观测站 002，流量 未记录 升。"}),
            json!({"excerpt":"观测站 003，流量 +0.12 升。"}),
        ];
        for (op, index) in [("≤ -0.1", 0), ("小于0", 0), (">=0.12", 2), ("不低于0", 2)] {
            let q = format!("逐条列出观测站流量{op}升的记录。");
            let rows = select(&q, &packet).unwrap();
            assert_eq!(rows.len(), 1);
            assert_eq!(rows[0]["evidence"][0]["source"], index);
        }
        for condition in [
            "流量>0毫升",
            "量>0升",
            "流量>0",
            "流量>=0升且流量<1升",
            "流量>0.000000001升",
            "流量>01升",
            "流量大于五升",
            "流量不大于0升",
        ] {
            let q = format!("逐条列出观测站{condition}的记录。");
            assert!(select(&q, &packet).is_none(), "{q}");
        }
        for field in ["流量 1 毫升", "流量 2 升，流量 3 升", "流量 1.2.3 升"] {
            let row = json!({"excerpt":format!("观测站 001，{field}。")});
            assert!(select("逐条列出观测站流量大于0升的记录", &[row.clone(), row]).is_none());
        }
    }

    #[test]
    fn shared_text_keeps_distinct_references_unless_requested() {
        let packet = [
            json!({"excerpt": "Water 007 reading -3 mm."}),
            json!({"excerpt": "Water 007 reading -3 mm."}),
        ];
        let rows = select(
            "List each Water record, each report. Do not deduplicate.",
            &packet,
        )
        .unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[1]["evidence"][0]["source"], 1);
        assert_eq!(
            select("List each report for Water, deduplicated", &packet)
                .unwrap()
                .len(),
            1
        );
    }

    #[test]
    fn exact_dates_keep_original_indices_and_missing_values() {
        let packet = [
            json!({"excerpt":"配件费用 004 应付 9 元。","worksheet_row":true}),
            json!({"excerpt":"观测站 007 日期 2026-06-02 流量 -1.2。"}),
            json!({"excerpt":"观测站 007 日期 2026-06-03 流量 缺失。"}),
        ];
        let rows = select("逐条列出观测站 2026-06-03 各份记录。", &packet).unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["evidence"][0]["source"], 2);
        assert_eq!(rows[0]["statement"], packet[2]["excerpt"]);
        let empty = select("逐条列出观测站 2026-06-04 各份记录。", &packet).unwrap();
        assert_eq!(empty[0]["evidence"], json!([]));
        for q in [
            "逐条列出观测站超过五升的记录",
            "观测站各份报告中 007 的日期",
            "逐条列出观测站 2026-06-02 之后的记录",
            "逐条列出观测站和配件费用各份报告",
            "观测站各份记录 2026-06-02 至 2026-06-03",
            "观测站各份记录流量 > 0",
        ] {
            assert!(select(q, &packet).is_none(), "{q}");
        }
        for key in ["truncated_record", "worksheet_row", "machine_transcription"] {
            let mut changed = packet.clone();
            changed[1][key] = json!(true);
            assert!(select("逐条列出观测站各份记录", &changed).is_none());
        }
    }
}
