//! Source-byte spans for structural indexing. Breadcrumbs never enter evidence text.
use pulldown_cmark::{Event, Options, Parser as Markdown, Tag};
use std::ops::Range;
use tree_sitter::{Language, Node, Parser};

mod native;

const LIMIT: usize = 2_000;
pub(crate) const NATIVE_PROFILE: &str = "c-family-ast-v2";

pub(crate) fn native_source(extension: &str) -> bool {
    matches!(extension, "c" | "cc" | "cpp" | "h" | "hpp")
}
pub(super) const STRUCTURED_TEXT_LIMIT: usize = 2 * 1024 * 1024;

pub(super) struct Span {
    pub bytes: Range<usize>,
    pub trail: String,
    pub symbol: Option<String>,
}

pub(super) fn profile(extension: &str) -> Option<String> {
    match extension {
        "txt" => Some("plain-linked-row-v2".into()),
        "xlsx" | "csv" | "tsv" => Some(format!("table-{extension}-v2")),
        "ipynb" | "ris" | "bib" => Some(format!("records-{extension}-v1")),
        "md" | "markdown" => Some("markdown-structure-v1".into()),
        "docx" => Some("office-docx-outline-v2".into()),
        "py" => Some("python-import-ast-v2".into()),
        name if native_source(name) => Some(NATIVE_PROFILE.into()),
        name if grammar(name).is_some() => Some("code-ast-v1".into()),
        _ => None,
    }
}

fn grammar(extension: &str) -> Option<Language> {
    Some(match extension {
        "rs" => tree_sitter_rust::LANGUAGE.into(),
        "py" => tree_sitter_python::LANGUAGE.into(),
        "c" => tree_sitter_c::LANGUAGE.into(),
        "cc" | "cpp" | "hpp" | "h" => tree_sitter_cpp::LANGUAGE.into(),
        "js" => tree_sitter_javascript::LANGUAGE.into(),
        "ts" => tree_sitter_typescript::LANGUAGE_TYPESCRIPT.into(),
        "java" => tree_sitter_java::LANGUAGE.into(),
        "sql" => tree_sitter_sequel::LANGUAGE.into(),
        _ => return None,
    })
}

fn limited_end(text: &str, from: usize, to: usize) -> usize {
    let mut end = (from + LIMIT).min(to);
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    end
}

fn write_spans(
    text: &str,
    range: Range<usize>,
    boundaries: &[usize],
    trail: &str,
    prose: bool,
    out: &mut Vec<Span>,
) {
    let mut start = range.start;
    while start < range.end {
        let hard = limited_end(text, start, range.end);
        let before = boundaries.partition_point(|offset| *offset <= hard);
        let block = before
            .checked_sub(1)
            .and_then(|index| boundaries.get(index))
            .copied()
            .filter(|end| *end > start);
        let end = if hard == range.end {
            hard
        } else if let Some(end) = block {
            end
        } else {
            let window = &text[start..hard];
            let sentence = prose
                .then(|| {
                    window.char_indices().rev().find_map(|(index, ch)| {
                        (index > LIMIT / 2
                            && ("。！？".contains(ch)
                                || (ch == '.' || ch == '?' || ch == '!')
                                    && window[index + ch.len_utf8()..]
                                        .starts_with(char::is_whitespace)))
                        .then_some(index + ch.len_utf8())
                    })
                })
                .flatten();
            start
                + sentence
                    .or_else(|| {
                        window
                            .rfind('\n')
                            .map(|line| line + 1)
                            .filter(|end| *end >= LIMIT / 3)
                    })
                    .unwrap_or(window.len())
        };
        if !text[start..end].trim().is_empty() {
            out.push(Span {
                bytes: start..end,
                trail: trail.into(),
                symbol: None,
            });
        }
        start = end;
    }
}

fn markdown(text: &str) -> (Vec<(usize, u8, String)>, Vec<usize>) {
    let mut headings = Vec::new();
    let mut blocks = Vec::new();
    let mut depth = 0usize;
    let mut heading = None;
    let parser = Markdown::new_ext(text, Options::ENABLE_TABLES | Options::ENABLE_TASKLISTS);
    for (event, range) in parser.into_offset_iter() {
        match event {
            Event::Start(tag) => {
                if depth == 0
                    && let Tag::Heading { level, .. } = tag
                {
                    heading = Some((range.start, level as u8, String::new()));
                }
                depth += 1;
            }
            Event::End(_) => {
                depth = depth.saturating_sub(1);
                if depth == 0 {
                    blocks.push(range.end);
                    if let Some(item) = heading.take() {
                        headings.push(item);
                    }
                }
            }
            Event::Text(part) | Event::Code(part) => {
                if let Some((_, _, label)) = &mut heading {
                    label.push_str(&part);
                }
            }
            _ => {}
        }
    }
    blocks.sort_unstable();
    blocks.dedup();
    (headings, blocks)
}

