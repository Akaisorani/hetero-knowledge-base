//! Materialize a small, auditable semantic view. No source rows or credentials
//! are copied. One server-side aggregation supplies all periods in one snapshot.
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fmt::Write,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(serde::Deserialize)]
struct Point {
    bucket: i64,
    period: i64,
    samples: i64,
    valid: i64,
    low: Option<i64>,
    high: Option<i64>,
    revenue: Option<i64>,
}

fn midpoint(mut v: Vec<i128>) -> i128 {
    v.sort_unstable();
    (v[(v.len() - 1) / 2] + v[v.len() / 2]) / 2
}
fn label(v: Option<i64>) -> String {
    v.map_or("NULL".into(), |n| n.to_string())
}

fn summary(
    points: &[Point],
    title: &str,
    dimension: &str,
    bucket: i64,
    all: i128,
) -> Result<(String, usize)> {
    let totals: Vec<i128> = points
        .iter()
        .filter_map(|p| p.revenue.map(i128::from))
        .collect();
    let sum = totals.iter().sum::<i128>();
    let center = (!totals.is_empty()).then(|| midpoint(totals.clone()));
    let mad = center.map(|m| midpoint(totals.iter().map(|v| (v - m).abs()).collect()));
    let mut text = format!("# {title} · {dimension}={bucket}\n\n");
    if let Some(median) = center {
        writeln!(
            text,
            "有效期间 {}，累计 {sum}，期间总额中位数 {median}。",
            totals.len()
        )?;
        if all > 0 && sum >= 0 {
            writeln!(
                text,
                "占全部有效分组净额 {:.2}%。",
                100. * sum as f64 / all as f64
            )?;
        }
    } else {
        text.push_str("各期金额均缺失。\n");
    }
    let mut previous: Option<(i64, i128)> = None;
    let mut anomalies = 0;
    let mut details = String::new();
    for p in points {
        let current = p.revenue.map(i128::from);
        let delta = previous
            .zip(current)
            .filter(|((id, _), _)| id.checked_add(1) == Some(p.period))
            .map(|((_, before), now)| now - before);
        if let (Some(m), Some(d), Some(now)) = (center, mad, current)
            && totals.len() >= 6
            && (now - m).abs() > 6 * d.max(1)
            && (now - m).abs() * 20 >= m.abs()
        {
            anomalies += 1;
            writeln!(
                text,
                "第 {} 期{}异常候选，总额 {now}，{}。需核对原表，未推定原因。",
                p.period,
                if now > m { "上升" } else { "下降" },
                delta.map_or("无连续前期".into(), |v| format!("环比变化 {v:+}"))
            )?;
        }
        writeln!(
            details,
            "| {} | {} | {} | {} | {} | {} | {} |",
            p.period,
            p.samples,
            p.samples - p.valid,
            label(p.low),
            label(p.high),
            label(p.revenue),
            delta.map_or("—".into(), |v| format!("{v:+}"))
        )?;
        previous = current.map(|v| (p.period, v));
    }
    text.push_str("\n| 期间 | 笔数 | 缺失 | 最小 | 最大 | 总额 | 较上期变化 |\n|---|---|---|---|---|---|---|\n");
    text.push_str(&details);
    Ok((text, anomalies))
}

