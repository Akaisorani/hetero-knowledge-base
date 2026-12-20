//! Read embedded chart caches. Never dereference workbook URLs or infer missing points.
use super::{Zip, document, xml};
use roxmltree::{Document, Node};
use std::collections::BTreeMap;

pub(super) fn math(n: Node<'_, '_>, depth: usize) -> String {
    if depth > 48 {
        return String::new();
    }
    if n.has_tag_name("t") {
        return n.text().unwrap_or_default().to_owned();
    }
    let mut out = String::new();
    for c in n.children().filter(Node::is_element) {
        let s = math(c, depth + 1);
        if s.is_empty() {
            continue;
        }
        match c.tag_name().name() {
            "sup" => out.push_str(&format!("^({s})")),
            "sub" => out.push_str(&format!("_({s})")),
            "num" => out.push_str(&format!("({s})")),
            "den" => out.push_str(&format!("/({s})")),
            _ => out.push_str(&s),
        }
    }
    out
}

fn value(n: Node<'_, '_>) -> Option<String> {
    let t = n
        .descendants()
        .find(|n| n.has_tag_name("v"))?
        .text()?
        .trim();
    if t.len() > 256 {
        return None;
    }
    let s = t
        .strip_suffix(".0")
        .filter(|v| v.parse::<i64>().is_ok())
        .unwrap_or(t);
    Some(s.replace('|', "\\|").replace(['\r', '\n'], " "))
}

fn points(n: Node<'_, '_>) -> BTreeMap<usize, String> {
    n.descendants()
        .filter(|n| n.has_tag_name("pt"))
        .take(512)
        .filter_map(|p| Some((p.attribute("idx")?.parse().ok()?, value(p)?)))
        .collect()
}

fn table(raw: &str) -> Option<String> {
    let doc = document(raw).ok()?;
    // Use category values as keys across series. Sparse and scatter plots
    // frequently have different offsets. Do not align by array position.
    let mut rows = Vec::<String>::new();
    let mut series = vec![];
    for ser in doc.descendants().filter(|n| n.has_tag_name("ser")).take(16) {
        let field = |names: &[&str]| {
            ser.children()
                .find(|n| n.is_element() && names.contains(&n.tag_name().name()))
        };
        let name = field(&["tx"])
            .and_then(value)
            .unwrap_or_else(|| format!("系列 {}", series.len() + 1));
        let Some(x) = field(&["cat", "xVal"]) else {
            continue;
        };
        let Some(y) = field(&["val", "yVal"]) else {
            continue;
        };
        let ys = points(y);
        let mut column = BTreeMap::new();
        for (idx, label) in points(x) {
            if !rows.contains(&label) && rows.len() < 512 {
                rows.push(label.clone());
            }
            if let Some(v) = ys.get(&idx) {
                if column.insert(label, v.clone()).is_some() {
                    return None;
                }
            }
        }
        if !column.is_empty() {
            series.push((name, column));
        }
    }
    if series.is_empty() {
        return None;
    }
    let mut out = String::from("\n[图表数据]\n|横轴|");
    for (s, _) in &series {
        out.push_str(s);
        out.push('|');
    }
    for x in rows {
        out.push_str(&format!("\n|{x}|"));
        for (_, ys) in &series {
            if let Some(v) = ys.get(&x) {
                out.push_str(v)
            }
            out.push('|');
        }
        if out.len() > 32768 {
            out.push_str("\n[图表截断]");
            break;
        }
    }
    Some(out)
}
pub(super) fn charts(
    zip: &mut Zip<'_>,
    slide: &Document<'_>,
    rels: &Document<'_>,
    text: &mut String,
) {
    for node in slide
        .descendants()
        .filter(|n| n.has_tag_name("chart"))
        .take(8)
    {
        let Some(id) = node.attributes().find(|a| a.name() == "id") else {
            continue;
        };
        let Some(path) = rels
            .descendants()
            .find(|n| {
                n.has_tag_name("Relationship")
                    && n.attribute("Id") == Some(id.value())
                    && n.attribute("TargetMode") != Some("External")
                    && n.attribute("Type").is_some_and(|s| s.ends_with("/chart"))
            })
            .and_then(|n| n.attribute("Target"))
        else {
            continue;
        };
        let Some(file) = path
            .strip_prefix("../charts/")
            .or_else(|| path.strip_prefix("/ppt/charts/"))
        else {
            continue;
        };
        if file
            .strip_prefix("chart")
            .and_then(|s| s.strip_suffix(".xml"))
            .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
            && let Ok(raw) = xml(zip, &format!("ppt/charts/{file}"))
            && let Some(data) = table(&raw)
        {
            text.push_str(&data)
        }
    }
}

#[test]
fn sparse_chart_and_math() {
    let chart = r#"<chart><ser><tx><v>gain</v></tx><cat><pt idx="0"><v>A</v></pt><pt idx="2"><v>B</v></pt></cat><val><pt idx="2"><v>2.75</v></pt></val></ser></chart>"#;
    assert_eq!(
        table(chart).unwrap(),
        "\n[图表数据]\n|横轴|gain|\n|A||\n|B|2.75|"
    );
    assert_eq!(
        math(
            document("<oMath><sSup><e><t>e</t></e><sup><t>-x</t></sup></sSup></oMath>")
                .unwrap()
                .root_element(),
            0
        ),
        "e^(-x)"
    );
}
