//! C/C++ index anchors. An include guard or namespace is a container, never
//! the definition of all enclosed statements. Keep evidence byte-exact.
use super::{LIMIT, Span, ast_region, write_spans};
use tree_sitter::Node;

fn anchor(node: Node<'_>) -> Option<(Node<'_>, bool)> {
    match node.kind() {
        "preproc_def" | "preproc_function_def" => Some((node.child_by_field_name("name")?, true)),
        "function_definition" | "declaration" | "field_declaration" | "type_definition" => {
            let mut name = node.child_by_field_name("declarator")?;
            let mut function = false;
            for _ in 0..12 {
                match name.kind() {
                    "identifier" | "field_identifier" | "type_identifier" => {
                        if node.kind() == "type_definition" {
                            return Some((name, true));
                        }
                        return function.then_some((name, node.kind() == "function_definition"));
                    }
                    "qualified_identifier" => name = name.child_by_field_name("name")?,
                    "function_declarator" => {
                        function = true;
                        name = name.child_by_field_name("declarator")?;
                    }
                    "reference_declarator" => name = name.named_child(0)?,
                    "pointer_declarator" => name = name.child_by_field_name("declarator")?,
                    _ => break,
                }
            }
            None
        }
        _ => None,
    }
}

fn visit(
    text: &str,
    node: Node<'_>,
    depth: u8,
    pos: &mut usize,
    out: &mut Vec<Span>,
) -> Option<()> {
    if depth > 24 || node.start_byte() < *pos {
        return Some(());
    }
    // Broken conditional compilation can leave a valid declarator directly
    // inside ERROR with its type and opening brace as separate siblings.
    // Only claim the signature. A matching function end is not guaranteed.
    if node.parent().is_some_and(|p| p.is_error())
        && matches!(node.kind(), "pointer_declarator" | "function_declarator")
        && !node.has_error()
        && let Some(ty) = node.prev_sibling()
        && matches!(
            ty.kind(),
            "type_identifier" | "primitive_type" | "qualified_identifier"
        )
        && ty.start_byte() >= *pos
        && ty.end_position().row == node.start_position().row
        && node
            .next_sibling()
            .is_some_and(|n| matches!(n.kind(), "{" | "compound_statement"))
        && node.end_byte() - ty.start_byte() <= LIMIT
    {
        let declarator = if node.kind() == "pointer_declarator" {
            node.child_by_field_name("declarator")
        } else {
            Some(node)
        };
        if let Some(func) = declarator.filter(|n| n.kind() == "function_declarator")
            && let Some(id) = func.child_by_field_name("declarator")
            && id.kind() == "identifier"
            && (1..=160).contains(&id.byte_range().len())
        {
            let symbol = &text[id.byte_range()];
            write_spans(text, *pos..ty.start_byte(), &[], "", false, out);
            out.push(Span {
                bytes: ty.start_byte()..node.end_byte(),
                trail: symbol.into(),
                symbol: Some(symbol.into()),
            });
            *pos = node.end_byte();
            return (out.len() <= 1800).then_some(());
        }
    }
    if let Some((name, definition)) = anchor(node) {
        let symbol = text.get(name.byte_range())?;
        if symbol.is_empty() || symbol.len() > 160 {
            return Some(());
        }
        let mut range = node.byte_range();
        // Include the documentation immediately attached to short definitions.
        // Never mix in the previous statement's trailing comment.
        if node.kind() == "function_definition"
            && let Some(doc) = node.prev_named_sibling()
            && doc.kind() == "comment"
            && doc.start_byte() >= *pos
            && range.end - doc.start_byte() <= LIMIT
            && text[doc.end_byte()..range.start].trim().is_empty()
            && node.start_position().row == doc.end_position().row + 1
            && doc.start_position().column == 0
        {
            range.start = doc.start_byte();
        }
        write_spans(text, *pos..range.start, &[], "", false, out);
        let first = out.len();
        *pos = range.end;
        // A large named aggregate is frequently referenced by many shorter
        // use sites. Give its opening declaration a precise source location.
        if node.kind() == "type_definition"
            && range.len() > 384
            && let Some(ty) = node.child_by_field_name("type")
            && let Some(tag) = ty.child_by_field_name("name")
            && text.get(tag.byte_range()) == Some(symbol)
            && let Some(body) = ty.child_by_field_name("body")
        {
            let opening = body.start_byte() + 1;
            if opening < range.end && opening <= range.start + LIMIT {
                write_spans(text, range.start..opening, &[], symbol, false, out);
                if let Some(span) = out.get_mut(first) {
                    span.symbol = Some(symbol.into());
                }
                write_spans(text, opening..range.end, &[], symbol, false, out);
                return (out.len() <= 1800).then_some(());
            }
        }
        ast_region(text, node, range, symbol, 0, out);
        if definition
            && let Some(span) = out[first..]
                .iter_mut()
                .find(|s| s.bytes.start <= name.start_byte() && name.end_byte() <= s.bytes.end)
        {
            span.symbol = Some(symbol.into());
        }
        // Dense generated headers must not exceed the caller's object budget.
        return (out.len() <= 1800).then_some(());
    }
    if matches!(
        node.kind(),
        // An unmatched conditional can make a whole file an ERROR node,
        // while the enclosed function definitions remain intact.
        "translation_unit"
            | "ERROR"
            | "preproc_if"
            | "preproc_ifdef"
            | "preproc_else"
            | "preproc_elif"
            | "namespace_definition"
            | "declaration_list"
            | "linkage_specification"
            | "template_declaration"
            | "class_specifier"
            | "struct_specifier"
            | "field_declaration_list"
    ) {
        let mut cursor = node.walk();
        for child in node.named_children(&mut cursor) {
            visit(text, child, depth + 1, pos, out)?;
        }
    }
    Some(())
}

