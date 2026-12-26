//! Hybrid technical lookup. Match complete identifiers, prefer callers inside
//! named functions and follow a bounded set of revision references. These are
//! discovery hints, not proof of a call edge, a causal link or a released fix.
use crate::{Object, RetrievalMode, Workspace, engines::Hit, lexical, model::hash};
use anyhow::{Result, ensure};
use regex::Regex;
use rusqlite::params;
use std::{
    collections::{BTreeMap, BTreeSet},
    ops::Range,
    path::{Path, PathBuf},
    sync::LazyLock,
};

type Candidate = (PathBuf, i64, Hit);
type Key = (PathBuf, String);
type Terms = BTreeSet<String>;
type Pool = BTreeMap<Key, (i64, Object)>;
static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[A-Za-z0-9_]+").unwrap());
static UNIT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)[0-9]+(?:\.[0-9]+)?\s*(?P<unit>[kmgtp]i?b|vcpu|iops)(?-u:\b)").unwrap()
});
static VERSION: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?i)(?-u:\b)v?\d+(?:[.-]\d+){2,6}(?-u:\b)").unwrap());
static REFERENCE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
    r"(?i)(?-u:\b)[0-9a-f]{7,40}(?-u:\b)|[!#][0-9]{3,10}(?-u:\b)|(?-u:\b)[a-z_][a-z0-9_]{1,79}\.(?:cpp|cc|c|h|hpp|rs|sql|py|java|go|spec|sh)(?-u:\b)"
).unwrap()
});

fn reference_keys(text: &str) -> Terms {
    REFERENCE
        .find_iter(text)
        .map(|s| s.as_str())
        .filter(|s| {
            s.contains('.')
                || s.starts_with(['!', '#'])
                || (s.bytes().any(|b| b.is_ascii_alphabetic())
                    && s.bytes().any(|b| b.is_ascii_digit()))
        })
        .take(16)
        .map(str::to_ascii_lowercase)
        .collect()
}

fn symbols(text: &str) -> Terms {
    WORD.find_iter(text)
        .map(|m| m.as_str())
        .filter(|s| {
            (5..=96).contains(&s.len())
                && (s.contains('_')
                    || s.as_bytes()
                        .windows(2)
                        .any(|b| b[0].is_ascii_lowercase() && b[1].is_ascii_uppercase()))
        })
        .filter(|s| {
            !matches!(
                s.to_ascii_lowercase().as_str(),
                "opengauss" | "gaussdb" | "github" | "gitlab" | "postgresql" | "mysql"
            )
        })
        .take(6)
        .map(str::to_ascii_lowercase)
        .collect()
}

/// For a bare identifier, keep definitions ahead of shorter comments and
/// declarations. Only promote hits already authorized by scoped body search.
pub(super) fn bare_identifier(q: &str) -> bool {
    let q = q.trim();
    (5..=96).contains(&q.len())
        && q.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        && !symbols(q).is_empty()
}

pub(super) fn definitions_first(
    view: &crate::SearchView,
    question: &str,
    hits: &mut [Hit],
) -> Result<()> {
    let ids = hits.iter().map(|h| h.id.clone()).collect();
    let definitions = view
        .workspace
        .lookup(view.generation, &ids)?
        .into_iter()
        .filter(|o| {
            o.symbol
                .as_ref()
                .is_some_and(|name| name.eq_ignore_ascii_case(question.trim()))
        })
        .map(|o| o.id)
        .collect::<Terms>();
    hits.sort_by_key(|h| !definitions.contains(&h.id));
    for (i, h) in hits.iter_mut().enumerate() {
        h.score = 1. / (i + 1) as f32;
    }
    Ok(())
}

fn words(text: &str) -> Terms {
    let mut out = Terms::new();
    lexical::tokenize(text, |t| {
        if out.len() < 256 && t.chars().count() > 1 && lexical::significant(t) {
            out.insert(t.to_owned());
        }
    });
    out
}

fn code(o: &Object) -> bool {
    matches!(
        Path::new(&o.source.path)
            .extension()
            .and_then(|s| s.to_str()),
        Some("cpp" | "cc" | "c" | "h" | "hpp" | "rs" | "py" | "java" | "go" | "js" | "ts" | "sql")
    )
}

