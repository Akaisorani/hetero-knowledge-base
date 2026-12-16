//! Rebuildable project/topic/record index. The authoritative data is always
//! the current head, never a term posting. No generated claims are persisted.
use super::*;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS memory_topics_v1(
 workspace TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
 token INTEGER NOT NULL, weight INTEGER NOT NULL,
 PRIMARY KEY(workspace,project,id,revision,token)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS memory_topic_lookup ON memory_topics_v1(workspace,project,token,weight);
CREATE TABLE IF NOT EXISTS memory_topic_runs_v1(
 workspace TEXT NOT NULL, project TEXT NOT NULL, principal TEXT NOT NULL,
 stamp INTEGER NOT NULL, watermark INTEGER NOT NULL,
 PRIMARY KEY(workspace,project,principal)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS memory_topic_retire AFTER UPDATE OF revision ON memory_heads BEGIN
 DELETE FROM memory_topics_v1 WHERE workspace=old.workspace AND project=old.project AND id=old.id;
END;
CREATE TRIGGER IF NOT EXISTS memory_topic_remove AFTER DELETE ON memory_heads BEGIN
 DELETE FROM memory_topics_v1 WHERE workspace=old.workspace AND project=old.project AND id=old.id;
END;";
const PENDING: &str =
    " AND NOT EXISTS (SELECT 1 FROM memory_topics_v1 t WHERE t.workspace=m.workspace
 AND t.project=m.project AND t.id=m.id AND t.revision=m.revision AND t.token=0)";
const PAGE: usize = 64;

fn hash(s: &str) -> i64 {
    let digest = Sha256::digest(s.as_bytes());
    i64::from_le_bytes(digest[..8].try_into().unwrap()) | 1
}
fn han(c: char) -> bool {
    matches!(c,'㐀'..='鿿'|'ぁ'..='ヿ'|'가'..='힣')
}
fn useful(s: &str) -> bool {
    !s.chars().all(|c| c.is_numeric())
        && !matches!(
            s,
            "the"
                | "and"
                | "this"
                | "was"
                | "from"
                | "with"
                | "about"
                | "what"
                | "when"
                | "which"
                | "how"
                | "does"
                | "for"
                | "are"
                | "should"
                | "has"
                | "have"
                | "why"
                | "our"
                | "used"
                | "use"
                | "new"
                | "memory"
                | "session"
                | "project"
                | "summary"
                | "decision"
                | "handoff"
                | "verification"
                | "procedure"
                | "preference"
                | "trigger"
                | "steps"
                | "verify"
                | "verified_generation"
                | "lookup_files"
                | "cues"
                | "evidence_roles"
                | "recovery_mode"
                | "用户"
                | "记忆"
                | "记录"
                | "项目"
                | "如何"
                | "这个"
                | "什么"
                | "是否"
                | "我们"
                | "需要"
                | "使用"
                | "可以"
                | "之前"
                | "最近"
                | "已经"
                | "现在"
                | "以及"
                | "一个"
                | "对于"
                | "进行"
                | "相关"
                | "哪些"
                | "怎么"
                | "当前"
        )
}
fn words(s: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut prev = None;
    for c in s.chars() {
        if han(c) {
            if let Some(p) = prev {
                out.push(format!("{p}{c}"));
            }
            prev = Some(c);
        } else {
            prev = None;
        }
    }
    for term in s.split(|c: char| han(c) || !c.is_alphanumeric() && c != '_') {
        if (3..=80).contains(&term.len()) {
            out.push(term.to_lowercase());
            if term.contains('_') {
                out.extend(
                    term.split('_')
                        .filter(|s| s.len() >= 3)
                        .map(str::to_lowercase),
                );
            }
        }
    }
    let mut seen = BTreeSet::new();
    out.retain(|s| useful(s) && seen.insert(s.clone()));
    out
}
fn labels(title: &str, body: &str, evidence: &Value) -> BTreeMap<String, i32> {
    let mut map = BTreeMap::new();
    for word in words(title).into_iter().take(24) {
        map.insert(word, 4);
    }
    for word in words(body).into_iter().take(64) {
        map.entry(word).or_insert(1);
    }
    for proof in evidence.as_array().into_iter().flatten() {
        if let (Some(id), Some(v)) = (proof["object_id"].as_str(), proof["file_version"].as_i64()) {
            map.insert(format!("@{id}#{v}"), 8);
        }
    }
    map
}
fn features(m: &Memory) -> BTreeMap<String, i32> {
    labels(&m.title, &m.body, &m.evidence)
}

fn schema(db: &rusqlite::Connection) -> Result<bool> {
    Ok(db.table_exists(None, "memory_topics_v1")?
        && db.table_exists(None, "memory_topic_runs_v1")?)
}

// Lazy maintenance. Each edit retires old postings immediately. A new project,
// a backlog of 16 revisions, or 30 minutes of age triggers bounded catch-up.
pub(crate) fn maintain(p: &Profile) -> Result<()> {
    if !p.allow_write || !p.allow_memory || !p.allow_excerpts {
        return Ok(());
    }
    let Some(reader) = reader(p)? else {
        return Ok(());
    };
    let scope = params![p.workspace_id, p.scope_id, p.principal_id];
    let watermark: i64 = reader.query_row(
        "SELECT coalesce(max(rowid),0) FROM memory_revisions",
        [],
        |r| r.get(0),
    )?;
    let ready = schema(&reader)?;
    if ready
        && reader.query_row(
            "SELECT EXISTS(SELECT 1 FROM memory_topic_runs_v1
         WHERE workspace=?1 AND project=?2 AND principal=?3
         AND stamp>unixepoch()-1800 AND watermark BETWEEN ?4-15 AND ?4)",
            params![p.workspace_id, p.scope_id, p.principal_id, watermark],
            |r| r.get::<_, bool>(0),
        )?
    {
        return Ok(());
    }
    let missing = if ready { PENDING } else { "" };
    let mut batch = reader
        .prepare(&format!(
            "SELECT {FIELDS} {CURRENT} {missing} LIMIT {}",
            PAGE + 1
        ))?
        .query_map(scope, Memory::from_row)?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    drop(reader);
    let more = batch.len() > PAGE;
    batch.truncate(PAGE);
    let built = batch
        .iter()
        .map(|m| {
            let mut keys = features(m)
                .into_iter()
                .map(|(key, w)| (hash(&key), w))
                .collect::<Vec<_>>();
            keys.push((0, 0));
            keys
        })
        .collect::<Vec<_>>();
    p.check_grant()?;
    let mut db = records::writer(p)?;
    db.busy_timeout(std::time::Duration::from_millis(20))?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(SCHEMA)?;
    // TTL is checked on every read. Reclaim expired postings incrementally.
    tx.execute(
        "DELETE FROM memory_topics_v1 WHERE workspace=?1 AND project=?2 AND id IN (
        SELECT h.id FROM memory_heads h JOIN memory_revisions m USING(workspace,project,id,revision)
        WHERE m.workspace=?1 AND m.project=?2 AND (m.author=?3 OR m.visibility='project')
        AND m.expires<=unixepoch() AND EXISTS (
            SELECT 1 FROM memory_topics_v1 t WHERE t.workspace=m.workspace AND t.project=m.project
            AND t.id=m.id AND t.revision=m.revision AND t.token=0
        ) LIMIT 64)",
        scope,
    )?;
    {
        let mut insert =
            tx.prepare("INSERT OR IGNORE INTO memory_topics_v1 VALUES(?1,?2,?3,?4,?5,?6)")?;
        let mut valid = tx.prepare(&format!(
            "SELECT EXISTS(SELECT 1 {CURRENT} AND m.id=?4 AND m.revision=?5)"
        ))?;
        for (m, keys) in batch.iter().zip(built) {
            if !valid.query_row(
                params![p.workspace_id, p.scope_id, p.principal_id, m.id, m.revision],
                |r| r.get::<_, bool>(0),
            )? {
                continue;
            }
            for (key, w) in keys {
                insert.execute(params![
                    p.workspace_id,
                    p.scope_id,
                    m.id,
                    m.revision,
                    key,
                    w
                ])?;
            }
        }
    }
    tx.execute(
        "INSERT OR REPLACE INTO memory_topic_runs_v1 VALUES(?1,?2,?3,unixepoch(),?4)",
        params![
            p.workspace_id,
            p.scope_id,
            p.principal_id,
            if more { -1 } else { watermark }
        ],
    )?;
    p.check_grant()?;
    tx.commit()?;
    Ok(())
}