pub(super) fn split(text: &str, root: Node<'_>, out: &mut Vec<Span>) -> Option<()> {
    let mut pos = 0;
    visit(text, root, 0, &mut pos, out)?;
    write_spans(text, pos..text.len(), &[], "", false, out);
    Some(())
}

#[cfg(test)]
mod tests {
    use crate::ingestion::{ScanOptions, canonical, relations, scan};
    use anyhow::Result;
    use std::fs;

    #[test]
    fn native_header_and_implementation_use_real_spans() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let root = canonical(tmp.path())?;
        let header = "#ifndef STORE_H\n#define STORE_H\n#define SLOT_MASK 0xff\n#define SLOT(t) \\\n    ((t) & SLOT_MASK)\nextern int *fetch(int key);\n#endif\n";
        fs::write(root.join("store.h"), header)?;
        fs::write(
            root.join("store.cpp"),
            "namespace store {\n/* lookup */\nint *fetch(int key) { return pool + SLOT(key); }\n}\n",
        )?;
        fs::write(
            root.join("user.cpp"),
            "int *read_one(int k) { return fetch(k); }",
        )?;
        let opts = ScanOptions::default();
        let (mut files, report) = scan(&root, "lib", &[], &opts)?;
        assert_eq!(report.added, 3);
        let edges = relations(&files);
        let objects = files
            .iter()
            .flat_map(|f| f.objects.iter())
            .filter(|o| o.searchable())
            .collect::<Vec<_>>();
        let find = |name: &str| {
            let matches = objects
                .iter()
                .filter(|o| o.symbol.as_deref() == Some(name))
                .collect::<Vec<_>>();
            assert_eq!(matches.len(), 1, "{name}");
            *matches[0]
        };
        let fetch = find("fetch");
        let slot = find("SLOT");
        let mask = find("SLOT_MASK");
        let caller = find("read_one");
        for (from, to) in [(caller, fetch), (fetch, slot), (slot, mask)] {
            assert!(
                edges
                    .iter()
                    .any(|e| e.from == from.id && e.to == to.id && e.relation == "MENTIONS")
            );
        }
        assert_eq!(slot.source.start_line, 4);
        assert_eq!(slot.source.end_line, 5);
        assert_eq!(
            &header[slot.source.start_offset..slot.source.end_offset],
            slot.text
        );
        assert!(
            objects
                .iter()
                .any(|o| o.text.starts_with("extern ") && o.symbol.is_none())
        );
        for file in &mut files {
            file.parser_profile = Some("code-ast-v1".into());
            for o in &mut file.objects {
                o.symbol = None;
            }
        }
        let (new, report) = scan(&root, "lib", &files, &opts)?;
        assert_eq!(report.metadata_updated, 3);
        assert_eq!(report.updated, 3);
        assert!(
            new.iter()
                .flat_map(|f| &f.objects)
                .any(|o| o.symbol.as_deref() == Some("fetch"))
        );
        let (_, report) = scan(&root, "lib", &new, &opts)?;
        assert_eq!(report.unchanged, 3);
        Ok(())
    }

    #[test]
    fn native_dense_headers_keep_tail_and_object_budget() {
        let text = "#define A 1\n".repeat(80_001) + "#define TAIL 2\n";
        let mut offsets = vec![0];
        offsets.extend(text.match_indices('\n').map(|(offset, _)| offset + 1));
        let spans = crate::chunking::split(&text, "h", &offsets, &[]);
        assert!(spans.len() <= 1800);
        assert!(text[spans.last().unwrap().bytes.clone()].contains("TAIL"));
    }

    #[test]
    fn native_ambiguity_and_source_isolation() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let root = canonical(tmp.path())?;
        let opts = ScanOptions::default();
        fs::write(root.join("a.c"), "int choose(int i) { return i; }")?;
        fs::write(root.join("b.c"), "int choose(int i) { return 2*i; }")?;
        fs::write(
            root.join("caller.c"),
            "int read(int i) { return choose(i); }",
        )?;
        let (mut files, _) = scan(&root, "lib", &[], &opts)?;
        assert!(!relations(&files).iter().any(|e| e.relation == "MENTIONS"));
        for object in &mut files
            .iter_mut()
            .find(|f| f.relative_path == "b.c")
            .unwrap()
            .objects
        {
            object.source.source_id = "fork".into();
        }
        let edges = relations(&files);
        let local = files.iter().find(|f| f.relative_path == "a.c").unwrap();
        assert!(
            edges
                .iter()
                .any(|e| e.relation == "MENTIONS" && local.objects.iter().any(|o| o.id == e.to))
        );
        files.retain(|f| f.relative_path != "b.c");
        assert!(relations(&files).iter().any(|e| e.relation == "MENTIONS"));
        for o in &mut files
            .iter_mut()
            .find(|f| f.relative_path == "caller.c")
            .unwrap()
            .objects
        {
            o.source.source_id = "other".into();
        }
        assert!(!relations(&files).iter().any(|e| e.relation == "MENTIONS"));
        Ok(())
    }
}