fn sections(text: &str, headings: Vec<(usize, u8, String)>, blocks: &[usize], out: &mut Vec<Span>) {
    let mut stack: Vec<(u8, String)> = Vec::new();
    let mut start = 0;
    let breadcrumb = |stack: &[(u8, String)]| {
        stack
            .iter()
            .map(|(_, title)| title.as_str())
            .collect::<Vec<_>>()
            .join(" › ")
    };
    for (offset, level, label) in headings {
        if start < offset {
            write_spans(text, start..offset, blocks, &breadcrumb(&stack), true, out);
        }
        stack.retain(|(old, _)| *old < level);
        let label: String = label
            .trim()
            .chars()
            .filter(|ch| !ch.is_control())
            .take(96)
            .collect();
        if !label.is_empty() {
            stack.push((level, label));
        }
        start = offset;
    }
    write_spans(
        text,
        start..text.len(),
        blocks,
        &breadcrumb(&stack),
        true,
        out,
    );
}

fn node_name(node: Node<'_>, text: &str) -> Option<String> {
    let mut name = node;
    for _ in 0..5 {
        if let Some(found) = name.child_by_field_name("name") {
            name = found;
            break;
        }
        if matches!(
            name.kind(),
            "identifier" | "type_identifier" | "field_identifier"
        ) {
            break;
        }
        name = name
            .child_by_field_name("declarator")
            .or_else(|| name.child_by_field_name("definition"))?;
    }
    let value = text.get(name.byte_range())?;
    (value.len() <= 120 && !value.contains(['\n', '\r', '{', ';'])).then(|| value.to_owned())
}

fn owns_chunk(node: Node<'_>) -> bool {
    matches!(
        node.kind(),
        "function_definition"
            | "function_item"
            | "function_declaration"
            | "method_declaration"
            | "class_definition"
            | "class_declaration"
            | "struct_item"
            | "impl_item"
            | "decorated_definition"
            | "interface_declaration"
            | "enum_declaration"
    )
}

fn ast_region(
    text: &str,
    node: Node<'_>,
    range: Range<usize>,
    trail: &str,
    depth: u8,
    out: &mut Vec<Span>,
) {
    if range.len() <= LIMIT || depth >= 16 || node.is_error() {
        write_spans(text, range, &[], trail, false, out);
        return;
    }
    let mut cursor = node.walk();
    let mut position = range.start;
    let mut boundaries = Vec::new();
    for child in node.named_children(&mut cursor) {
        if child.end_byte() <= position {
            continue;
        }
        if child.end_byte() - position > LIMIT && !boundaries.is_empty() {
            let end = *boundaries.last().unwrap();
            write_spans(text, position..end, &boundaries, trail, false, out);
            position = end;
            boundaries.clear();
        }
        if child.end_byte() - child.start_byte() > LIMIT {
            write_spans(
                text,
                position..child.start_byte(),
                &boundaries,
                trail,
                false,
                out,
            );
            ast_region(text, child, child.byte_range(), trail, depth + 1, out);
            position = child.end_byte();
            boundaries.clear();
        } else {
            boundaries.push(child.end_byte());
        }
    }
    write_spans(text, position..range.end, &boundaries, trail, false, out);
}

fn code(text: &str, language: Language, native: bool, out: &mut Vec<Span>) -> Option<()> {
    if text.len() > 1_048_576 {
        return None;
    }
    let mut parser = Parser::new();
    parser.set_language(&language).ok()?;
    let tree = parser.parse(text, None)?;
    let root = tree.root_node();
    if native {
        return native::split(text, root, out);
    }
    let mut cursor = root.walk();
    let mut position = 0;
    let mut ordinary = Vec::new();
    for node in root.named_children(&mut cursor) {
        if owns_chunk(node) || node.byte_range().len() > LIMIT {
            write_spans(text, position..node.start_byte(), &ordinary, "", false, out);
            ast_region(
                text,
                node,
                node.byte_range(),
                &node_name(node, text).unwrap_or_default(),
                0,
                out,
            );
            position = node.end_byte();
            ordinary.clear();
        } else {
            ordinary.push(node.end_byte());
        }
    }
    write_spans(text, position..text.len(), &ordinary, "", false, out);
    Some(())
}