fn fetch(p: &Profile, keys: &[String], kind: Option<&str>) -> Result<Vec<Memory>> {
    if keys.is_empty() {
        return Ok(vec![]);
    }
    let Some(db) = reader(p)? else {
        return Ok(vec![]);
    };
    let has = schema(&db)?;
    let scope = params![p.workspace_id, p.scope_id, p.principal_id, kind];
    let mut rows = Vec::new();
    if has {
        // Only integer digests are interpolated. Authorize before ranking and limiting.
        let ids = keys
            .iter()
            .map(|s| hash(s).to_string())
            .collect::<Vec<_>>()
            .join(",");
        let sql = format!(
            "SELECT {FIELDS} FROM memory_topics_v1 t
            JOIN memory_heads h USING(workspace,project,id,revision)
            JOIN memory_revisions m USING(workspace,project,id,revision)
            WHERE t.workspace=?1 AND t.project=?2 AND t.token IN ({ids})
            AND (m.author=?3 OR m.visibility='project') AND m.state='active'
            AND (m.expires IS NULL OR m.expires>unixepoch()) AND (?4 IS NULL OR m.kind=?4)
            GROUP BY t.id ORDER BY count(*) DESC,sum(t.weight) DESC,m.created DESC,m.id LIMIT 128"
        );
        rows.extend(
            db.prepare(&sql)?
                .query_map(scope, Memory::from_row)?
                .collect::<rusqlite::Result<Vec<_>>>()?,
        );
    }
    // Recently written and legacy records remain available before maintenance.
    let missing = if has { PENDING } else { "" };
    let sql = format!(
        "SELECT {FIELDS} {CURRENT} {missing} AND (?4 IS NULL OR m.kind=?4) ORDER BY m.created DESC,m.id LIMIT 128"
    );
    rows.extend(
        db.prepare(&sql)?
            .query_map(scope, Memory::from_row)?
            .collect::<rusqlite::Result<Vec<_>>>()?,
    );
    Ok(rows)
}

