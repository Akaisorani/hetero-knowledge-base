//! Fuse calibrated similarities rather than ordinal ranks from unrelated shards.
//! Keep bounded reserves for duplicates so a stale exemplar can be replaced.
use super::{SearchView, engines::Hit, lexical, model::hash};
use anyhow::Result;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::PathBuf,
};
pub(super) fn combine(vector: Vec<Hit>, lexical: Vec<Hit>) -> Vec<Hit> {
    // An absent vector is below this shard's cutoff. Bound its proxy
    // by the weakest observed similarity rather than a global magic score.
    let cutoff = vector
        .iter()
        .map(|h| h.score)
        .reduce(f32::min)
        .unwrap_or(0.);
    let mut scores = BTreeMap::new();
    for h in vector {
        scores.insert(h.id, h.score);
    }
    for h in lexical {
        let s = scores.entry(h.id).or_insert(cutoff * 0.965);
        *s += 0.025 * h.score;
    }
    scores
        .into_iter()
        .map(|(id, score)| Hit { id, score })
        .collect()
}
type Candidate = (PathBuf, i64, Hit);
struct Entry {
    row: Candidate,
    body: String,
}
pub(super) struct Pool {
    terms: BTreeSet<String>,
    identifiers: Vec<String>,
    chart: bool,
    phrases: Vec<String>,
    entries: Vec<Entry>,
}
impl Pool {
    pub fn new(q: &str) -> Self {
        let mut terms = BTreeSet::new();
        lexical::tokenize(q, |t| {
            if terms.len() < 64 && lexical::significant(t) && t.chars().count() > 1 {
                terms.insert(t.to_owned());
            }
        });
        Self {
            identifiers: q
                .split(|c: char| !c.is_ascii_alphanumeric() && c != '-' && c != '_')
                .filter(|s| {
                    s.len() >= 3
                        && s.bytes().any(|c| c.is_ascii_alphabetic())
                        && s.bytes().any(|c| c.is_ascii_digit())
                })
                .take(12)
                .map(str::to_ascii_lowercase)
                .collect(),
            phrases: q
                .split(|c: char| !c.is_ascii_alphanumeric() && !matches!(c, ' ' | '_' | '-'))
                .map(str::trim)
                .filter(|s| {
                    s.len() >= 5 && s.contains(' ') && s.bytes().any(|b| b.is_ascii_alphabetic())
                })
                .take(6)
                .map(str::to_ascii_lowercase)
                .collect(),
            chart: ["横轴", "纵轴", "曲线", "图中", "图表", "chart", "plot"]
                .iter()
                .any(|s| q.to_lowercase().contains(s)),
            terms,
            entries: vec![],
        }
    }
    pub fn merge(
        &mut self,
        view: &SearchView,
        path: PathBuf,
        hits: Vec<Hit>,
        budget: usize,
    ) -> Result<()> {
        let ids = hits.iter().map(|h| h.id.clone()).collect();
        let mut objects = view
            .workspace
            .lookup(view.generation, &ids)?
            .into_iter()
            .map(|o| (o.id.clone(), o))
            .collect::<BTreeMap<_, _>>();
        for mut hit in hits {
            let Some(o) = objects.remove(&hit.id) else {
                continue;
            };
            let text = o.text;
            let key = content_key(&hit.id, &text);

            let mut covered = BTreeSet::new();
            lexical::tokenize(&text, |t| {
                if self.terms.contains(t) {
                    covered.insert(t.to_owned());
                }
            });
            let coverage = covered.len() as f32 / self.terms.len().max(1) as f32;
            hit.score += coverage * 0.24;
            if !self.identifiers.is_empty()
                && text
                    .split(|c: char| !c.is_ascii_alphanumeric() && c != '_' && c != '-')
                    .any(|word| {
                        self.identifiers
                            .iter()
                            .any(|id| word.eq_ignore_ascii_case(id))
                    })
            {
                hit.score += 0.09;
            }
            if !self.phrases.is_empty()
                && self
                    .phrases
                    .iter()
                    .any(|p| text.to_ascii_lowercase().contains(p))
            {
                hit.score += 0.075;
            }
            if self.chart && !covered.is_empty() && text.contains("[图表数据]") {
                hit.score += 0.085;
            }

            self.entries.push(Entry {
                row: (path.clone(), view.generation, hit),
                body: key,
            });
        }
        if self.entries.len() > budget * 6 {
            self.order();
            self.entries.truncate(budget * 3);
        }
        Ok(())
    }
    fn order(&mut self) {
        self.entries.sort_by(|a, b| {
            b.row
                .2
                .score
                .total_cmp(&a.row.2.score)
                .then_with(|| a.row.2.id.cmp(&b.row.2.id))
        });
        let mut bodies = BTreeSet::new();
        // Only byte-identical passages may move to the reserve. Keep their
        // original IDs so stale copies can still be replaced during verification.
        let mut copies = Vec::new();
        let mut distinct = Vec::new();
        for e in self.entries.drain(..) {
            if bodies.insert(e.body.clone()) {
                distinct.push(e);
            } else {
                copies.push(e);
            }
        }
        distinct.extend(copies);
        self.entries = distinct;
    }
    pub fn finish(mut self, n: usize) -> Vec<Candidate> {
        self.order();
        self.entries
            .into_iter()
            .take(n)
            .enumerate()
            .map(|(i, e)| {
                let mut row = e.row;
                row.2.score = 2. / (61. + i as f32);
                row
            })
            .collect()
    }
}

