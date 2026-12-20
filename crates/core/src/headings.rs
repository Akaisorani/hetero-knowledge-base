//! Extractive, language-preserving node labels. Never change the indexed source or evidence.
use crate::model::{FileRecord, Object};

fn width(text: &str) -> usize {
    text.chars().map(|c| if c.is_ascii() { 1 } else { 2 }).sum()
}

fn informative(line: &str) -> bool {
    let key = line.to_lowercase();
    !matches!(
        key.as_str(),
        "overview"
            | "analysis"
            | "example"
            | "summary"
            | "references"
            | "useful link"
            | "参考资料"
            | "参考文献"
            | "introduction"
            | "contents"
            | "outline"
            | "conclusion"
            | "分析"
            | "概述"
            | "引言"
            | "目录"
            | "示例"
            | "小结"
    ) && !key.starts_with("http")
        && !key.contains("://")
        && line.chars().filter(|ch| ch.is_alphabetic()).take(3).count() >= 3
}

fn compact(line: &str) -> String {
    let mut result = String::new();
    for token in line.split_whitespace() {
        if width(&result) + width(token) + 1 > 48 {
            if width(&result) >= 20 {
                break;
            }
            for ch in token.chars() {
                if width(&result) >= 46 {
                    break;
                }
                result.push(ch);
            }
            break;
        }
        if !result.is_empty() {
            result.push(' ')
        }
        result.push_str(token);
    }
    result
        .trim_end_matches([':', '：', '-', '、', ',', '，', '.'])
        .to_string()
}

pub(crate) fn extract(text: &str) -> String {
    // Prefer a slide heading, section heading or self-contained short clause.
    let sample = text.chars().take(1800).collect::<String>();
    let mut best = String::new();
    let mut score = i32::MIN;
    for (i, raw) in sample
        .lines()
        .filter(|l| !l.trim().is_empty())
        .take(14)
        .enumerate()
    {
        let raw = raw.trim();
        let clean = raw
            .trim_start_matches(['#', '*', '•', '▸', '●', '➢', '-', ' ', '\t'])
            .trim_end_matches(['*', '。', '.', '：', ':', ' ']);
        let line = clean
            .split(['。', '！', '？', ';', '；'])
            .next()
            .unwrap_or_default();
        let line = line.split(". ").next().unwrap_or(line);
        if !informative(line) {
            continue;
        }
        let length = width(line);
        let weight = 40 - 6 * i as i32 + if raw.starts_with('#') { 25 } else { 0 }
            - if length > 58 {
                15
            } else if length < 7 {
                10
            } else {
                0
            }
            - if !line.contains("(=") && line.contains(['=', '{', '}']) {
                12
            } else {
                0
            };
        if weight > score {
            score = weight;
            let clause = line.split(['，', ',']).next().unwrap_or(line);
            best = compact(if length > 48 && width(clause) >= 15 {
                clause
            } else {
                line
            });
        }
    }
    best
}

pub(crate) fn label(obj: &Object) -> String {
    if !obj.summary_title.is_empty() {
        return obj.summary_title.clone();
    }
    if let Some(symbol) = &obj.symbol {
        return compact(symbol);
    }
    let section = obj
        .title
        .rsplit_once(" › ")
        .map(|(_, section)| section)
        .unwrap_or("");
    let text = if obj.source.visual.is_some() {
        obj.text.split_once('\n').map_or("", |(_, text)| text)
    } else {
        &obj.text
    };
    let heading = extract(text);
    if informative(section) && (heading.is_empty() || text.trim_start().starts_with('#')) {
        return compact(section);
    }
    heading
}