fn log_span(text: &str, terms: &Terms) -> Option<Range<usize>> {
    let mut best = (0, false, 0);
    let mut offset = 0;
    for line in text.split_inclusive('\n') {
        let hits = words(line).intersection(terms).count();
        let literal = line.contains('"');
        if (hits, literal) > (best.0, best.1) {
            best = (hits, literal, offset);
        }
        offset += line.len();
    }
    if best.0 == 0 {
        return None;
    }
    let start = text.floor_char_boundary(
        best.2
            .saturating_sub(400)
            .min(text.len().saturating_sub(1200)),
    );
    Some(start..text.floor_char_boundary((start + 1200).min(text.len())))
}

#[test]
fn late_diagnostic_preserves_byte_offsets() {
    let text = format!(
        "// unexpected block\n{}\nreport(\"unexpected block %d\")\n{}",
        "前".repeat(600),
        "后".repeat(600)
    );
    let range = log_span(&text, &words("unexpected block 42")).unwrap();
    assert!(range.len() <= 1200 && text[range].contains("unexpected block %d"));
    assert!(log_span(&text, &words("unrelated")).is_none());
}

pub(super) struct Query {
    log_terms: Option<Terms>,
    ids: Terms,
    refs: Terms,
    terms: Terms,
    history: bool,
    config: bool,
    units: Terms,
    keywords: Terms,
}

impl Query {
    pub fn new(q: &str, mode: RetrievalMode, skip: bool) -> Option<Self> {
        let log_terms = q.strip_prefix("log: ").map(words);
        if skip
            || !(mode == RetrievalMode::Hybrid
                || (mode == RetrievalMode::Lexical && log_terms.is_some()))
        {
            return None;
        }
        let lower = q.to_ascii_lowercase();
        let has = |terms: &[&str]| terms.iter().any(|s| lower.contains(s));
        let mut ids = symbols(q);
        let refs = reference_keys(q);
        // A versioned compatibility question without a named technical anchor
        // should keep its product manual ahead of merely related patch history.
        let history = (!ids.is_empty() || !refs.is_empty() || !VERSION.is_match(q))
            && (has(&[
                "回归",
                "修复",
                "复测",
                "补丁",
                "变更",
                "追查",
                "排查",
                "根因",
                "故障",
                "定位",
                "审查",
                "回退",
                "代码",
                "用例",
                "regression",
                "bug",
                "patch",
                "commit",
                "fix ",
            ]) || refs.iter().any(|k| !k.contains('.')));
        let units = UNIT
            .captures_iter(q)
            .take(4)
            .map(|c| c["unit"].to_ascii_lowercase())
            .collect::<Terms>();
        if log_terms.is_none() && ids.is_empty() && refs.is_empty() && !history && units.is_empty()
        {
            return None;
        }
        // A paired reader/writer protocol often names only one side in the question.
        for (requested, from, to) in [("读屏障", "write", "read"), ("写屏障", "read", "write")]
        {
            if lower.contains(requested) {
                ids.extend(
                    ids.iter()
                        .filter(|s| s.contains(from) && s.contains("barrier"))
                        .map(|s| s.replace(from, to))
                        .collect::<Vec<_>>(),
                );
            }
        }
        let keywords = WORD
            .find_iter(q)
            .map(|m| m.as_str())
            .filter(|s| s.len() >= 3 && s.bytes().all(|b| b.is_ascii_uppercase()))
            .take(6)
            .map(str::to_ascii_lowercase)
            .collect();
        Some(Self {
            log_terms,
            ids,
            keywords,
            refs,
            terms: words(q),
            history,
            config: has(&["配置", "参数", "设置", "configuration", "setting"]),
            units,
        })
    }

