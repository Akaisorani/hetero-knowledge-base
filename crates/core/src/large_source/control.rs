use super::*;
use serde_json::{Value, json};

fn source(data: &Path, id: &str) -> Result<crate::workspace::Source> {
    crate::workspace::sources(data)?
        .into_iter()
        .find(|s| s.source_id == id && s.enabled && !s.file)
        .context("需要已启用的目录来源")
}

fn checked(root: &Path, relative: &Path) -> Result<PathBuf> {
    ingestion::check_source_root(root)?;
    let mut path = root.to_owned();
    ensure!(
        canonical(root)? == root && !is_link(&fs::symlink_metadata(root)?),
        "source changed"
    );
    for c in relative.components() {
        ensure!(matches!(c, std::path::Component::Normal(_)), "invalid path");
        path.push(c);
        ensure!(
            !ingestion::excluded(&path) && !is_link(&fs::symlink_metadata(&path)?),
            "excluded path"
        );
    }
    ensure!(canonical(&path)? == path, "source path changed");
    Ok(path)
}

pub struct BrowseOptions<'a> {
    pub offset: usize,
    pub filter: &'a str,
    pub term: &'a str,
    pub extensions: Option<BTreeSet<String>>,
    pub exclude: &'a str,
}

/// One live directory per request. No content reads or full-workspace deserialization.
pub fn browse(
    data: &Path,
    id: &str,
    relative: &Path,
    options: BrowseOptions<'_>,
) -> Result<Value> {
    let BrowseOptions { offset, filter, term, mut extensions, exclude } = options;
    let src = source(data, id)?;
    let exclude = if src.sharded {
        super::configuration(data, id)?.exclude
    } else {
        exclude.to_owned()
    };
    let rules = crate::scan_policy::Rules::parse(&exclude)?;
    ensure!(!rules.excludes_tree(relative), "目录已被排除");
    let folder = checked(&src.root, relative)?;
    let ws = Workspace::open(data, None, false)?;
    let _lease = ws.reader()?;
    let catalog = ws.catalog()?;
    let stamped = catalog.table_exists(None, "indexed_stamps")?;
    let plan = if src.sharded {
        let entry = registration(&ws, id)?;
        extensions = entry.config.extensions;
        plan_db(&entry.directory, false)?
    } else {
        None
    };
    let mut rows = vec![];
    let mut counts = std::collections::BTreeMap::<&str, usize>::new();
    let mut matched = 0;
    let term = term.to_lowercase();
    let mut skipped = 0;
    for item in fs::read_dir(&folder)? {
        crate::work_budget::charge(0, 1);
        let Ok(item) = item else {
            skipped += 1;
            continue;
        };
        let path = item.path();
        if ingestion::excluded(&path) || rules.excludes(path.strip_prefix(&src.root)?) {
            continue;
        }
        let Ok(info) = fs::symlink_metadata(&path) else {
            skipped += 1;
            continue;
        };
        if is_link(&info) || !(info.is_file() || info.is_dir()) {
            continue;
        }
        let rel = path.strip_prefix(&src.root)?;
        let name = item.file_name().to_string_lossy().into_owned();
        let ext = path
            .extension()
            .unwrap_or_default()
            .to_string_lossy()
            .to_lowercase();
        let eligible = ingestion::supported(&path)
            && extensions.as_ref().is_none_or(|set| set.contains(&ext))
            && info.len() <= ingestion::file_limit(&path, &ScanOptions::default());
        let state = if info.is_dir() {
            "folder"
        } else if src.sharded {
            let row = if let Some(db) = &plan {
                db.query_row(
                    "SELECT stamp,dirty OR bytes<>?2,removed FROM inventory WHERE path=?1",
                    params![rel.to_string_lossy(), info.len() as i64],
                    |r| {
                        Ok((
                            r.get::<_, String>(0)?,
                            r.get::<_, bool>(1)?,
                            r.get::<_, bool>(2)?,
                        ))
                    },
                )
                .optional()?
            } else {
                None
            };
            match row {
                Some((old, false, false))
                    if old == stamp(&info) || old.starts_with(&format!("{}:", stamp(&info))) =>
                {
                    "indexed"
                }
                Some((_, true, _)) => "pending",
                Some(_) => "changed",
                None if eligible => "new",
                None => "other",
            }
        } else {
            let sql = if stamped {
                "SELECT s.modified FROM files f LEFT JOIN indexed_stamps s USING(file_id) WHERE f.source_id=?1 AND f.path=?2"
            } else {
                "SELECT NULL FROM files WHERE source_id=?1 AND path=?2"
            };
            let old = catalog
                .prepare_cached(sql)?
                .query_row(params![id, path.to_string_lossy()], |r| {
                    r.get::<_, Option<String>>(0)
                })
                .optional()?;
            match old {
                Some(Some(t))
                    if info.modified().is_ok_and(|time| {
                        chrono::DateTime::<chrono::Utc>::from(time)
                            .to_rfc3339_opts(chrono::SecondsFormat::Nanos, true)
                            != t
                    }) =>
                {
                    "changed"
                }
                Some(None) => "unverified",
                Some(_) => "indexed",
                None if eligible => "new",
                None => "other",
            }
        };
        *counts.entry(state).or_default() += 1;
        if (!filter.is_empty() && filter != state) || !name.to_lowercase().contains(&term) {
            continue;
        }
        if matched >= offset && rows.len() < 80 {
            rows.push(json!({"name":name,"relative":rel,"state":state,"bytes":info.len(),"eligible":eligible && info.is_file()}));
        }
        matched += 1;
    }
    rows.sort_by_key(|v| {
        (
            v["state"] != "folder",
            v["name"].as_str().unwrap_or("").to_lowercase(),
        )
    });
    Ok(
        json!({"rows":rows,"counts":counts,"matched":matched,"skipped":skipped,"parent":relative.parent()}),
    )
}