pub async fn run(
    data: &Path,
    fields: [&str; 4],
    title: &str,
    output: Option<&Path>,
    timeout: u64,
) -> Result<Value> {
    let [table, dim, time, metric] = fields;
    ensure!(
        !title.trim().is_empty() && title.len() <= 256 && !title.chars().any(char::is_control),
        "provide a short single-line label including units"
    );
    ensure!(
        dim != time && dim != metric && time != metric,
        "choose three different columns"
    );
    let catalog = kb_core::unified::catalog_with_external(false)?;
    let entry = catalog["tables"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["name"] == table && t.get("pushdown").is_some())
        .context("expected a registered external table")?;
    for field in [dim, time, metric] {
        ensure!(
            entry["columns"]
                .as_array()
                .unwrap()
                .iter()
                .any(|c| c["name"] == field),
            "unknown column {field}"
        );
    }
    let (schema, name) = table.split_once('.').context("use schema.table")?;
    let rollup = entry["insight_rollup"] == true;
    let sql = if rollup {
        for (i, field) in [dim, time, metric].iter().enumerate() {
            ensure!(
                entry["columns"][i]["name"].as_str() == Some(*field),
                "use the published rollup keys in manifest order"
            );
        }
        format!(
            r#"SELECT "{dim}" AS bucket, "{time}" AS period, kb_samples AS samples, kb_valid AS valid, kb_low AS low, kb_high AS high, "{metric}" AS revenue FROM "{schema}"."{name}" LIMIT 4097"#
        )
    } else {
        format!(
            r#"SELECT "{dim}" AS bucket, "{time}" AS period, COUNT(*) AS samples, COUNT("{metric}") AS valid, MIN("{metric}") AS low, MAX("{metric}") AS high, SUM("{metric}") AS revenue FROM "{schema}"."{name}" WHERE "{dim}" IS NOT NULL AND "{time}" IS NOT NULL GROUP BY "{dim}", "{time}" LIMIT 4097"#
        )
    };
    let prepared = kb_core::unified::prepare_agent(data, None, &sql, timeout, &[]).await?;
    let plan = &prepared.plan().physical_text;
    ensure!(
        rollup
            || (!plan.contains("AggregateExec")
                && plan.contains("GROUP BY")
                && plan.contains("SUM(")),
        "source cannot aggregate this metric remotely; refusing raw data transfer"
    );
    let report = prepared.execute(4097).await?;
    let points: Vec<Point> = serde_json::from_value(report.rows)?;
    ensure!(
        !points.is_empty() && points.len() <= 4096,
        "expected 1–4096 groups; use a coarser view"
    );
    let mut unique = std::collections::HashSet::new();
    for p in &points {
        ensure!(
            unique.insert((p.bucket, p.period))
                && p.samples > 0
                && p.valid >= 0
                && p.valid <= p.samples
                && (if p.valid == 0 {
                    p.low.is_none() && p.high.is_none() && p.revenue.is_none()
                } else {
                    matches!((p.low,p.high,p.revenue),(Some(l),Some(h),Some(s)) if l<=h && (l as i128*p.valid as i128..=h as i128*p.valid as i128).contains(&(s as i128)))
                }),
            "invalid or duplicate summary bucket"
        );
    }
    let count = points.len();
    let all = points
        .iter()
        .filter_map(|p| p.revenue)
        .map(i128::from)
        .sum();
    let mut groups: BTreeMap<i64, Vec<Point>> = BTreeMap::new();
    for p in points {
        groups.entry(p.bucket).or_default().push(p);
    }
    let mut anomalies = 0;
    let mut docs = vec![];
    let timestamp = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    for (key, mut series) in groups {
        series.sort_by_key(|p| p.period);
        let (mut text, n) = summary(&series, title, dim, key, all)?;
        anomalies += n;
        writeln!(
            text,
            "\n来源 {table}，生成时间 Unix {timestamp}。排除维度或期间为空的记录。至少六个有效期间时，偏离中位数超过 6 × max(MAD, 1) 且达到中位数绝对值的 5% 标为候选。只计算连续整数期间的变化。\n\n```sql\n{sql}\n```"
        )?;
        docs.push((format!("{dim}-{key}.md"), text));
    }
    let hash = |text: &str| format!("{:x}", Sha256::digest(text.as_bytes()));
    let mut card_hashes = BTreeMap::new();
    let mut contents = vec![];
    for (name, text) in docs {
        let text = if output.is_some() {
            text
        } else {
            text.replace(
                &format!("生成时间 Unix {timestamp}。"),
                "自动维护的汇总快照。",
            )
        };
        card_hashes.insert(name.clone(), hash(&text));
        contents.push((name, text));
    }
    let digest = hash(&serde_json::to_string(&card_hashes)?);
    let (directory, changed) = if let Some(dir) = output {
        std::fs::create_dir(dir)
            .context("choose a new output directory under an existing parent")?;
        for (name, text) in &contents {
            std::fs::write(dir.join(name), text)?;
        }
        (dir.to_owned(), true)
    } else {
        let id = hash(&serde_json::to_string(&(data, fields))?);
        let parent = data
            .parent()
            .context("expected a library path")?
            .join(".heterokb-views")
            .join(id);
        std::fs::create_dir_all(&parent)?;
        let current = parent.join("current");
        let previous = parent.join("previous");
        let _lock = ViewLock::take(&parent)?;
        if previous.exists() && !current.exists() {
            std::fs::rename(&previous, &current)?;
        }
        let old = validate(&current)?;
        let changed = old.as_ref() != Some(&card_hashes);
        if changed {
            let staging = tempfile::tempdir_in(&parent)?;
            for (name, text) in &contents {
                let file = staging.path().join(name);
                std::fs::write(&file, text)?;
                // A changed bucket must not invalidate metadata for the rest.
                // Use independent files so an edit cannot mutate both snapshots.
                if old.as_ref().and_then(|hashes| hashes.get(name)) == card_hashes.get(name) {
                    let modified = std::fs::metadata(current.join(name))?.modified()?;
                    std::fs::File::options()
                        .write(true)
                        .open(file)?
                        .set_modified(modified)?;
                }
            }
            std::fs::write(
                staging.path().join(".view.json"),
                serde_json::to_vec(&card_hashes)?,
            )?;
            if let Some(files) = validate(&previous)? {
                for file in files.keys() {
                    std::fs::remove_file(previous.join(file))?;
                }
                std::fs::remove_file(previous.join(".view.json"))?;
                std::fs::remove_dir(&previous)?;
            }
            if old.is_some() {
                std::fs::rename(&current, &previous)?;
            }
            if let Err(err) = std::fs::rename(staging.path(), &current) {
                if old.is_some() {
                    std::fs::rename(previous, &current)?;
                }
                return Err(err.into());
            }
        }
        (current, changed)
    };
    Ok(
        json!({"incremental_source":rollup,"directory":directory,"changed":changed,"groups":count,"documents":contents.len(),"anomaly_candidates":anomalies,
        "snapshot_sha256":digest,"source_sql":sql,"elapsed_ms":report.elapsed_ms,"operators":report.multimodal}),
    )
}