pub(crate) fn annotate(file: &mut FileRecord) {
    for object in &mut file.objects {
        if object.summary_title.is_empty() {
            object.summary_title = label(object)
        }
    }
    // Never propagate a private message or an arbitrary excerpt to a container.
    if file.objects.iter().any(|o| o.message.is_some()) {
        return;
    }
    let Some(heading) = file
        .objects
        .iter()
        .find(|o| o.kind == "chunk" && !o.summary_title.is_empty())
        .map(|o| o.summary_title.clone())
    else {
        return;
    };
    for object in &mut file.objects {
        if matches!(object.kind.as_str(), "file" | "document") {
            object.summary_title.clone_from(&heading);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn prefers_meaningful_headings() {
        assert_eq!(extract("41\nSolving 1-norm SVM\n"), "Solving 1-norm SVM");
        assert_eq!(
            extract("# 超时与降级策略\n第二段较长的描述文字"),
            "超时与降级策略"
        );
        assert_eq!(
            extract("Analysis\nA stable initialization\n42"),
            "A stable initialization"
        );
        assert_eq!(
            extract("A  Neuron (= a perceptron)\nmk Bias"),
            "A Neuron (= a perceptron)"
        );
        assert!(width(&extract(&"边界".repeat(200))) <= 48);
    }
}

// Derived titles never replace indexed text, proof, vectors or immutable graph files.
// A generation cursor is advanced only after a successful, version-checked batch.
use crate::model::{SourceRef, hash};
use crate::store::Workspace;
use anyhow::{Result, ensure};
use rusqlite::{OptionalExtension, params};
use std::path::{Path, PathBuf};
fn title_key(id: &str, s: &SourceRef) -> String {
    format!(
        "node-title:v1:{}",
        hash(format!("{}:{}:{}", id, s.file_hash, s.version).as_bytes())
    )
}
pub struct Batch {
    data: PathBuf,
    leaf: PathBuf,
    generation: i64,
    cursor: String,
    after: String,
    previous: String,

    rows: Vec<Object>,
}
fn needs_title(text: &str) -> bool {
    let t = text.trim();
    let first = t.lines().next().unwrap_or_default().trim();
    t.chars().count() >= 25
        && !first.starts_with('#')
        && (!informative(first)
            || width(first) > 58
            || first.ends_with(['。', '?', '？', '!', '！', '.'])
            || first.split_whitespace().count() > 10
            || first.contains('|'))
}
impl Batch {
    pub fn excerpts(&self) -> Vec<String> {
        self.rows
            .iter()
            .map(|o| o.text.chars().take(600).collect())
            .collect()
    }
    pub fn finish(self, titles: &[(usize, String)]) -> Result<usize> {
        let ws = Workspace::open(&self.data, None, false)?;
        let _guard = ws.reader()?;
        let leaf = Workspace::open(&self.leaf, None, false)?;
        ensure!(
            leaf.active()? == Some(self.generation),
            "index changed during title maintenance"
        );
        let mut conn = ws.catalog()?;
        let tx = conn.transaction()?;
        let cur = tx
            .query_row(
                "SELECT value FROM knowledge_state WHERE key=?1",
                [&self.cursor],
                |r| r.get::<_, String>(0),
            )
            .optional()?
            .unwrap_or_default();
        ensure!(cur == self.previous, "concurrent title maintenance");
        let mut count = 0;
        for (i, title) in titles {
            let Some(obj) = self.rows.get(*i) else {
                continue;
            };
            let title = title.trim();
            if !informative(title)
                || width(title) > 72
                || title.chars().any(char::is_control)
                || title.contains(['<', '>'])
            {
                continue;
            }
            let key = title_key(&obj.id, &obj.source);
            count += tx.execute(
                "INSERT OR IGNORE INTO knowledge_state(key,value) VALUES(?1,?2)",
                params![key, title],
            )?;
        }
        tx.execute(
            "INSERT OR REPLACE INTO knowledge_state(key,value) VALUES(?1,?2)",
            params![self.cursor, self.after],
        )?;
        tx.commit()?;
        Ok(count)
    }
}
pub fn pending(data: &Path, root: &Path) -> Result<(bool, Option<Batch>)> {
    let ws = Workspace::open(data, None, false)?;
    let _guard = ws.reader()?;
    let root = crate::ingestion::canonical(root)?;
    let part = crate::large_source::list(data)?
        .into_iter()
        .find(|s| s.enabled && s.root == root);
    let targets = if let Some(s) = &part {
        crate::large_source::leaves(&ws, Some(&s.id))?
    } else {
        vec![data.to_owned()]
    };
    let db = ws.catalog()?;
    for path in targets {
        let leaf = Workspace::open(&path, None, false)?;
        let Some(generation) = leaf.active()? else {
            continue;
        };
        let Some((source, _)) = leaf.roots()?.into_iter().find(|(_, r)| r == &root) else {
            continue;
        };
        let cursor = format!(
            "node-cursor:v1:{}:{generation}",
            hash(format!("{}:{source}", path.display()).as_bytes())
        );
        let previous = db
            .query_row(
                "SELECT value FROM knowledge_state WHERE key=?1",
                [&cursor],
                |r| r.get::<_, String>(0),
            )
            .optional()?
            .unwrap_or_default();
        if previous == "~" {
            continue;
        }
        let conn = leaf.catalog()?;
        let mut stmt=conn.prepare("SELECT object_json FROM knowledge_objects WHERE generation=?1 AND source_id=?2 AND object_id>?3 ORDER BY object_id LIMIT 512")?;
        let mut rows = vec![];
        let mut after = "~".to_string();
        for (i, result) in stmt
            .query_map(params![generation, source, previous], |r| {
                r.get::<_, String>(0)
            })?
            .enumerate()
        {
            let obj: Object = serde_json::from_str(&result?)?;
            let id = obj.id.clone();
            if obj.kind == "chunk"
                && needs_title(&obj.text)
                && !db.query_row(
                    "SELECT EXISTS(SELECT 1 FROM knowledge_state WHERE key=?1)",
                    [title_key(&obj.id, &obj.source)],
                    |r| r.get::<_, bool>(0),
                )?
                && leaf.verify_source(&obj.source, &root).is_ok()
            {
                rows.push(obj);
            }
            if rows.len() == 12 || i == 511 {
                after = id;
                break;
            }
        }
        return Ok((
            part.is_some(),
            Some(Batch {
                data: data.into(),
                leaf: path,
                generation,
                cursor,
                previous,
                after,
                rows,
            }),
        ));
    }
    Ok((part.is_some(), None))
}
pub(crate) fn apply(ws: &Workspace, hits: &mut [crate::Evidence]) -> Result<()> {
    let db = ws.catalog()?;
    let mut stmt = db.prepare("SELECT value FROM knowledge_state WHERE key=?1")?;
    for h in hits {
        if let Some(title) = stmt
            .query_row([title_key(&h.object_id, &h.source)], |r| {
                r.get::<_, String>(0)
            })
            .optional()?
        {
            h.summary_title = title;
        }
    }
    Ok(())
}