#[cfg(test)]
#[test]
#[ignore = "set KB_NATIVE_FIXTURES to the pinned openGauss src directory"]
fn native_large_translation_units() {
    use std::path::PathBuf;
    let root = PathBuf::from(std::env::var_os("KB_NATIVE_FIXTURES").unwrap());
    for path in [
        "gausskernel/storage/access/heap/heapam.cpp",
        "gausskernel/storage/access/heap/heapam_visibility.cpp",
        "gausskernel/storage/access/heap/visibilitymap.cpp",
        "gausskernel/storage/access/nbtree/nbtinsert.cpp",
        "gausskernel/storage/access/nbtree/nbtxlog.cpp",
        "gausskernel/storage/access/transam/xact.cpp",
        "gausskernel/storage/access/transam/xlog.cpp",
        "gausskernel/storage/buffer/bufmgr.cpp",
        "gausskernel/storage/replication/syncrep.cpp",
        "gausskernel/storage/replication/walreceiver.cpp",
        "gausskernel/storage/replication/walsender.cpp",
        "include/access/visibilitymap.h",
        "include/access/xlog.h",
        "include/replication/syncrep.h",
        "include/storage/buf/bufmgr.h",
    ] {
        let text = std::fs::read_to_string(root.join(path)).unwrap();
        let mut offsets = vec![0];
        offsets.extend(text.match_indices('\n').map(|(offset, _)| offset + 1));
        let ext = path.rsplit_once('.').unwrap().1;
        let spans = crate::chunking::split(&text, ext, &offsets, &[]);
        assert!(spans.len() <= 1800, "{path}");
        let mut end = 0;
        for span in &spans {
            assert!(
                text[end..span.bytes.start].trim().is_empty(),
                "{path}: gap at {end}"
            );
            assert!(span.bytes.len() <= LIMIT);
            end = span.bytes.end;
        }
        assert!(text[end..].trim().is_empty(), "{path}: missing tail");
        let (line, owner) = match path.rsplit('/').next().unwrap() {
            "bufmgr.cpp" => (3928, "BufferAlloc"),
            "walsender.cpp" => (3101, "ProcessStandbyReplyMessage"),
            "xlog.cpp" => (15001, "xlog_redo"),
            _ => continue,
        };
        let target = spans
            .iter()
            .find(|span| span.bytes.end > offsets[line - 1] && span.bytes.start < offsets[line])
            .unwrap();
        println!(
            "{path}: {} chunks, line {line} -> {}",
            spans.len(),
            target.trail
        );
        assert_eq!(target.trail, owner);
        if owner == "BufferAlloc" {
            assert_eq!(target.symbol.as_deref(), Some(owner));
            assert!(text[target.bytes.clone()].starts_with("BufferDesc *BufferAlloc("));
        }
    }
}

#[cfg(test)]
#[test]
#[ignore = "set KB_BUFFER_FIXTURES to the five verified buffer-manager inputs"]
fn native_definition_recall() -> anyhow::Result<()> {
    use crate::{ingestion, lexical, model::Snapshot};
    let input = std::path::PathBuf::from(std::env::var_os("KB_BUFFER_FIXTURES").unwrap());
    let root = ingestion::canonical(&input)?;
    let (files, report) = ingestion::scan(&root, "source", &[], &Default::default())?;
    assert_eq!(report.indexed, 5);
    let mut snapshot = Snapshot::empty();
    snapshot.edges = ingestion::relations(&files);
    snapshot.files = files;
    let index = tempfile::tempdir()?;
    lexical::build(index.path(), &snapshot)?;
    let target = snapshot
        .objects()
        .find(|o| o.symbol.as_deref() == Some("BufferAlloc"))
        .unwrap();
    let hits = lexical::search(index.path(), "BufferAlloc", 10, None)?;
    let rank = hits
        .iter()
        .position(|hit| hit.id == target.id)
        .map(|n| n + 1);
    println!("BufferAlloc direct FTS rank: {rank:?}");
    assert!(rank.is_some_and(|n| n <= 5));
    Ok(())
}