pub(crate) struct Candidate {
    pub item: Memory,
    pub exact: bool,
    pub score: usize,
    pub anchors: BTreeMap<String, i32>,
}
impl Candidate {
    pub fn duplicate_key(&self) -> (String, String, String, String, String) {
        let m = &self.item;
        (
            m.kind.clone(),
            m.visibility.clone(),
            m.title.to_lowercase(),
            m.body.split_whitespace().collect::<Vec<_>>().join(" "),
            m.evidence.to_string(),
        )
    }
    pub fn kind(&self) -> &str {
        &self.item.kind
    }
}
// Do not combine unverified memories into a factual statement. The caller must
// validate candidates and their versioned references before using them as seeds.
pub(crate) fn direct(p: &Profile, q: &str, kind: Option<&str>) -> Result<Vec<Candidate>> {
    let _ = maintain(p);
    let keys = words(q).into_iter().take(32).collect::<Vec<_>>();
    let exact = candidates(p, q, kind)?;
    let mut seen = BTreeSet::new();
    let mut ranked = Vec::new();
    for (m, strict) in exact
        .into_iter()
        .map(|m| (m, true))
        .chain(fetch(p, &keys, kind)?.into_iter().map(|m| (m, false)))
    {
        if !seen.insert(m.id.clone()) {
            continue;
        }
        let anchors = features(&m);
        let hits = keys
            .iter()
            .filter_map(|key| anchors.get(key))
            .collect::<Vec<_>>();
        if !strict && hits.len() < keys.len().clamp(1, 2) {
            continue;
        }
        let score = hits.len() * 12 + hits.iter().map(|w| **w as usize).sum::<usize>();
        ranked.push(Candidate {
            item: m,
            exact: strict,
            score,
            anchors,
        });
    }
    // An explicit leading subject in a strong title match disambiguates
    // neighbouring projects with the same subsystem or meeting vocabulary.
    if let Some(subject) = keys.first()
        && ranked
            .iter()
            .any(|c| words(&c.item.title).first() == Some(subject))
    {
        ranked.retain(|c| c.exact || c.anchors.contains_key(subject));
    }
    ranked.sort_by_key(|c| {
        (
            std::cmp::Reverse((c.exact, c.score, c.item.created)),
            c.item.id.clone(),
        )
    });
    Ok(ranked)
}

pub(crate) fn expand(
    p: &Profile,
    seeds: &[Candidate],
    kind: Option<&str>,
) -> Result<Vec<Candidate>> {
    let mut keys = Vec::new();
    for seed in seeds.iter().take(3) {
        let mut terms = seed
            .anchors
            .iter()
            .filter(|(word, w)| **w >= 4 || word.contains('_'))
            .collect::<Vec<_>>();
        terms.sort_by_key(|(_, w)| std::cmp::Reverse(**w));
        keys.extend(terms.into_iter().take(10).map(|(s, _)| s.clone()));
    }
    let mut out = Vec::new();
    for m in fetch(p, &keys, kind)? {
        if seeds.iter().any(|s| s.item.id == m.id) {
            continue;
        }
        let anchors = features(&m);
        let score = seeds
            .iter()
            .take(3)
            .filter_map(|seed| {
                let common = shared(&anchors, &seed.anchors)?;
                // A word like “gateway” in two different titles cannot
                // bridge projects. Allow same-version proof or a symbol instead.
                let lead = words(&seed.item.title).into_iter().next();
                let same_subject = lead.is_some() && lead == words(&m.title).into_iter().next();
                let symbol = anchors.keys().any(|term| {
                    term.contains('_') && term.len() >= 6 && seed.anchors.contains_key(term)
                });
                (same_subject || symbol || common.1.starts_with('@')).then_some(common.0)
            })
            .max()
            .unwrap_or(0);
        if score > 0 {
            out.push(Candidate {
                item: m,
                exact: false,
                score,
                anchors,
            });
        }
    }
    for m in super::curation::neighbors(p, seeds, kind).unwrap_or_default() {
        if !seeds.iter().any(|c| c.item.id == m.id) {
            out.push(Candidate {
                anchors: features(&m),
                item: m,
                score: 40,
                exact: false,
            });
        }
    }
    out.sort_by_key(|c| {
        (
            std::cmp::Reverse((c.score, c.item.created)),
            c.item.id.clone(),
        )
    });
    Ok(out)
}

