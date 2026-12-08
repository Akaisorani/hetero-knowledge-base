//! Role-specific evidence for questions that request several software artifacts.
use std::{collections::BTreeSet, path::Path, sync::LazyLock};

use anyhow::Result;
use regex::Regex;
use rusqlite::{Connection, Transaction, params};

use crate::{
    Object, SearchView, lexical,
    model::Snapshot,
    preparation::{Quote, quote},
    related::Verified,
};

const ROLES: [(&str, &[&str]); 4] = [
    (
        "code",
        &[
            "实现",
            "源码",
            "函数",
            "源代码",
            "implementation",
            "implements",
            "entry point",
            "initialization function",
            "header declaration",
            "source code",
            "source call",
            "source file",
            "executor call",
            "c++",
            "update call",
        ],
    ),
    (
        "test",
        &[
            "测试",
            "用例",
            "回归",
            "regression",
            "sql test",
            "test file",
            "tests",
        ],
    ),
    (
        "design",
        &[
            "设计文档",
            "设计约束",
            "规范",
            "documentation",
            "design doc",
            "design constraint",
        ],
    ),
    (
        "room",
        &["群", "chat decision", "discussion", "review thread"],
    ),
];

fn role(object: &Object) -> Option<&'static str> {
    if object.message.is_some() {
        return Some("room");
    }
    let path = Path::new(&object.source.path);
    let name = path.file_name()?.to_str()?.to_ascii_lowercase();
    let extension = path.extension()?.to_str()?.to_ascii_lowercase();
    if matches!(
        extension.as_str(),
        "md" | "markdown" | "txt" | "docx" | "pdf"
    ) {
        return Some("design");
    }
    if !matches!(
        extension.as_str(),
        "rs" | "py" | "sql" | "c" | "cpp" | "cc" | "h" | "hpp" | "java" | "js" | "ts"
    ) {
        return None;
    }
    let test = name.starts_with("test_")
        || name.ends_with("_test.rs")
        || name.contains(".test.")
        || name.contains(".spec.")
        || path.parent().is_some_and(|parent| {
            parent.components().any(|part| {
                matches!(
                    part.as_os_str().to_str(),
                    Some("test" | "tests" | "regress")
                )
            })
        });
    Some(if test { "test" } else { "code" })
}

fn tokens(text: &str) -> BTreeSet<String> {
    static BOUNDARY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"([a-z0-9])([A-Z])").unwrap());
    let split = BOUNDARY.replace_all(text, "${1} ${2}").replace('_', " ");
    let mut result = BTreeSet::new();
    for input in [text, split.as_str()] {
        lexical::tokenize(input, |word| {
            if lexical::significant(word) {
                let term = match word {
                    "vec" => "vector",
                    "init" | "initialize" | "initialization" => "initialize",
                    "inserted" | "insertion" | "inserts" => "insert",
                    "updates" | "updating" => "update",
                    "matched" | "matches" | "matching" => "match",
                    "scripts" => "script",
                    _ => word,
                };
                result.insert(term.to_owned());
            }
        });
    }
    result
}

fn indexed(text: &str) -> String {
    tokens(text).into_iter().collect::<Vec<_>>().join(" ")
}

fn label(object: &Object) -> String {
    if let Some(msg) = &object.message {
        return msg.conversation_title.clone();
    }
    Path::new(&object.source.path)
        .file_name()
        .and_then(|part| part.to_str())
        .unwrap_or_default()
        .into()
}

pub(super) fn build(tx: &Transaction<'_>, snapshot: &Snapshot) -> Result<()> {
    tx.execute_batch(
        "CREATE VIRTUAL TABLE engineering USING fts5(id UNINDEXED, source UNINDEXED,
        role UNINDEXED, title, body, tokenize=\"unicode61 tokenchars '_'\")",
    )?;
    let mut stmt = tx.prepare("INSERT INTO engineering VALUES(?,?,?,?,?)")?;
    for object in snapshot.objects().filter(|object| object.searchable()) {
        if let Some(kind) = role(object) {
            stmt.execute(params![
                object.id,
                object.source.source_id,
                kind,
                indexed(&label(object)),
                indexed(&object.text)
            ])?;
        }
    }
    Ok(())
}

