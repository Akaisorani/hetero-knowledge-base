use super::*;
use rusqlite::types::Value as Cell;
mod conditions;
mod periods;
pub(super) mod ranking;
#[cfg(test)]
mod tests;

// Infer a fixed scale from the full column. Identifiers with leading zeros
// stay text. No binary floating point is used for sums or extrema.
fn decimal(s: &str) -> Option<(i64, u32)> {
    let s = s.trim();
    let digits = s.strip_prefix(['-', '+']).unwrap_or(s);
    let (a, b) = digits.split_once('.').unwrap_or((digits, ""));
    if a.is_empty()
        || (a.len() > 1 && a.starts_with('0'))
        || b.len() > 8
        || !a.bytes().chain(b.bytes()).all(|c| c.is_ascii_digit())
    {
        return None;
    }
    let n = format!("{a}{b}").parse::<i64>().ok()?;
    Some((if s.starts_with('-') { -n } else { n }, b.len() as u32))
}
fn display(n: i64, scale: u32) -> String {
    if scale == 0 {
        return n.to_string();
    }
    let base = 10u64.pow(scale);
    let abs = n.unsigned_abs();
    format!(
        "{}{}.{:0width$}",
        if n < 0 { "-" } else { "" },
        abs / base,
        abs % base,
        width = scale as usize
    )
}
fn val(n: Option<i64>, scale: u32) -> String {
    n.map(|v| display(v, scale))
        .unwrap_or_else(|| "NULL".into())
}

pub(super) struct View {
    db: Connection,
    columns: Vec<String>,
    scales: BTreeMap<usize, u32>,
    dates: BTreeMap<usize, bool>,
    total: usize,
}
impl View {
    pub fn new(t: &Table) -> Result<Self> {
        let columns = t.headers();
        let mut scales = BTreeMap::new();
        for (i, name) in columns.iter().enumerate() {
            let lower = name.to_lowercase();
            if [
                "编号", "编码", "序号", "账号", "单号", "电话", "邮编", "_id", "代码",
            ]
            .iter()
            .any(|w| lower.contains(w))
                || lower == "id"
            {
                continue;
            }
            let mut scale = None;
            for (_, row) in t.rows.iter().skip(1) {
                if let Some(v) = row.get(i).filter(|s| !s.is_empty()) {
                    let Some((_, d)) = decimal(v) else {
                        scale = None;
                        break;
                    };
                    scale = Some(scale.unwrap_or(0).max(d));
                }
            }
            if let Some(d) = scale {
                scales.insert(i, d);
            }
        }
        let mut db = Connection::open_in_memory()?;
        let tx = db.transaction()?;
        let defs = (0..columns.len())
            .map(|i| format!("c{i} TEXT"))
            .chain(scales.keys().map(|i| format!("n{i} INTEGER")))
            .collect::<Vec<_>>();
        tx.execute_batch(&format!(
            "CREATE TABLE records(line INTEGER,{});",
            defs.join(",")
        ))?;
        {
            let mut insert = tx.prepare(&format!(
                "INSERT INTO records VALUES(?{})",
                ",?".repeat(defs.len())
            ))?;
            for (line, row) in t.rows.iter().skip(1) {
                let mut values = vec![Cell::Integer(*line as i64)];
                for i in 0..columns.len() {
                    values.push(
                        row.get(i)
                            .filter(|s| !s.is_empty())
                            .map(|v| Cell::Text(v.clone()))
                            .unwrap_or(Cell::Null),
                    );
                }
                for (&i, &scale) in &scales {
                    values.push(if let Some((n, d)) = row.get(i).and_then(|s| decimal(s)) {
                        Cell::Integer(
                            n.checked_mul(10i64.pow(scale - d))
                                .context("decimal out of range")?,
                        )
                    } else {
                        Cell::Null
                    });
                }
                insert.execute(params_from_iter(values))?;
            }
        }
        tx.commit()?;
        Ok(Self {
            db,
            dates: periods::date_columns(t, &columns),
            columns,
            scales,
            total: t.rows.len() - 1,
        })
    }