struct ViewLock(std::fs::File);
impl ViewLock {
    fn take(dir: &Path) -> Result<Self> {
        let file = std::fs::File::options()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(dir.join("view.lock"))?;
        file.try_lock()
            .context("insight refresh is already running")?;
        Ok(Self(file))
    }
}
impl Drop for ViewLock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

// Never replace a folder that does not exactly match our previous publication.
fn validate(dir: &Path) -> Result<Option<BTreeMap<String, String>>> {
    if !dir.try_exists()? {
        return Ok(None);
    }
    ensure!(
        dir.symlink_metadata()?.is_dir(),
        "invalid snapshot directory"
    );
    let manifest = dir.join(".view.json");
    let meta = manifest.symlink_metadata()?;
    ensure!(
        meta.is_file() && meta.len() <= 1048576,
        "invalid snapshot manifest"
    );
    let hashes: BTreeMap<String, String> = serde_json::from_slice(&std::fs::read(&manifest)?)?;
    let mut count = 0;
    for entry in std::fs::read_dir(dir)? {
        let entry = entry?;
        let name = entry
            .file_name()
            .into_string()
            .map_err(|_| anyhow::anyhow!("unexpected snapshot file"))?;
        if name == ".view.json" {
            continue;
        }
        ensure!(
            entry.file_type()?.is_file()
                && name.ends_with(".md")
                && entry.metadata()?.len() <= 4 * 1024 * 1024,
            "unexpected snapshot file"
        );
        let digest = format!("{:x}", Sha256::digest(std::fs::read(entry.path())?));
        ensure!(
            hashes.get(&name) == Some(&digest),
            "snapshot modified externally"
        );
        count += 1;
    }
    ensure!(count == hashes.len(), "incomplete snapshot");
    Ok(Some(hashes))
}
