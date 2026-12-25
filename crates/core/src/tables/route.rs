use super::*;
use std::path::PathBuf;

struct Candidate {
    path: PathBuf,
    proofs: Vec<String>,
    title: String,
    score: usize,
    source: String,
}
fn candidates(
    ws: &Workspace,
    scope: Option<&str>,
    q: &str,
    out: &mut Vec<Candidate>,
) -> Result<()> {
    if !ws.local_files() || ws.active()?.is_none() {
        return Ok(());
    }
    let db = ws.catalog()?;
    if !db.table_exists(None, "table_views_v2")? {
        return Ok(());
    }
    let mut st=db.prepare("SELECT sheets,filename,source FROM table_views_v2 JOIN sources ON source=source_id WHERE enabled=1 AND (? IS NULL OR source=?)")?;
    let mut rows = st.query([scope, scope])?;
    while let Some(row) = rows.next()? {
        let title: String = row.get(1)?;
        let name = title.to_lowercase();
        let stem = name.rsplit_once('.').map_or(name.as_str(), |x| x.0);
        let sheets: Vec<(String, String, bool)> = serde_json::from_str(&row.get::<_, String>(0)?)?;
        let n = sheets
            .iter()
            .filter(|s| s.2)
            .map(|(_, desc, _)| {
                desc.strip_prefix(&title)
                    .unwrap_or(desc)
                    .splitn(3, " · ")
                    .nth(2)
                    .unwrap_or_default()
                    .split(" / ")
                    .filter(|s| s.chars().count() > 1 && q.contains(&s.to_lowercase()))
                    .count()
            })
            .max()
            .unwrap_or_default();
        let score = if q.contains(&name) {
            1000
        } else if stem.chars().count() >= 2 && q.contains(stem) {
            500
        } else if n > 0 {
            n
        } else {
            continue;
        };
        out.push(Candidate {
            path: ws.root.clone(),
            proofs: sheets.into_iter().map(|s| s.0).collect(),
            title: name,
            score,
            source: row.get(2)?,
        });
    }
    Ok(())
}

// Local-only route. Never accept paths, SQL expressions or table names as
// executable input. Re-open both the catalog and the authorized source.
pub fn query(data: &Path, scope: Option<&str>, question: &str) -> Result<Option<Value>> {
    let q = question.to_lowercase();
    static TOP: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new("前\\s*[0-9一二两三四五六七八九十百]+\\s*[笔条行名个]").unwrap()
    });
    let ranked = TOP.is_match(&q);
    let intent = [
        "笔数", "行数", "统计", "总数", "总计", "汇总", "合计", "总额", "总和", "最大", "最高",
        "最低", "最小", "平均", "空值", "几行", "多少", "排名", "分组", "分布", "概括", "摘要",
        "sum", "count", "total", "average", "maximum", "minimum",
    ]
    .iter()
    .any(|s| q.contains(s));
    if !intent && !ranked {
        return Ok(None);
    }
    let parent = Workspace::open(data, None, false)?;
    if !parent.local_files() {
        return Ok(None);
    }
    let _lock = parent.reader()?;
    let mut found = vec![];
    candidates(&parent, scope, &q, &mut found)?;
    for (path, _) in crate::large_source::published_origins(&parent, scope)? {
        let leaf = Workspace::open(&path, None, false)?;
        let _lock = leaf.reader()?;
        candidates(&leaf, None, &q, &mut found)?;
    }
    found.sort_by_key(|c| std::cmp::Reverse(c.score));
    let Some(candidate) = found.first() else {
        return Ok(None);
    };
    if found.len() > 1 && (found[1].score == candidate.score || found[1].score >= 500) {
        let names = found
            .iter()
            .take(6)
            .map(|c| c.title.as_str())
            .collect::<Vec<_>>();
        return Ok(Some(
            json!({"notice":format!("匹配多张表，请指定一个文件名或数据源 · {}",names.join(" / "))}),
        ));
    }
    if candidate.score < 500 && [".xlsx", ".csv", ".tsv"].iter().any(|s| q.contains(s)) {
        return Ok(None);
    }
    if ranked {
        return Ok(Some(json!({"notice":"原表统计暂不执行前 N 条明细，请指定排序字段、顺序和条数后使用 SQL 查询。"})));
    }
    let ws = Workspace::open(&candidate.path, None, false)?;
    let _reader = ws.reader()?;
    let generation = ws.active()?.context("table no longer published")?;
    let obj = ws
        .lookup(
            generation,
            &[candidate
                .proofs
                .first()
                .context("empty table index")?
                .clone()]
            .into_iter()
            .collect(),
        )?
        .pop()
        .context("table unavailable")?;
    let src = &obj.source;
    ensure!(
        ws.local_files() && src.source_id == candidate.source,
        "source scope changed"
    );
    let roots = ws.roots()?;
    let root = roots.get(&src.source_id).context("table disabled")?;
    let path = Path::new(&src.path);
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_lowercase();
    ensure!(
        matches!(ext.as_str(), "csv" | "tsv" | "xlsx"),
        "invalid table source"
    );
    let (bytes, _) = crate::ingestion::read_scan_file(path, root, crate::ingestion::MAX_DOCUMENT_BYTES)?;
    ensure!(
        hash(&bytes) == src.file_hash,
        "原表已修改，请重新扫描后再统计"
    );
    let text = if ext == "xlsx" {
        String::new()
    } else {
        crate::ingestion::decode(&bytes)?.0
    };
    let tables = parse(&ext, &bytes, &text)?;
    ensure!(tables.len() <= 16, "工作表过多，请拆分后再分析");
    let mut reports = Vec::new();
    // The selected file name may itself contain category values or operators.
    let request = match candidate.score {
        1000 => path.file_name(),
        500 => path.file_stem(),
        _ => None,
    }
    .and_then(|s| s.to_str())
    .map(|name| question.replacen(name, "", 1))
    .unwrap_or_else(|| question.to_owned());
    ensure!(
        tables.len() == candidate.proofs.len(),
        "工作表索引已变化，请重新扫描"
    );
    for (t, proof) in tables.iter().zip(&candidate.proofs) {
        let view = sql::View::new(t)?;
        let mut report = view.report(&request, false)?;
        if report.get("notice").is_some() {
            return Ok(Some(report));
        }
        report["name"] = json!(t.name);
        report["proof"] = json!(proof);
        reports.push(report);
    }
    if tables.len() == 2
        && ["匹配", "对比", "比较", "差额", "关联", "join", "compare"]
            .iter()
            .any(|s| q.contains(s))
        && let Some(r) = sql::compare(&tables[0], &tables[1])?
    {
        reports.push(r);
    }
    Ok(Some(
        json!({"file":path.file_name().unwrap_or_default().to_string_lossy(),"version":src.version,"proof":obj.id,"views":reports}),
    ))
}