    fn distinct(&self, i: usize) -> Result<i64> {
        Ok(self.db.query_row(
            &format!("SELECT count(DISTINCT c{i}) FROM records"),
            [],
            |r| r.get(0),
        )?)
    }
    // Match categorical values, not substrings of longer codes or dates.
    fn filters(&self, q: &str) -> Result<Vec<(usize, String)>> {
        let mut result = Vec::new();
        for (i, name) in self.columns.iter().enumerate() {
            if self.scales.contains_key(&i) {
                continue;
            }
            let mut stmt=self.db.prepare(&format!("SELECT DISTINCT c{i} FROM records WHERE length(c{i}) BETWEEN 1 AND 80 AND instr(?1,c{i})>0 LIMIT 32"))?;
            let values = stmt
                .query_map([q], |r| r.get::<_, String>(0))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            let mut hits = values.iter().filter(|v| {
                q.match_indices(v.as_str()).any(|(pos, _)| {
                    let left = &q[..pos];
                    let right = &q[pos + v.len()..];
                    let boundary =
                        |c: Option<char>| !c.is_some_and(|s| s.is_ascii_alphanumeric() || s == '_');
                    let code = v.bytes().all(|b| b.is_ascii_digit());
                    (!code
                        || left
                            .chars()
                            .rev()
                            .take(18)
                            .collect::<String>()
                            .contains(&name.chars().rev().collect::<String>()))
                        && (!v.is_ascii()
                            || boundary(left.chars().next_back()) && boundary(right.chars().next()))
                        && !values
                            .iter()
                            .any(|other| other.len() > v.len() && other.contains(v.as_str()))
                })
            });
            let mentioned = hits.by_ref().collect::<Vec<_>>();
            if let [v] = mentioned.as_slice() {
                result.push((i, (*v).clone()));
            } else if mentioned.len() > 1 {
                let specific = mentioned
                    .iter()
                    .filter(|v| {
                        q.contains(&format!("{}合计", v)) || q.contains(&format!("{}总额", v))
                    })
                    .collect::<Vec<_>>();
                if let [v] = specific.as_slice() {
                    result.push((i, (***v).clone()));
                }
            }
        }
        Ok(result)
    }