fn proof<'a>(
    object: &'a Object,
    query: &BTreeSet<String>,
    kind: &str,
    question: &str,
) -> (f32, &'a str) {
    static CALL: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\b([A-Za-z_][A-Za-z_0-9]*)\s*(?:<[^<>\r\n]{1,100}>)?\s*\(").unwrap()
    });
    let wants_entry = crate::personal::mentions(
        question,
        &[
            "entry point",
            "initialization function",
            "declaration",
            "入口",
            "函数名",
            "实现函数",
        ],
    );
    let wants_call = crate::personal::mentions(question, &[" call", "invoke", "调用"]);
    let wants_branch =
        query.contains("match") || query.contains("insert") || query.contains("update");
    let unmatched = crate::personal::mentions(question, &["not matched", "unmatched", "未匹配"]);
    let declaration = |line: &str| {
        let line = line
            .trim_start()
            .strip_prefix("extern ")
            .unwrap_or(line.trim_start());
        [
            "void ",
            "static ",
            "def ",
            "pub fn ",
            "fn ",
            "export function ",
        ]
        .iter()
        .any(|prefix| line.starts_with(prefix))
    };
    let contains_branch = |terms: &BTreeSet<String>| {
        terms.contains("match") && (terms.contains("update") || terms.contains("insert"))
    };
    let mut best = (f32::NEG_INFINITY, object.text.as_str());
    let mut offset = 0;
    for line in object.text.split_inclusive('\n') {
        let span = object.text[offset..].trim_start();
        offset += line.len();
        let width = if object.message.is_some() { 300 } else { 460 };
        let end = span
            .char_indices()
            .nth(width)
            .map_or(span.len(), |(index, _)| index);
        let span = span[..end].trim_end();
        if span.is_empty() {
            continue;
        }
        let words = tokens(span);
        let hits = query.intersection(&words).count() as f32;
        let mut score = hits;
        if kind == "code" && (wants_call || wants_entry) {
            let mut symbol_score = 0.0f32;
            for (position, line) in span.lines().enumerate() {
                let early = if position == 0 { 5.0 } else { 0.0 };
                for capture in CALL.captures_iter(line) {
                    let name = tokens(&capture[1]);
                    let overlap = query.intersection(&name).count() as f32;
                    if wants_entry && declaration(line) && overlap > 0.0 {
                        symbol_score = symbol_score.max(3.0 + early + 6.0 * overlap);
                    }
                    if wants_call
                        && ["insert", "update", "delete"]
                            .iter()
                            .any(|action| query.contains(*action) && name.contains(*action))
                    {
                        let component = if query.contains("vector") && name.contains("vector") {
                            7.0
                        } else {
                            0.0
                        };
                        symbol_score = symbol_score.max(8.0 + early + overlap + component);
                    }
                }
            }
            score += symbol_score;
        }
        if wants_branch && matches!(kind, "test" | "code") && contains_branch(&words) {
            score += 2.0;
        }
        let normalized = span.to_ascii_lowercase();
        if kind == "test" && wants_branch {
            if unmatched && normalized.contains("when not matched") {
                score += 8.0;
            } else if !unmatched && normalized.contains("when matched") {
                score += 3.0;
            }
        }
        if kind == "test"
            && query.contains("update")
            && normalized
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .contains("when matched then update")
        {
            score += 5.0;
        }
        if kind == "design"
            && question.to_ascii_lowercase().contains("join condition")
            && normalized.contains("join condition")
        {
            score += 4.0;
        }
        if score > best.0 {
            best = (score, span);
        }
    }
    best
}