pub async fn control(
    data: &Path,
    id: &str,
    action: &str,
    relative: &Path,
    extensions: Option<BTreeSet<String>>,
    exclude: &str,
    progress: Option<fn(ScanProgress<'_>)>,
) -> Result<Value> {
    let src = source(data, id)?;
    if !src.sharded {
        ensure!(
            action == "priority" && !relative.as_os_str().is_empty(),
            "invalid source task"
        );
        let opts = ScanOptions {
            exclude: exclude.into(),
            priority_file: Some(relative.to_owned()),
            expected_source_id: Some(id.into()),
            extensions,
            progress,
            ..Default::default()
        };
        let report = crate::ingest(data, &src.root, opts).await?;
        if let Some(failure) = report.scan.failures.first() {
            anyhow::bail!("文件解析未完成（{}）{}", relative.display(), failure.reason);
        }
        ensure!(report.scan.failed_paths == 0, "文件解析未完成（{}）", relative.display());
        return Ok(json!({"generation":report.generation,"done":true}));
    }
    let ws = Workspace::open(data, None, false)?;
    let entry = registration(&ws, id)?;
    let db = plan_db(&entry.directory, true)?.context("no plan")?;
    match action {
        "pause" | "resume" => {
            db.execute(
                "UPDATE scheduler SET paused=?1 WHERE singleton=1",
                [action == "pause"],
            )?;
        }
        "priority" => {
            ensure!(
                !crate::scan_policy::Rules::parse(&entry.config.exclude)?.excludes_tree(relative),
                "已被排除"
            );
            let path = checked(&src.root, relative)?;
            ensure!(
                path.is_file() && ingestion::supported(&path),
                "unsupported priority target"
            );
            db.execute(
                "UPDATE scheduler SET priority=?1 WHERE singleton=1",
                [relative.to_string_lossy()],
            )?;
        }
        _ => anyhow::bail!("invalid control"),
    }
    Ok(json!({"queued":true}))
}