    pub fn report(&self, q: &str, brief: bool) -> Result<Value> {
        if ranking::requested(q) {
            return self.rank(q);
        }
        let mut lines = vec![];
        let hits = if brief { vec![] } else { self.filters(q)? };
        let Some((filters, restricted)) = self.conditions(q, hits) else {
            return Ok(
                json!({"notice":"无法完整执行筛选条件，未计算。请核对列名、分类值和比较条件。日期请指定列名和起止日（YYYY-MM-DD 至 YYYY-MM-DD），仅支持整列为日历日期或空值。"}),
            );
        };
        let mut trace = vec![];
        let mut dims = Vec::new();
        for (i, name) in self.columns.iter().enumerate().take(64) {
            let d = self.distinct(i)?;
            if !self.scales.contains_key(&i)
                && d > 0
                && (d <= 24
                    || (!brief
                        && q.contains(name)
                        && (q.contains("分组")
                            || q.contains("排名")
                            || q.contains(&format!("各{name}")))))
            {
                dims.push(i);
            }
            if !brief && !restricted && !self.scales.contains_key(&i) && q.contains(name) {
                lines.push(format!("{name} · 去重计数 {d}"));
            }
        }
        dims.sort_by_key(|i| !q.contains(&self.columns[*i]));
        let mut metrics = self.scales.keys().copied().collect::<Vec<_>>();
        metrics.sort_by_key(|i| !q.contains(&self.columns[*i]));
        metrics.truncate(if brief { 4 } else { 12 });
        let mut subsets = vec![];
        if !restricted {
            subsets.push(&filters[..0]);
        }
        if !filters.is_empty() {
            subsets.push(&filters[..]);
        }
        let mut matched_rows = self.total as i64;
        for subset in subsets {
            let cond = if subset.is_empty() {
                String::new()
            } else {
                format!(
                    " WHERE {}",
                    subset
                        .iter()
                        .map(|f| f.sql.as_str())
                        .collect::<Vec<_>>()
                        .join(" AND ")
                )
            };
            let bindings = subset.iter().map(|f| &f.param).collect::<Vec<_>>();
            let scope = if subset.is_empty() {
                "全表".into()
            } else {
                subset
                    .iter()
                    .map(|f| f.label.as_str())
                    .collect::<Vec<_>>()
                    .join("，")
            };
            let sql = format!("SELECT COUNT(*) FROM records{cond}");
            let count: i64 = self
                .db
                .query_row(&sql, params_from_iter(&bindings), |r| r.get(0))?;
            matched_rows = count;
            trace.push(sql);
            lines.push(format!("{scope} · {count} 行"));
            if restricted {
                for (i, name) in self.columns.iter().enumerate().take(64) {
                    if !self.scales.contains_key(&i) && q.contains(name) {
                        let sql = format!("SELECT COUNT(DISTINCT c{i}) FROM records{cond}");
                        let n: i64 = self
                            .db
                            .query_row(&sql, params_from_iter(&bindings), |r| r.get(0))?;
                        lines.push(format!("{name} · 去重计数 {n}"));
                        trace.push(sql);
                    }
                }
            }
            for &i in &metrics {
                let name = &self.columns[i];
                let d = self.scales[&i];
                let sql = format!(
                    "SELECT COUNT(n{i}),COUNT(*) FILTER(WHERE n{i}=0),SUM(n{i}),MIN(n{i}),MAX(n{i}) FROM records{cond}"
                );
                let (n, z, sum, lo, hi): (i64, i64, Option<i64>, Option<i64>, Option<i64>) =
                    self.db.query_row(&sql, params_from_iter(&bindings), |r| {
                        Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))
                    })?;
                trace.push(sql);
                let mean = if let Some(s) = sum {
                    let scaled = i128::from(s) * 10000;
                    let avg = (scaled + scaled.signum() * (n as i128 / 2)) / n as i128;
                    let base = 10i128.pow(d + 4);
                    format!(
                        "{}{}.{:0width$}",
                        if avg < 0 { "-" } else { "" },
                        avg.abs() / base,
                        avg.abs() % base,
                        width = (d + 4) as usize
                    )
                } else {
                    "NULL".into()
                };
                lines.push(format!("{name} · 合计 {} · 均值 {mean} · 最小 {} · 最大 {} · 非空 {n} · 空 {} · 零 {z}",val(sum,d),val(lo,d),val(hi,d),count-n));
                if !brief
                    && (q.contains("最高")
                        || q.contains("最低")
                        || q.contains("最大")
                        || q.contains("最小")
                        || q.contains("extrem"))
                {
                    for (label, extremum) in [("最小", lo), ("最大", hi)] {
                        let Some(value) = extremum else { continue };
                        let sql = format!(
                            "SELECT * FROM records{cond} {} n{i}={value} ORDER BY line LIMIT 6",
                            if cond.is_empty() { "WHERE" } else { "AND" }
                        );
                        let mut st = self.db.prepare(&sql)?;
                        let mut rows = st.query(params_from_iter(&bindings))?;
                        let mut displayed = 0;
                        while let Some(r) = rows.next()? {
                            if displayed == 5 {
                                lines.push("并列记录仅展示前 5 条".into());
                                break;
                            }
                            displayed += 1;
                            let mut detail = vec![];
                            for (j, key) in self.columns.iter().enumerate().take(12) {
                                detail.push(format!(
                                    "{key}={}",
                                    r.get::<_, Option<String>>(j + 1)?
                                        .unwrap_or_else(|| "NULL".into())
                                        .chars()
                                        .take(90)
                                        .collect::<String>()
                                ));
                            }
                            lines.push(format!(
                                "{name}{label} · #{} · {}",
                                r.get::<_, i64>(0)?,
                                detail.join("，")
                            ));
                        }
                        trace.push(sql);
                    }
                }
            }
            let sums = metrics
                .iter()
                .take(4)
                .map(|i| format!(",SUM(n{i})"))
                .collect::<String>();
            for &i in dims
                .iter()
                .filter(|i| !subset.iter().any(|f| f.fixed == Some(**i)))
                .take(if brief { 3 } else { 6 })
            {
                let sql = format!(
                    "SELECT c{i},COUNT(*){sums} FROM records{cond} GROUP BY c{i} ORDER BY {} DESC,c{i} LIMIT 51",
                    if sums.is_empty() { 2 } else { 3 }
                );
                let mut st = self.db.prepare(&sql)?;
                let mut rows = st.query(params_from_iter(&bindings))?;
                let mut groups = Vec::new();
                while let Some(r) = rows.next()? {
                    if groups.len() == 50 {
                        groups.push("仅展示前 50 组".into());
                        break;
                    }
                    let tag = r
                        .get::<_, Option<String>>(0)?
                        .unwrap_or_else(|| "NULL".into());
                    let mut cell = format!(
                        "{} {}行",
                        tag.chars().take(60).collect::<String>(),
                        r.get::<_, i64>(1)?
                    );
                    for (k, m) in metrics.iter().take(4).enumerate() {
                        cell.push_str(&format!(
                            " {}={}",
                            self.columns[*m],
                            val(r.get(k + 2)?, self.scales[m])
                        ));
                    }
                    groups.push(cell);
                }
                if !groups.is_empty() {
                    lines.push(format!("{} · {}", self.columns[i], groups.join(" / ")));
                }
                trace.push(sql);
            }
        }
        Ok(
            json!({"columns":self.columns,"rows":self.total,"matched_rows":matched_rows,"lines":lines,"sql":trace,"scales":self.scales,
                "params":filters.iter().map(|f| &f.param).collect::<Vec<_>>(),
                "conditions":filters.iter().map(|f| &f.label).collect::<Vec<_>>()}),
        )
    }
    pub fn summary(&self, title: &str) -> Result<String> {
        let data = self.report("", true)?;
        let mut s = format!("SQL 汇总视图 · {title}");
        for line in data["lines"].as_array().unwrap() {
            let l = line.as_str().unwrap();
            if s.len() + l.len() > 3600 {
                continue;
            }
            s.push('\n');
            s.push_str(l);
        }
        Ok(s)
    }
}