fn shared(left: &BTreeMap<String, i32>, right: &BTreeMap<String, i32>) -> Option<(usize, String)> {
    let mut matches = left
        .iter()
        .filter_map(|(s, w)| {
            let other = *right.get(s)?;
            let strength = if s.starts_with('@') {
                100
            } else if *w >= 4 && other >= 4 {
                10
            } else if s.contains('_') && s.len() >= 6 {
                8
            } else if *w >= 4 || other >= 4 {
                3
            } else {
                1
            };
            Some((strength, s))
        })
        .collect::<Vec<_>>();
    matches.sort_by_key(|(w, _)| std::cmp::Reverse(*w));
    let (best, term) = *matches.first()?;
    let score = matches.iter().map(|(w, _)| *w).sum::<usize>();
    (best >= 8 || (best >= 3 && score >= 6)).then(|| (score, term.clone()))
}

// A topic is an extractive view over verified return rows, never a citation ID.
// Use one common key per group rather than transitive similarity chains.
pub(crate) fn outline(rows: &[Value]) -> Vec<Value> {
    let keys = rows
        .iter()
        .map(|r| {
            labels(
                r["title"].as_str().unwrap_or_default(),
                r["excerpt"].as_str().unwrap_or_default(),
                &r["evidence"],
            )
        })
        .collect::<Vec<_>>();
    let mut groups = BTreeMap::<String, BTreeSet<usize>>::new();
    for (i, row) in rows.iter().enumerate() {
        if let Some(id) = row["reading_group"].as_u64() {
            groups.entry(format!("~{id}")).or_default().insert(i);
        }
    }
    for (i, left) in keys.iter().enumerate() {
        for (j, right) in keys.iter().enumerate().skip(i + 1) {
            if let Some((_, key)) = shared(left, right) {
                let lead = words(rows[i]["title"].as_str().unwrap_or_default())
                    .into_iter()
                    .next();
                let same_subject = lead.is_some()
                    && lead
                        == words(rows[j]["title"].as_str().unwrap_or_default())
                            .into_iter()
                            .next();
                if key.starts_with('@') || (key.contains('_') && key.len() >= 6) || same_subject {
                    let label = if !key.starts_with('@') && same_subject {
                        lead.unwrap_or(key)
                    } else {
                        key
                    };
                    groups.entry(label).or_default().extend([i, j]);
                }
            }
        }
    }
    let mut groups = groups.into_iter().collect::<Vec<_>>();
    groups.sort_by_key(|(k, members)| {
        std::cmp::Reverse((
            k.starts_with('~'),
            members.len(),
            k.starts_with('@'),
            k.len(),
        ))
    });
    let mut seen = BTreeSet::new();
    let mut topics = Vec::new();
    for (key, group) in groups {
        let members = group.difference(&seen).copied().collect::<Vec<_>>();
        if members.len() < 2 {
            continue;
        }
        seen.extend(members.iter().copied());
        let by_ref = key.starts_with('@');
        // Preserve the original title spelling for display. Identifiers can include underscores.
        let first = &rows[members[0]];
        let semantic = key.starts_with('~');
        let label = if by_ref || semantic {
            first["title"].as_str().unwrap_or("共同引用")
        } else {
            &key
        };
        let mut roles = BTreeMap::<&str, Vec<usize>>::new();
        for &i in &members {
            if let Some(role) = rows[i]["memory_kind"].as_str() {
                roles.entry(role).or_default().push(i);
            }
        }
        // Coexistence is not evidence that one instruction supersedes another.
        let review = roles.get("decision").is_some_and(|ids| ids.len() > 1);
        topics.push(
            json!({"label":label,"basis":if semantic{"semantic_link"}else if by_ref{"same_evidence"}else{"shared_term"},
            "members":members,"roles":roles,"multiple_decisions":review}),
        );
    }
    topics
}