    /// Retain the literal span including nearby conditions. Offsets are UTF-8
    /// bytes relative to the original object, never to a normalized string.
    pub fn excerpt(&self, o: &Object) -> Option<Range<usize>> {
        if let Some(terms) = &self.log_terms
            && code(o)
        {
            return log_span(&o.text, terms);
        }
        if !code(o) || self.ids.is_empty() {
            return None;
        }
        let matches = || {
            WORD.find_iter(&o.text)
                .filter(|m| self.ids.contains(&m.as_str().to_ascii_lowercase()))
        };
        let mut first = matches().next()?;
        // On a short function contained in one long chunk, the signature can
        // be far from the actual guard. Prefer a distinct queried callee when
        // the function name is already available from the chunk's owner.
        if o.symbol
            .as_ref()
            .is_some_and(|s| s.eq_ignore_ascii_case(first.as_str()))
            && let Some(callee) =
                matches().find(|m| !m.as_str().eq_ignore_ascii_case(first.as_str()))
            && callee.end() - first.start() > 1050
        {
            first = callee;
        }
        let last = matches()
            .filter(|m| m.start() >= first.start())
            .take_while(|m| m.end() - first.start() <= 1050)
            .last()
            .unwrap_or(first);
        let width = 1200;
        let start = ((first.start() + last.end()).saturating_sub(width) / 2)
            .min(o.text.len().saturating_sub(width));
        let start = o.text.floor_char_boundary(start);
        let end = o
            .text
            .floor_char_boundary((start + width).min(o.text.len()));
        Some(start..end)
    }

    pub fn rank(
        &self,
        mut rows: Vec<Candidate>,
        targets: Vec<(PathBuf, i64)>,
        source: Option<String>,
    ) -> Result<Vec<Candidate>> {
        if targets.len() > 32 {
            return Ok(rows);
        }
        let mut pool = Pool::new();
        let mut terms = self.ids.union(&self.refs).cloned().collect::<Terms>();
        terms.extend(self.units.iter().cloned());
        if self.history && self.keywords.len() >= 2 {
            terms.extend(self.keywords.iter().cloned());
        }
        let mut checks = 0;
        for round in 0..=2 {
            if round > 0 && (terms.is_empty() || pool.len() >= 192) {
                break;
            }
            let query = terms
                .iter()
                .take(20)
                .map(|s| format!("\"{}\"", s.trim_start_matches(['#', '!']).replace('.', " ")))
                .collect::<Vec<_>>()
                .join(" OR ");
            for (path, generation) in &targets {
                if pool.len() >= 192 {
                    break;
                }
                let ws = Workspace::open(path, None, false)?;
                let _lease = ws.reader()?;
                ensure!(
                    ws.active()? == Some(*generation),
                    "generation changed during technical lookup"
                );
                let mut ids = Terms::new();
                if round == 0 {
                    ids.extend(
                        rows.iter()
                            .take(10)
                            .filter(|r| &r.0 == path)
                            .map(|r| r.2.id.clone()),
                    );
                }
                if !query.is_empty() {
                    let db = lexical::reader(&ws.generation_dir(*generation))?;
                    let mut stmt=db.prepare("SELECT id FROM chunks WHERE chunks MATCH ?1 AND (?2 IS NULL OR source=?2) ORDER BY rank,id LIMIT ?3")?;
                    ids.extend(
                        stmt.query_map(
                            params![query, source, if round == 0 { 64 } else { 32 }],
                            |r| r.get::<_, String>(0),
                        )?
                        .collect::<rusqlite::Result<Terms>>()?,
                    );
                }
                ids.retain(|id| !pool.contains_key(&(path.clone(), id.clone())));
                if ids.is_empty() {
                    continue;
                }
                let roots = ws.roots()?;
                let mut valid = BTreeMap::new();
                for o in ws.lookup(*generation, &ids)? {
                    if pool.len() >= 192 {
                        break;
                    }
                    if source.as_ref().is_some_and(|s| s != &o.source.source_id) {
                        continue;
                    }
                    // Intermediates must be current before they may introduce
                    // more lookup keys. Render verifies every final item too.
                    if !code(&o)
                        && (self.history || !self.units.is_empty())
                        && !*valid.entry(o.source.file_id.clone()).or_insert_with(|| {
                            if checks >= 40 {
                                return false;
                            }
                            checks += 1;
                            roots
                                .get(&o.source.source_id)
                                .is_some_and(|r| ws.verify_source(&o.source, r).is_ok())
                        })
                    {
                        continue;
                    }
                    pool.insert((path.clone(), o.id.clone()), (*generation, o));
                }
            }
            if !self.history || round == 2 {
                break;
            }
            let mut next = Terms::new();
            for (_, o) in pool.values().filter(|(_, o)| !code(o)) {
                let keys = reference_keys(&o.text);
                if keys.iter().any(|k| !k.contains('.'))
                    && (round == 0 || !keys.is_disjoint(&terms))
                {
                    next.extend(keys);
                }
            }
            if next == terms {
                break;
            }
            terms = next;
        }
        let mut scores = BTreeMap::<Key, f32>::new();
        for (key, (_, o)) in &pool {
            if !code(o) {
                continue;
            }
            let body = words(&o.text);
            let title = words(&o.title);
            let hits = body.intersection(&self.ids).count();
            if hits == 0 {
                continue;
            }
            let scoped = title.intersection(&self.ids).count();
            let header = matches!(
                Path::new(&o.source.path)
                    .extension()
                    .and_then(|s| s.to_str()),
                Some("h" | "hpp")
            );
            let score = 2. * hits as f32
                + 2. * scoped as f32
                + if header { 1.5 } else { 0. }
                + if o
                    .symbol
                    .as_ref()
                    .is_some_and(|s| self.ids.contains(&s.to_ascii_lowercase()))
                {
                    1.5
                } else {
                    0.
                }
                + 0.14 * body.intersection(&self.terms).count() as f32;
            scores.insert(key.clone(), score);
        }
        if self.history {
            self.history_scores(&pool, &rows, &mut scores);
            if self.keywords.len() >= 2 {
                for (key, (_, o)) in &pool {
                    if !code(o) && self.keywords.is_subset(&words(&o.text)) {
                        scores.entry(key.clone()).or_insert(1.);
                    }
                }
            }
        }
        if !self.units.is_empty() {
            self.specifications(&pool, &rows, &mut scores);
        }
        if scores.is_empty() {
            return Ok(rows);
        }
        let base = rows.first().map_or(0.033, |r| r.2.score);
        let mut added = Vec::new();
        let mut seen = Terms::new();
        for (i, (path, _, h)) in rows.iter_mut().enumerate() {
            let key = (path.clone(), h.id.clone());
            if let Some(score) = scores.remove(&key) {
                h.score = base + 0.001 * (score + 1. / (i + 1) as f32);
            }
        }
        for (key, score) in scores {
            let (generation, _) = &pool[&key];
            added.push((
                key.0,
                *generation,
                Hit {
                    id: key.1,
                    score: base + 0.001 * score,
                },
            ));
        }
        rows.extend(added);
        rows.sort_by(|a, b| {
            b.2.score
                .total_cmp(&a.2.score)
                .then_with(|| a.2.id.cmp(&b.2.id))
        });
        for (path, _, h) in &mut rows {
            if let Some((_, o)) = pool.get(&(path.clone(), h.id.clone())) {
                if !seen.insert(hash(o.text.as_bytes())) {
                    h.score *= 0.5
                }
            }
        }
        rows.sort_by(|a, b| b.2.score.total_cmp(&a.2.score));
        Ok(rows)
    }