// A placeholder alone cannot establish identity of two images.
fn content_key(id: &str, text: &str) -> String {
    if text.is_empty() || text.contains("[嵌入图片") {
        return format!("object:{id}");
    }
    hash(text.as_bytes())
}

// Compare complete numeric literals including signs, dates and significant
// leading zeros. Use lexical coverage to resolve close reciprocal ranks within one index.
pub(super) fn refine_hybrid(
    view: &SearchView,
    q: &str,
    hits: &mut [Hit],
    across: bool,
) -> Result<()> {
    if hits.len() < 2 || (across && !q.bytes().any(|b| b.is_ascii_digit())) {
        return Ok(());
    }
    static NUMBER: std::sync::LazyLock<regex::Regex> =
        std::sync::LazyLock::new(|| regex::Regex::new(r"[+-]?[0-9]+(?:[./:-][0-9]+)*%?").unwrap());
    let wanted = NUMBER
        .find_iter(q)
        .take(32)
        .map(|m| m.as_str())
        .collect::<BTreeSet<_>>();
    let mut keys = BTreeMap::new();
    let terms = if across {
        BTreeSet::new()
    } else {
        Pool::new(q).terms
    };
    let ids = hits.iter().map(|h| h.id.clone()).collect();
    let mut boosts = BTreeMap::new();
    for o in view.workspace.lookup(view.generation, &ids)? {
        if !across {
            keys.insert(o.id.clone(), content_key(&o.id, &o.text));
        }
        if !terms.is_empty() {
            let mut covered = BTreeSet::new();
            lexical::tokenize(&o.text, |t| {
                if terms.contains(t) {
                    covered.insert(t.to_owned());
                }
            });
            boosts.insert(
                o.id.clone(),
                0.012 * covered.len() as f32 / terms.len() as f32,
            );
        }
        if wanted.is_empty() {
            continue;
        }
        let found = NUMBER
            .find_iter(&o.text)
            .map(|m| m.as_str())
            .filter(|m| wanted.contains(m))
            .collect::<BTreeSet<_>>();
        let strength = if across { 0.14 } else { 0.005 };
        *boosts.entry(o.id).or_default() += strength * found.len() as f32 / wanted.len() as f32;
    }
    for h in hits.iter_mut() {
        h.score += boosts.get(&h.id).copied().unwrap_or_default();
    }
    hits.sort_by(|a, b| b.score.total_cmp(&a.score));
    if !across {
        let mut seen = BTreeSet::new();
        let mut reserve = hits.last().unwrap().score;
        for h in hits.iter_mut() {
            if keys.get(&h.id).is_some_and(|key| !seen.insert(key)) {
                reserve = reserve.next_down();
                h.score = reserve;
            }
        }
        hits.sort_by(|a, b| b.score.total_cmp(&a.score));
    }
    Ok(())
}
