//! Generation-local SQLite FTS5 index. The same tokenizer is used at both ends.
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags, params};

use crate::{
    engines::Hit,
    ingestion::{canonical, is_link},
    model::Snapshot,
};

pub(crate) const INDEX: &str = "lexical.sqlite";
const QUERY_TERMS: usize = 64;
const RRF_K: f32 = 60.0;

pub(crate) fn han(c: char) -> bool {
    matches!(c as u32, 0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xf900..=0xfaff | 0x20000..=0x323af)
}

pub(crate) fn tokenize(text: &str, mut emit: impl FnMut(&str)) {
    let mut word = String::new();
    let mut previous = None;
    for c in text.chars().chain(std::iter::once(' ')) {
        if !han(c) && (c.is_alphanumeric() || c == '_') {
            word.extend(c.to_lowercase());
            previous = None;
            continue;
        }
        if !word.is_empty() {
            emit(&word);
            word.clear();
        }
        if han(c) {
            let mut buf = [0; 8];
            if let Some(p) = previous {
                let len = char::encode_utf8(p, &mut buf).len();
                let end = len + c.encode_utf8(&mut buf[len..]).len();
                emit(std::str::from_utf8(&buf[..end]).unwrap());
            }
            emit(c.encode_utf8(&mut buf));
            previous = Some(c);
        } else {
            previous = None;
        }
    }
}

pub(crate) fn build(directory: &Path, snapshot: &Snapshot) -> Result<()> {
    let mut db = Connection::open(directory.join(INDEX))?;
    let tx = db.transaction()?;
    tx.execute_batch("CREATE VIRTUAL TABLE chunks USING fts5(id UNINDEXED, source UNINDEXED, terms, tokenize = \"unicode61 tokenchars '_'\" );")?;
    tx.execute_batch("CREATE VIRTUAL TABLE contextual_terms USING fts5(id UNINDEXED, source UNINDEXED, body, metadata, neighbors, tokenize = \"unicode61 tokenchars '_'\" );")?;
    {
        let mut insert = tx.prepare("INSERT INTO chunks(id,source,terms) VALUES(?,?,?)")?;
        let mut contextual = tx.prepare(
            "INSERT INTO contextual_terms(id,source,body,metadata,neighbors) VALUES(?,?,?,?,?)",
        )?;
        let texts = snapshot
            .objects()
            .filter(|o| o.searchable())
            .map(|object| (object.id.as_str(), object.text.as_str()))
            .collect::<BTreeMap<_, _>>();
        let mut neighbors = BTreeMap::<&str, Vec<&str>>::new();
        for edge in &snapshot.edges {
            if matches!(
                edge.relation.as_str(),
                "NEXT_MESSAGE" | "PREVIOUS_MESSAGE" | "REPLIES_TO"
            ) && let Some(text) = texts.get(edge.to.as_str())
            {
                neighbors.entry(&edge.from).or_default().push(text);
            }
        }
        for obj in snapshot.objects().filter(|o| o.searchable()) {
            let terms = index_terms(&obj.text);
            insert.execute(params![obj.id, obj.source.source_id, terms])?;
            let mut metadata = format!("{} {}", obj.title, obj.symbol.as_deref().unwrap_or(""));
            if let Some(message) = &obj.message {
                let author = message
                    .details
                    .display_name
                    .as_deref()
                    .or(message.details.author_id.as_deref());
                metadata = format!(
                    "{} {} {}",
                    message.conversation_title,
                    author.unwrap_or(""),
                    message
                        .details
                        .created_at_utc
                        .as_deref()
                        .and_then(|date| date.get(..10))
                        .unwrap_or("")
                );
            }
            let neighbor_text = neighbors
                .get(obj.id.as_str())
                .into_iter()
                .flatten()
                .take(3)
                .map(|text| text.chars().take(360).collect::<String>())
                .collect::<Vec<_>>()
                .join(" ");
            contextual.execute(params![
                obj.id,
                obj.source.source_id,
                terms,
                index_terms(&metadata),
                index_terms(&neighbor_text)
            ])?;
        }
    }
    crate::preparation::build(&tx, snapshot)?;
    crate::decisions::build(&tx, snapshot)?;
    crate::engineering::build(&tx, snapshot)?;
    tx.commit()?;
    Ok(())
}

pub(crate) fn index_terms(text: &str) -> String {
    let mut terms = String::new();
    tokenize(text, |term| {
        terms.push_str(term);
        terms.push(' ');
    });
    terms
}

pub(crate) fn search(
    directory: &Path,
    question: &str,
    limit: usize,
    source: Option<&str>,
) -> Result<Vec<Hit>> {
    search_terms(directory, question, limit, source, false)
}

pub(crate) fn search_context(
    directory: &Path,
    question: &str,
    limit: usize,
    source: Option<&str>,
) -> Result<Vec<Hit>> {
    search_terms(directory, question, limit, source, true)
}

