//! Build a file record with stable chunk IDs and byte/line provenance.
use crate::model::*;
use anyhow::{Result, ensure};
use regex::Regex;
use std::{collections::BTreeMap, path::Path, sync::LazyLock};
#[allow(clippy::too_many_arguments)]
pub(super) fn parse_file(
    file_id: &str,
    source_id: &str,
    path: &str,
    relative: &str,
    digest: &str,
    version: i64,
    encoding: &str,
    text: &str,
    office: &[(usize, u8)],
) -> Result<FileRecord> {
    let title = Path::new(relative)
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    let source = SourceRef {
        source_id: source_id.into(),
        file_id: file_id.into(),
        path: path.into(),
        start_line: 1,
        end_line: text.lines().count().max(1),
        start_offset: 0,
        end_offset: text.len(),
        offset_basis: offset_basis(),
        file_hash: digest.into(),
        file_modified_utc: None,
        version,
        message_id: None,
        page: None,
        visual: None,
    };
    let mut objects = vec![Object {
        summary_title: String::new(),
        id: file_id.into(),
        kind: "file".into(),
        title: title.clone(),
        text: String::new(),
        source: source.clone(),
        symbol: None,
        message: None,
    }];
    let document_id = id("doc", &[file_id]);
    objects.push(Object {
        summary_title: String::new(),
        id: document_id.clone(),
        kind: "document".into(),
        title: title.clone(),
        text: String::new(),
        source: source.clone(),
        symbol: None,
        message: None,
    });
    let json = crate::im_sources::normalize(text, Path::new(path))?;
    let mut im_revisions = Default::default();
    let mut im_heads = Default::default();
    let mut im_conversations = Default::default();
    if let Some(json) = json {
        let parsed = crate::im::parse(&json, &title, &source)?;
        objects.extend(parsed.objects);
        im_revisions = parsed.revisions;
        im_heads = parsed.heads;
        im_conversations = parsed.conversations;
    } else {
        let mut offsets = vec![0];
        for (index, byte) in text.bytes().enumerate() {
            if byte == b'\n' {
                offsets.push(index + 1);
            }
        }
        if offsets.last() != Some(&text.len()) {
            offsets.push(text.len());
        }
        let mut occurrences = BTreeMap::<String, usize>::new();
        let extension = Path::new(relative)
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        for span in crate::chunking::split(text, &extension, &offsets, office) {
            let segment_start = span.bytes.start;
            let segment_end = span.bytes.end;
            let content = &text[span.bytes];
            let text_hash = hash(content.as_bytes());
            let occurrence = occurrences.entry(text_hash.clone()).or_default();
            let mut location = source.clone();
            location.start_line = offsets.partition_point(|offset| *offset <= segment_start);
            location.end_line = offsets
                .partition_point(|offset| *offset < segment_end)
                .max(location.start_line);
            location.start_offset = segment_start;
            location.end_offset = segment_end;
            objects.push(Object {
                summary_title: String::new(),
                id: id("chunk", &[file_id, &text_hash, &occurrence.to_string()]),
                kind: "chunk".into(),
                title: if span.trail.is_empty() {
                    title.clone()
                } else {
                    format!("{title} › {}", span.trail)
                },
                text: content.into(),
                source: location,
                symbol: span.symbol,
                message: None,
            });
            *occurrence += 1;
        }
        static SYMBOL: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r"^\s*(?:(?:pub(?:\([^)]*\))?|async|unsafe)\s+)*(fn|def|class)\s+([A-Za-z_][A-Za-z_0-9]*)").unwrap()
        });
        if text.len() <= crate::chunking::STRUCTURED_TEXT_LIMIT && matches!(extension.as_str(), "rs" | "py") {
            if extension.eq_ignore_ascii_case("py") {
                crate::python_imports::declarations(text, &source, &mut objects);
            }
            let mut seen = BTreeMap::<String, usize>::new();
            for (line, content) in text.lines().enumerate() {
                if let Some(captures) = SYMBOL.captures(content) {
                    let name = captures[2].to_owned();
                    let occurrence = seen.entry(name.clone()).or_default();
                    let mut location = source.clone();
                    location.start_line = line + 1;
                    location.end_line = line + 1;
                    location.start_offset = offsets[line];
                    location.end_offset = offsets.get(line + 1).copied().unwrap_or(text.len());
                    objects.push(Object {
                        summary_title: String::new(),
                        id: id("symbol", &[file_id, &name, &occurrence.to_string()]),
                        kind: "symbol".into(),
                        title: name.clone(),
                        text: content.into(),
                        source: location,
                        symbol: Some(name),
                        message: None,
                    });
                    *occurrence += 1;
                }
            }
        }
    }
    let limit = if text.len() > crate::chunking::STRUCTURED_TEXT_LIMIT && im_conversations.is_empty() {
        26_000
    } else {
        2_000
    };
    ensure!(objects.len() <= limit, "too many objects in a single file");
    Ok(FileRecord {
        id: file_id.into(),
        source_id: source_id.into(),
        relative_path: relative.into(),
        path: path.into(),
        hash: digest.into(),
        version,
        encoding: encoding.into(),
        parser_profile: None,
        objects,
        im_revisions,
        im_heads,
        im_conversations,
    })
}