pub(super) fn explore(
    view: &SearchView,
    verified: &mut Verified<'_>,
    question: &str,
    source: Option<&str>,
) -> Result<Vec<Quote>> {
    let query_folded = question.to_ascii_lowercase();
    let extensions: BTreeSet<_> = query_folded
        .split(|ch: char| !ch.is_ascii_alphanumeric() && !matches!(ch, '.' | '_' | '-'))
        .filter_map(|word| {
            word.trim_end_matches('.')
                .rsplit_once('.')
                .map(|(_, ext)| ext)
        })
        .collect();
    let code_name = extensions.iter().any(|&extension| {
        matches!(
            extension,
            "rs" | "py" | "sql" | "c" | "cpp" | "cc" | "h" | "hpp" | "java" | "js" | "ts"
        )
    });
    let doc_name = extensions
        .iter()
        .any(|&extension| matches!(extension, "md" | "markdown" | "txt" | "docx" | "pdf"));
    let qualifiers: Vec<_> = query_folded
        .split_whitespace()
        .map(|word| word.trim_matches(|ch: char| !ch.is_ascii_alphanumeric()))
        .filter(|word| word.contains('-') && word.len() >= 7)
        .map(|word| word.replace('-', " "))
        .collect();
    let implementation =
        crate::personal::mentions(question, &["implements", "implementation", "实现"])
            && !crate::personal::mentions(question, &["header", "头文件"]);
    let requested: Vec<_> = ROLES
        .iter()
        .filter(|(kind, cues)| {
            crate::personal::mentions(question, cues)
                || code_name && matches!(*kind, "code" | "test")
                || doc_name && *kind == "design"
        })
        .collect();
    if requested.is_empty() || requested.len() == 1 && !code_name && !doc_name {
        return Ok(Vec::new());
    }
    let query = tokens(question);
    if query.len() < 2 {
        return Ok(Vec::new());
    }
    let fts = query
        .iter()
        .take(64)
        .map(|term| format!("\"{term}\""))
        .collect::<Vec<_>>()
        .join(" OR ");
    let db = Connection::open_with_flags(
        view.workspace
            .generation_dir(view.generation)
            .join(lexical::INDEX),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?;
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='engineering')",
        [],
        |row| row.get::<_, bool>(0),
    )? {
        return Ok(Vec::new());
    }
    let mut stmt = db.prepare(
        "SELECT id FROM engineering WHERE engineering MATCH ?1 AND role=?2
      AND (?3 IS NULL OR source=?3) ORDER BY bm25(engineering,0,0,0,1.65,1),id LIMIT 36",
    )?;
    let mut result = Vec::new();
    for (kind, cues) in requested {
        let explicit_role = crate::personal::mentions(question, cues);
        let ids = stmt
            .query_map(params![fts, kind, source], |row| row.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        verified.load(ids.iter().cloned().collect())?;
        let selected = ids
            .iter()
            .enumerate()
            .filter_map(|(rank, id)| {
                let object = verified.get(id)?;
                let (body, text) = proof(object, &query, kind, question);
                if !body.is_finite() || body < 1.0 {
                    return None;
                }
                let label = label(object);
                let exact_title =
                    !label.is_empty() && query_folded.contains(&label.to_ascii_lowercase());
                if !explicit_role && !exact_title {
                    return None;
                }
                let title = tokens(&label);
                let heading = query.intersection(&title).count() as f32;
                let qualified_title = label.to_ascii_lowercase().replace(['_', '-'], " ");
                let qualifier_bonus =
                    if qualifiers.iter().any(|term| qualified_title.contains(term)) {
                        9.0
                    } else {
                        0.0
                    };
                let compiled_source = label.rsplit_once('.').is_some_and(|(_, extension)| {
                    matches!(extension, "c" | "cpp" | "cc" | "h" | "hpp")
                });
                let body_choice = if *kind == "code" && implementation && compiled_source {
                    let has_header = label.ends_with(".h") || label.ends_with(".hpp");
                    let trail = object
                        .title
                        .rsplit_once(" › ")
                        .map(|(_, trail)| tokens(trail));
                    let symbol_match = trail
                        .as_ref()
                        .map_or(0, |words| query.intersection(words).count());
                    if has_header {
                        0.0
                    } else {
                        3.0 + 2.5 * symbol_match as f32
                    }
                } else {
                    0.0
                };
                let score = body
                    + (if exact_title { 18.0 } else { 0.0 })
                    + (if *kind == "test" { 2.5 } else { 1.0 }) * heading
                    + qualifier_bonus
                    + body_choice
                    + 1.8 / (1.0 + rank as f32 / 4.0);
                Some((score, object, text))
            })
            .max_by(|a, b| a.0.total_cmp(&b.0));
        if let Some((_, object, text)) = selected {
            result.push(quote(object, text));
        }
    }
    Ok(result)
}