pub(crate) fn significant(term: &str) -> bool {
    !matches!(
        term,
        "a" | "an"
            | "and"
            | "are"
            | "as"
            | "at"
            | "be"
            | "by"
            | "did"
            | "do"
            | "does"
            | "for"
            | "from"
            | "had"
            | "has"
            | "have"
            | "he"
            | "her"
            | "his"
            | "how"
            | "in"
            | "is"
            | "it"
            | "of"
            | "on"
            | "or"
            | "she"
            | "the"
            | "their"
            | "they"
            | "to"
            | "was"
            | "were"
            | "what"
            | "when"
            | "where"
            | "which"
            | "who"
            | "why"
            | "with"
            | "would"
    )
}

pub(crate) fn reader(directory: &Path) -> Result<Connection> {
    let path = directory.join(INDEX);
    let meta = std::fs::symlink_metadata(&path).context(
        "lexical index unavailable; run kb repair to build this generation's FTS5 index",
    )?;
    ensure!(
        meta.is_file() && !is_link(&meta) && canonical(&path)?.parent() == Some(directory),
        "invalid lexical index path"
    );
    Ok(Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?)
}

// Log lines often contain instance-specific names or numbers in place of
// printf arguments. Boost intact runs on either side without requiring them.
fn log_phrases(line: &str) -> Vec<String> {
    let mut words = Vec::new();
    tokenize(line, |term| {
        if words.len() < QUERY_TERMS {
            words.push(term.to_owned());
        }
    });
    [2, 4]
        .into_iter()
        .flat_map(|n| words.windows(n))
        .map(|run| format!("\"{}\"", run.join(" ")))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

fn search_terms(
    directory: &Path,
    question: &str,
    limit: usize,
    source: Option<&str>,
    contextual: bool,
) -> Result<Vec<Hit>> {
    let db = reader(directory)?;
    let mut seen = BTreeSet::new();
    let mut query = vec![];
    let log = question.strip_prefix("log: ");
    let question = log.unwrap_or(question);
    tokenize(question, |term| {
        if query.len() < QUERY_TERMS
            && (!contextual || significant(term))
            && seen.insert(term.to_owned())
        {
            // Tokens comprise only letters, digits or underscores. Quoting also
            // makes operator words such as NEAR and OR ordinary search terms.
            query.push(format!("\"{term}\""));
        }
    });
    if query.is_empty() {
        return Ok(vec![]);
    }
    if let Some(line) = log {
        query.extend(log_phrases(line));
    }
    let sql = if contextual {
        // Earlier published generations do not have the additional index.
        if !db.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='contextual_terms')",
            [],
            |row| row.get::<_, bool>(0),
        )? {
            return Ok(Vec::new());
        }
        "SELECT id FROM contextual_terms WHERE contextual_terms MATCH ?1 AND (?2 IS NULL OR source=?2) ORDER BY bm25(contextual_terms,0,0,1.0,0.55,0.32),id LIMIT ?3"
    } else {
        "SELECT id FROM chunks WHERE chunks MATCH ?1 AND (?2 IS NULL OR source=?2) ORDER BY rank,id LIMIT ?3"
    };
    let mut stmt = db.prepare(sql)?;
    let ids = stmt.query_map(
        params![query.join(" OR "), source, i64::try_from(limit)?],
        |r| r.get::<_, String>(0),
    )?;
    Ok(ids
        .collect::<rusqlite::Result<Vec<_>>>()?
        .into_iter()
        .enumerate()
        .map(|(i, id)| Hit {
            id,
            score: 1.0 / (1 + i) as f32,
        })
        .collect())
}

/// Fuse independent rank lists by evidence object ID; no score calibration.
pub(crate) fn fuse(vector: &[Hit], lexical: &[Hit], limit: usize) -> Vec<Hit> {
    fuse_rankings(&[(vector, 1.0), (lexical, 1.0)], limit)
}

pub(crate) fn fuse_context(vector: &[Hit], lexical: &[Hit], limit: usize) -> Vec<Hit> {
    fuse_rankings(&[(vector, 0.65), (lexical, 1.0)], limit)
}

pub(crate) fn fuse_rankings(branches: &[(&[Hit], f32)], limit: usize) -> Vec<Hit> {
    let mut scores = BTreeMap::<&str, f32>::new();
    for (branch, weight) in branches {
        for (i, hit) in branch.iter().enumerate() {
            *scores.entry(&hit.id).or_default() += weight / (RRF_K + (i + 1) as f32);
        }
    }
    let mut hits: Vec<_> = scores
        .into_iter()
        .map(|(id, score)| Hit {
            id: id.to_owned(),
            score,
        })
        .collect();
    hits.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| a.id.cmp(&b.id)));
    hits.truncate(limit);
    hits
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn log_terms_are_bounded_quoted_and_ordered() {
        let phrases = log_phrases("A \" OR * b c");
        assert!(phrases.contains(&"\"a or b c\"".to_owned()));
        assert!(!phrases.contains(&"\"b or\"".to_owned()));
        assert_eq!(log_phrases(&"word ".repeat(10000)).len(), 2);
    }
    #[test]
    fn tokens_preserve_identifiers_and_short_terms() {
        let mut tokens = vec![];
        tokenize("索引，连接 _Some_ID", |t| tokens.push(t.to_owned()));
        assert_eq!(tokens, ["索", "索引", "引", "连", "连接", "接", "_some_id"]);
    }
}