    // Look for supporting specifications using exact versions and quantities
    // seen in leading observations. A shared unit alone is not an identity.
    fn specifications(&self, pool: &Pool, rows: &[Candidate], scores: &mut BTreeMap<Key, f32>) {
        let mut versions = Terms::new();
        let mut specs = Terms::new();
        let quantities = |text: &str| {
            UNIT.find_iter(text)
                .map(|m| m.as_str().to_ascii_lowercase().replace(' ', ""))
                .collect::<Terms>()
        };
        for (path, _, hit) in rows.iter().take(3) {
            let Some((_, o)) = pool.get(&(path.clone(), hit.id.clone())) else {
                continue;
            };
            if code(o)
                || !UNIT
                    .captures_iter(&o.text)
                    .any(|c| self.units.contains(&c["unit"].to_ascii_lowercase()))
            {
                continue;
            }
            versions.extend(
                VERSION
                    .find_iter(&o.text)
                    .map(|m| m.as_str().to_ascii_lowercase()),
            );
            specs.extend(quantities(&o.text));
        }
        if versions.is_empty() && specs.is_empty() {
            return;
        }
        for (key, (_, o)) in pool {
            if code(o)
                || !UNIT
                    .captures_iter(&o.text)
                    .any(|c| self.units.contains(&c["unit"].to_ascii_lowercase()))
            {
                continue;
            }
            let overlap = words(&o.text).intersection(&self.terms).count();
            let version = VERSION
                .find_iter(&o.text)
                .any(|m| versions.contains(&m.as_str().to_ascii_lowercase()));
            let common = quantities(&o.text).intersection(&specs).count();
            if overlap >= 2 && (version || common > 0) {
                scores
                    .entry(key.clone())
                    .or_insert(1. + common.min(3) as f32 * 0.4 + if version { 0.7 } else { 0. });
            }
        }
    }