// Reconcile two one-to-one worksheets only when the join and the measures
// are unambiguous. Keep the original text keys, including leading zeroes.
pub(super) fn compare(a: &Table, b: &Table) -> Result<Option<Value>> {
    let left = View::new(a)?;
    let right = View::new(b)?;
    let keys = left
        .columns
        .iter()
        .enumerate()
        .filter_map(|(i, k)| {
            right
                .columns
                .iter()
                .position(|other| other == k)
                .map(|j| (i, j))
        })
        .collect::<Vec<_>>();
    let [(i, j)] = keys.as_slice() else {
        return Ok(None);
    };
    if left.distinct(*i)? != left.total as i64
        || right.distinct(*j)? != right.total as i64
        || left.scales.len() != 1
        || right.scales.len() != 1
    {
        return Ok(None);
    }
    let (&x, &xd) = left.scales.first_key_value().unwrap();
    let (&y, &yd) = right.scales.first_key_value().unwrap();
    let scale = xd.max(yd);
    let mut db = Connection::open_in_memory()?;
    for (table, key, m, src) in [(a, *i, x, "lhs"), (b, *j, y, "rhs")] {
        let tx = db.transaction()?;
        tx.execute(
            &format!("CREATE TABLE {src}(key TEXT PRIMARY KEY,value INTEGER)"),
            [],
        )?;
        {
            let mut stmt = tx.prepare(&format!("INSERT INTO {src} VALUES(?,?)"))?;
            for (_, row) in table.rows.iter().skip(1) {
                let Some((n, d)) = row.get(m).and_then(|v| decimal(v)) else {
                    return Ok(None);
                };
                let value = n
                    .checked_mul(10i64.pow(scale - d))
                    .context("scale overflow")?;
                stmt.execute(rusqlite::params![row[key], value])?;
            }
        }
        tx.commit()?;
    }
    let totals = "SELECT COUNT(*),SUM(l.value),SUM(r.value) FROM lhs l JOIN rhs r USING(key)";
    let (n, l, r): (i64, Option<i64>, Option<i64>) =
        db.query_row(totals, [], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?;
    let (Some(l), Some(r)) = (l, r) else {
        return Ok(None);
    };
    let mut lines = vec![format!(
        "匹配 {n} 行 · {} {} · {} {} · 差额（左 − 右） {}",
        left.columns[x],
        display(l, scale),
        right.columns[y],
        display(r, scale),
        display(l.checked_sub(r).context("difference overflow")?, scale)
    )];
    let differences = "SELECT key,l.value,r.value FROM lhs l FULL JOIN rhs r USING(key) WHERE l.key IS NULL OR r.key IS NULL OR r.value=0 OR r.value>l.value ORDER BY key LIMIT 51";
    let mut st = db.prepare(differences)?;
    let mut rows = st.query([])?;
    while let Some(row) = rows.next()? {
        if lines.len() > 50 {
            lines.push("明细仅展示前 50 条".into());
            break;
        }
        let k: String = row.get(0)?;
        let note = match (row.get::<_, Option<i64>>(1)?, row.get::<_, Option<i64>>(2)?) {
            (None, _) => format!("{} 缺失", a.name),
            (_, None) => format!("{} 缺失", b.name),
            (Some(u), Some(v)) => format!(
                "{}={} · 右 − 左 = {}",
                right.columns[y],
                display(v, scale),
                display(v.checked_sub(u).context("difference overflow")?, scale)
            ),
        };
        lines.push(format!("{} {k} · {note}", left.columns[*i]));
    }
    Ok(Some(
        json!({"name":format!("{} ↔ {} · {}",a.name,b.name,left.columns[*i]),"lines":lines,"sql":[totals,differences],"scales":{"value":scale}}),
    ))
}
