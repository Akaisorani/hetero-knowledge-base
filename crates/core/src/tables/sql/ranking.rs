//! A single explicit numeric ordering over the whole worksheet. Never infer
//! order from row position or quietly discard records tied at the boundary.
use super::*;
use regex::Regex;
use std::sync::LazyLock;

pub(in crate::tables) fn requested(q: &str) -> bool {
    static TOP: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)前\s*[0-9一二两三四五六七八九十百零〇千万]+|top\s*[0-9]+|排名|升序|降序")
            .unwrap()
    });
    TOP.is_match(q)
}

impl View {
    pub(super) fn rank(&self, q: &str) -> Result<Value> {
        static ORDER: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(concat!(
                r"^(?:请)?(?:列出|显示)?\s*按\s*(.+?)\s*(升序|降序)\s*(?:取)?前\s*",
                r"([1-9][0-9]?|[一二两三四五六七八九十])\s*(?:条|笔|行)(?:记录)?",
                r"\s*(?:含并列|（含并列）)?[。？?]?$",
            ))
            .unwrap()
        });
        let notice = || json!({"notice":"请指定一个数值列、顺序和条数，例如「按金额降序前 5 条」。支持 1 至 50 条，空值不排名，包含末位并列。筛选或分组排名请使用 SQL。"});
        let Some(captures) = ORDER.captures(q.trim()) else {
            return Ok(notice());
        };
        let name = captures[1].trim_end();
        let Some(i) = self.columns.iter().position(|s| s == name) else {
            return Ok(notice());
        };
        let Some(&scale) = self.scales.get(&i) else {
            return Ok(notice());
        };
        let n = match &captures[3] {
            "两" => 2,
            raw => raw.parse::<usize>().unwrap_or_else(|_| {
                "一二三四五六七八九十"
                    .chars()
                    .position(|c| raw.starts_with(c))
                    .unwrap()
                    + 1
            }),
        };
        if n > 50 {
            return Ok(notice());
        }
        let direction = &captures[2];
        let order = if direction == "升序" { "ASC" } else { "DESC" };
        // RANK gives the ordinal of the first row in each tie group.
        let sql = format!(
            "SELECT * FROM (SELECT RANK() OVER (ORDER BY n{i} {order}) AS pos, line, n{i}, {} FROM records WHERE n{i} IS NOT NULL) WHERE pos <= {n} ORDER BY pos,line LIMIT 51",
            (0..self.columns.len().min(12))
                .map(|j| format!("c{j}"))
                .collect::<Vec<_>>()
                .join(",")
        );
        let mut st = self.db.prepare(&sql)?;
        let mut rows = st.query([])?;
        let mut ranking = Vec::new();
        let mut lines = vec![format!(
            "{name}{direction}前 {n} 条 · 含末位并列，空值不排名，同名次按原行号排序"
        )];
        while let Some(row) = rows.next()? {
            if ranking.len() == 50 {
                return Ok(
                    json!({"notice":"计入末位并列后超过 50 条，未返回部分结果。请减少条数或使用 SQL 查询。"}),
                );
            }
            let rank = row.get::<_, i64>(0)?;
            let line = row.get::<_, i64>(1)?;
            let value = display(row.get(2)?, scale);
            let mut detail = vec![format!("{name}={value}")];
            for (j, key) in self.columns.iter().enumerate().take(12) {
                if j != i {
                    let text = row
                        .get::<_, Option<String>>(j + 3)?
                        .unwrap_or_else(|| "NULL".into());
                    detail.push(format!(
                        "{key}={}",
                        text.chars().take(90).collect::<String>()
                    ));
                }
            }
            lines.push(format!("第 {rank} 名 · #{line} · {}", detail.join("，")));
            ranking.push(json!({"rank":rank, "line":line, "value":value}));
        }
        lines.push(format!("含并列共 {} 行", ranking.len()));
        Ok(
            json!({"columns":self.columns,"rows":self.total,"matched_rows":ranking.len(),
            "ranking":ranking,"lines":lines,"sql":[sql],"scales":self.scales,
            "params":[],"conditions":[format!("{name}非空，{direction}前 {n} 条，含并列")]}),
        )
    }
}