    fn history_scores(&self, pool: &Pool, rows: &[Candidate], scores: &mut BTreeMap<Key, f32>) {
        let mut notes = Vec::new();
        for (key, (_, o)) in pool {
            if code(o) {
                continue;
            }
            let keys = reference_keys(&o.text);
            if keys.is_empty() {
                continue;
            }
            let body = words(&o.text);
            let rank = rows.iter().position(|r| r.0 == key.0 && r.2.id == key.1);
            let mut affinity = rank.map_or(0., |i| 3. / (i + 1) as f32);
            affinity += body
                .intersection(&self.terms)
                .map(|t| if t.is_ascii() { 2. } else { 0.5 })
                .sum::<f32>();
            if !keys.is_disjoint(&self.refs) || !body.is_disjoint(&self.ids) {
                affinity += 20.
            }
            notes.push((key, keys, affinity));
        }
        // A revision or review number is a stronger bridge than a filename.
        // Score coherent groups. Never expand through a filename alone.
        let mut best = None;
        let requested = self
            .refs
            .iter()
            .filter(|k| !k.contains('.'))
            .cloned()
            .collect::<Terms>();
        for (_, keys, _) in &notes {
            let strong = keys
                .iter()
                .filter(|k| !k.contains('.'))
                .cloned()
                .collect::<Terms>();
            if strong.is_empty()
                || strong.len() > 3
                || (!requested.is_empty() && strong.is_disjoint(&requested))
            {
                continue;
            }
            let mut score = 0.;
            let mut relevant = false;
            for (_, other, weight) in &notes {
                if !strong.is_disjoint(other) {
                    score += weight + 1.;
                    relevant |= *weight >= 1.5;
                }
            }
            if relevant && score > 3. && best.as_ref().is_none_or(|(s, _)| score > *s) {
                best = Some((score, strong))
            }
        }
        let Some((_, strong)) = best else { return };
        let mut files = Terms::new();
        for (_, keys, _) in &notes {
            if !strong.is_disjoint(keys) {
                files.extend(keys.iter().filter(|k| k.contains('.')).cloned());
            }
        }
        for (key, keys, affinity) in notes {
            if !keys.is_disjoint(&strong) {
                scores.insert(key.clone(), 6. + affinity.min(12.) / 5.);
            } else if keys.iter().all(|k| k.contains('.')) && !keys.is_disjoint(&files) {
                scores.insert(key.clone(), 4.);
            }
        }
        if self.config {
            for (key, (_, o)) in pool {
                if !code(o)
                    && (o.text.contains("--") || o.text.contains("配置"))
                    && !scores.contains_key(key)
                {
                    let overlap = words(&o.text).intersection(&self.terms).count();
                    if overlap > 0 {
                        scores.insert(key.clone(), 1. + 0.1 * overlap as f32);
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn anchors_are_complete_and_distinct() {
        let keys = reference_keys("!407 变更 #407 abc001ef short.cc !4070 abc001efx 20260402");
        assert_eq!(
            keys,
            ["!407", "#407", "abc001ef", "short.cc", "!4070"]
                .map(String::from)
                .into()
        );
        assert!(bare_identifier("ReadBuffer"));
        assert!(bare_identifier("BUFFER_FLAG"));
        assert!(!bare_identifier("ReadBuffer details"));
        assert!(!bare_identifier("meeting"));
    }

    #[test]
    fn versions_and_scope_limit_expansion() {
        let hybrid = RetrievalMode::Hybrid;
        assert!(Query::new("V2.0-3.x 中能照搬修复吗？", hybrid, false).is_none());
        assert!(Query::new("V2.0-3.x 是否包含 !407 修复？", hybrid, false).is_some());
        assert!(Query::new("!407", hybrid, true).is_none());
        assert!(Query::new("!407", RetrievalMode::Vector, false).is_none());
        assert!(Query::new("28 TB 容量", hybrid, false).is_some());
    }
}
