//! A worksheet is one logical table. Keep small tables intact; publish a
//! bounded searchable view for large ones. SQL always reads a verified version.
use crate::{
    model::{FileRecord, Object, hash, id},
    store::Workspace,
};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, params_from_iter};
use serde_json::{Value, json};
use std::{collections::BTreeMap, path::Path};

pub(crate) struct Table {
    pub name: String,
    pub rows: Vec<(usize, Vec<String>)>,
}
mod route;
mod sql;
pub use route::query;

pub(crate) fn parse(ext: &str, bytes: &[u8], text: &str) -> Result<Vec<Table>> {
    if ext == "xlsx" {
        return crate::office::xlsx(bytes);
    }
    let mut reader = csv::ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .delimiter(if ext == "tsv" { b'\t' } else { b',' })
        .from_reader(text.as_bytes());
    let mut rows = Vec::new();
    let mut count = 0;
    let mut cursor = 0;
    let mut line = 1;
    let input = text.as_bytes();
    for row in reader.records() {
        let row = row?;
        ensure!(row.len() <= 512, "too many columns for a table view");
        count += row.len();
        ensure!(count <= 1_000_000, "table exceeds cell budget");
        // csv can position a record on the LF of the preceding CRLF, or
        // before skipped blank lines. Count physical lines once, including
        // embedded newlines in earlier quoted fields.
        let start = row.position().context("missing record position")?.byte() as usize;
        while cursor < start || matches!(input.get(cursor), Some(b'\r' | b'\n')) {
            match input[cursor] {
                b'\r' => line += 1,
                b'\n' if cursor == 0 || input[cursor - 1] != b'\r' => line += 1,
                _ => {}
            }
            cursor += 1;
        }
        if row.iter().any(|s| !s.is_empty()) {
            rows.push((line, row.iter().map(str::to_owned).collect()));
        }
    }
    Ok(if rows.is_empty() {
        vec![]
    } else {
        vec![Table {
            name: ext.to_uppercase(),
            rows,
        }]
    })
}

fn column(mut i: usize) -> String {
    let mut name = String::new();
    loop {
        name.insert(0, (b'A' + (i % 26) as u8) as char);
        if i < 26 {
            break;
        }
        i = i / 26 - 1;
    }
    name
}
impl Table {
    fn headers(&self) -> Vec<String> {
        let mut names = Vec::new();
        for i in 0..self.rows.iter().map(|(_, r)| r.len()).max().unwrap_or(0) {
            let mut name = self.rows[0]
                .1
                .get(i)
                .map(|s| s.trim())
                .unwrap_or("")
                .to_owned();
            if name.is_empty() || names.contains(&name) {
                name = format!("{} [{}]", name, column(i));
            }
            names.push(name);
        }
        names
    }
    fn line(&self, i: usize, ext: &str) -> String {
        let (line, values) = &self.rows[i];
        if ext != "xlsx" {
            let delim = if ext == "tsv" { '\t' } else { ',' };
            return values
                .iter()
                .map(|v| {
                    if v.contains([delim, '\n', '\r', '"']) {
                        format!("\"{}\"", v.replace('"', "\"\""))
                    } else {
                        v.clone()
                    }
                })
                .collect::<Vec<_>>()
                .join(&delim.to_string());
        }
        values
            .iter()
            .enumerate()
            .filter(|(_, v)| !v.is_empty())
            .map(|(j, v)| {
                let header = self.rows[0]
                    .1
                    .get(j)
                    .filter(|s| i > 0 && !s.is_empty())
                    .map(|h| format!(" [{}]", h.chars().take(100).collect::<String>()))
                    .unwrap_or_default();
                format!("{}!{}{}{} = {}", self.name, column(j), line, header, v)
            })
            .collect::<Vec<_>>()
            .join(" | ")
    }
}

pub(crate) fn index(file: &mut FileRecord, tables: Vec<Table>, ext: &str) -> Result<()> {
    let base = file.objects[0].clone();
    let mut offset = 0;
    for (sheet, t) in tables.into_iter().enumerate() {
        ensure!(
            t.rows.iter().all(|(_, r)| r.len() <= 512),
            "too many columns for a table view"
        );
        let headers = t.headers();
        let title = format!(
            "{} · {} · {}",
            base.title,
            t.name,
            headers.join(" / ").chars().take(160).collect::<String>()
        );
        let large = t.rows.len() > 257
            || t.rows
                .iter()
                .flat_map(|(_, r)| r)
                .map(String::len)
                .sum::<usize>()
                > 128 * 1024;
        let mut push = |text: String, start: usize, end: usize| {
            let mut source = base.source.clone();
            source.start_line = t.rows[start].0;
            source.end_line = t.rows[end].0;
            source.start_offset = offset;
            offset += text.len();
            source.end_offset = offset;
            source.offset_basis = if large {
                "table-summary-v1"
            } else if ext == "xlsx" {
                "office-xlsx-cells-utf8-v2"
            } else {
                "table-records-v2"
            }
            .into();
            file.objects.push(Object {
                id: id(
                    "chunk",
                    &[
                        &file.id,
                        &sheet.to_string(),
                        &start.to_string(),
                        &hash(text.as_bytes()),
                    ],
                ),
                source,
                title: title.clone(),
                summary_title: String::new(),
                text,
                kind: "chunk".into(),
                symbol: None,
                message: None,
            });
        };
        if large {
            let view = sql::View::new(&t)?;
            push(view.summary(&title)?, 0, t.rows.len() - 1);
        } else {
            let mut start = 0;
            let mut block = String::new();
            for i in 0..t.rows.len() {
                let line = t.line(i, ext);
                if !block.is_empty() && (i - start >= 16 || block.len() + line.len() > 1550) {
                    push(std::mem::take(&mut block), start, i - 1);
                    start = i;
                }
                if !block.is_empty() {
                    block.push('\n')
                }
                block.push_str(&line);
            }
            if !block.is_empty() {
                push(block, start, t.rows.len() - 1);
            }
        }
    }
    ensure!(file.objects.len() <= 2000, "too many table blocks");
    Ok(())
}