fn legacy(text: &str, offsets: &[usize]) -> Vec<Span> {
    let mut result = Vec::new();
    let mut start = 0;
    while start + 1 < offsets.len() {
        let mut end = start + 1;
        while end + 1 < offsets.len()
            && end - start < 40
            && offsets[end + 1] - offsets[start] <= LIMIT
        {
            end += 1;
        }
        write_spans(
            text,
            offsets[start]..offsets[end],
            &[],
            "",
            false,
            &mut result,
        );
        start = end;
    }
    result
}

pub(super) fn split(
    text: &str,
    extension: &str,
    offsets: &[usize],
    office: &[(usize, u8)],
) -> Vec<Span> {
    let mut result = Vec::new();
    // Generated sources can have hundreds of thousands of short declarations.
    // Keep complete byte coverage without building a proportionally large AST.
    if text.len() > STRUCTURED_TEXT_LIMIT {
        write_spans(text, 0..text.len(), &[], "", false, &mut result);
        return result;
    }
    match extension {
        "xlsx" | "ipynb" | "csv" | "tsv" | "ris" | "bib" => {
            let mut start = 0;
            let mut pos = 0;
            let mut quoted = false;
            let mut row = 0;
            let header = text
                .lines()
                .next()
                .unwrap_or_default()
                .chars()
                .take(160)
                .collect::<String>();
            for line in text.split_inclusive('\n') {
                let boundary = match extension {
                    "bib" => line.trim_start().starts_with('@'),
                    "ris" => line.starts_with("TY  -"),
                    "ipynb" => line.starts_with("Cell #"),
                    _ => !quoted,
                };
                if boundary && pos > start {
                    let trail = if matches!(extension, "csv" | "tsv") && row > 0 {
                        &header
                    } else {
                        ""
                    };
                    write_spans(text, start..pos, offsets, trail, false, &mut result);
                    if result.len() > 1800 {
                        return legacy(text, offsets);
                    }
                    start = pos;
                    row += 1;
                }
                if matches!(extension, "csv" | "tsv") && line.matches('"').count() % 2 == 1 {
                    quoted = !quoted;
                }
                pos += line.len();
            }
            let trail = if matches!(extension, "csv" | "tsv") && row > 0 {
                &header
            } else {
                ""
            };
            write_spans(text, start..pos, offsets, trail, false, &mut result);
        }
        "md" | "markdown" => {
            let (headings, blocks) = markdown(text);
            sections(text, headings, &blocks, &mut result);
        }
        "docx" => {
            let headings = office
                .iter()
                .map(|(start, level)| {
                    (
                        *start,
                        *level,
                        text[*start..].lines().next().unwrap_or_default().into(),
                    )
                })
                .collect();
            sections(text, headings, offsets, &mut result);
        }
        extension => {
            let native = native_source(extension);
            let parsed = grammar(extension)
                .and_then(|language| code(text, language, native, &mut result));
            if native && (parsed.is_none() || result.len() > 1800) {
                // Dense generated headers can exceed the object cap even with
                // the legacy 40-line splitter. Fall back to complete byte spans.
                result.clear();
                write_spans(text, 0..text.len(), &[], "", false, &mut result);
                return result;
            }
            if parsed.is_none() {
                return legacy(text, offsets);
            }
        }
    }
    if result.len() > 1800 {
        legacy(text, offsets)
    } else {
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn markdown_headings_and_code_fences_stay_with_their_sections() {
        let content = "# Parent\n\n## Previous\n\nOld text.\n\n## New\n\n```sh\n# not a heading\n```\n\nExact 中文.\n";
        let spans = split(content, "md", &[], &[]);
        assert!(spans.iter().any(|span| span.trail == "Parent › New"
            && content[span.bytes.clone()].contains("Exact 中文.")));
        assert!(
            spans
                .iter()
                .all(|span| !span.trail.contains("not a heading"))
        );
    }
    #[test]
    fn cpp_ast_keeps_the_condition_and_return_in_one_chunk() {
        let content = "int irrelevant(int n) { return n; }\nint decide(bool older) { if (older) return 7; return 9; }\n";
        let spans = split(content, "cpp", &[], &[]);
        let entry = spans.iter().find(|span| span.trail == "decide").unwrap();
        assert_eq!(
            &content[entry.bytes.clone()],
            "int decide(bool older) { if (older) return 7; return 9; }"
        );
    }
}
