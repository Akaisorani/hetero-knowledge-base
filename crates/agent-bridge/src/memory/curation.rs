//! Local, version-bound reading lists. No generated summaries become facts.
//! The only persistent model output is membership and verified byte ranges.
use super::*;
use crate::{backend::verify_memory, feedback, view::ReadView};
use anyhow::ensure;
use std::{
    collections::{BTreeMap, BTreeSet},
    future::Future,
    path::Path,
};

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS reading_seen(
 scope TEXT, id TEXT, rev INTEGER, stamp INTEGER, PRIMARY KEY(scope,id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS reading_members(
 scope TEXT, topic TEXT, id TEXT, rev INTEGER, start INTEGER, end_byte INTEGER,
 PRIMARY KEY(scope,topic,id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS reading_lookup ON reading_members(scope,id,rev);
CREATE TRIGGER IF NOT EXISTS reading_retire AFTER UPDATE OF revision ON memory_heads BEGIN
 DELETE FROM reading_members WHERE id=old.id AND rev=old.revision
 AND scope IN (SELECT scope FROM reading_scopes WHERE workspace=old.workspace AND project=old.project);
END;
CREATE TABLE IF NOT EXISTS reading_scopes(scope TEXT PRIMARY KEY, workspace TEXT, project TEXT) WITHOUT ROWID;";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Answer {
    picks: Vec<Pick>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pick {
    group: u8,
    n: usize,
    quote: String,
}

fn validate(packet: &Value, answer: Value) -> Result<Vec<Vec<(usize, usize, usize)>>> {
    let result: Answer =
        serde_json::from_value(answer).map_err(|_| Fault("invalid_memory_groups"))?;
    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    let mut grouped = BTreeMap::<u8, Vec<Pick>>::new();
    for pick in result.picks {
        grouped.entry(pick.group).or_default().push(pick);
    }
    for group in grouped.into_values() {
        ensure!((2..=6).contains(&group.len()), "invalid group size");
        let mut members = Vec::new();
        for pick in group {
            let body = packet["notes"]
                .get(pick.n)
                .and_then(|v| v["text"].as_str())
                .ok_or(Fault("unknown_memory"))?;
            let quote = pick.quote.trim();
            ensure!(
                seen.insert(pick.n) && (4..=180).contains(&quote.chars().count()),
                "invalid memory highlight"
            );
            let start = body.find(quote).ok_or(Fault("unsupported_memory_quote"))?;
            members.push((pick.n, start, start + quote.len()));
        }
        out.push(members);
    }
    Ok(out)
}

type Group = Vec<(usize, usize, usize)>;

fn reviewed(mut groups: Vec<Group>, reply: Value) -> Result<Vec<Group>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Review {
        keep: Vec<usize>,
    }
    let result: Review =
        serde_json::from_value(reply).map_err(|_| Fault("invalid_memory_review"))?;
    let mut kept: BTreeSet<_> = result.keep.iter().copied().collect();
    ensure!(
        kept.len() == result.keep.len(),
        Fault("duplicate_review_member")
    );
    for group in &mut groups {
        group.retain(|(n, _, _)| kept.remove(n));
    }
    ensure!(kept.is_empty(), Fault("unknown_review_member"));
    groups.retain(|g| g.len() >= 2);
    Ok(groups)
}

fn pending(p: &Profile) -> Result<Vec<(Memory, bool)>> {
    let Some(db) = reader(p)? else {
        return Ok(vec![]);
    };
    let scope = feedback::scope(p);
    let ready = db.table_exists(None, "reading_seen")?;
    let visited = if ready {
        "EXISTS(SELECT 1 FROM reading_seen s WHERE s.scope=?4 AND s.id=m.id AND s.rev=m.revision AND stamp>=0)"
    } else {
        "?4 IS NULL"
    };
    let available = if ready {
        "AND NOT EXISTS(SELECT 1 FROM reading_seen s WHERE s.scope=?4 AND s.id=m.id AND s.rev=m.revision AND stamp<0 AND -stamp>unixepoch()-86400)"
    } else {
        ""
    };
    let query = format!(
        "SELECT {FIELDS}, {visited} AS seen {CURRENT}
      AND m.author=?3 AND m.kind!='procedure' {available}
      ORDER BY seen,m.rowid DESC LIMIT 40"
    );
    let mut stmt = db.prepare(&query)?;
    let items = stmt
        .query_map(
            params![p.workspace_id, p.scope_id, p.principal_id, scope],
            |r| Ok((Memory::from_row(r)?, r.get::<_, bool>(11)?)),
        )?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(items)
}

async fn live(p: &Profile, kb: Option<&Path>, view: &ReadView, m: &Memory) -> Result<bool> {
    match verify_memory(p, kb, view, m).await {
        Ok(()) => Ok(true),
        Err(e)
            if e.downcast_ref::<Fault>()
                .is_some_and(|f| matches!(f.0, "stale_evidence" | "evidence_unavailable")) =>
        {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

/// Invoked only from the local CLI with explicit sharing. No model tool is
/// exported over MCP, and no writer transaction is held across a network call.
pub async fn curate<F, Fut>(
    path: &Path,
    workspace: &Path,
    kb: &Path,
    model: Option<(&str, usize)>,
    encode: impl FnOnce(&[&str]) -> Result<Vec<Vec<f32>>>,
    send: F,
) -> Result<Value>
where
    F: Fn(Value) -> Fut,
    Fut: Future<Output = Result<Value>>,
{
    let p = Profile::load(path)?;
    let desktop =
        p.workspace_id == "desktop" && p.scope_id == "desktop" && p.principal_id == "local-user";
    ensure!(
        p.data_dir == workspace.canonicalize()?
            && p.whole_workspace
            && (desktop || p.allow_model)
            && p.allow_memory
            && p.allow_write
            && p.allow_excerpts,
        Fault("permission_denied")
    );
    let active = || -> Result<()> {
        p.check_grant()?;
        ensure!(
            !desktop || !path.with_file_name("host-access-paused").try_exists()?,
            Fault("permission_denied")
        );
        Ok(())
    };
    active()?;
    let noop = json!({"processed":0,"groups":0,"model_calls":0});
    let mut candidates = pending(&p)?;
    if !candidates.iter().any(|(_, seen)| !*seen) {
        return Ok(noop);
    }
    let mut semantic = 0;
    let mut encoded = 0;
    let mut fallback = false;
    if let Some((model, dims)) = model {
        match super::semantic_batch::shortlist(&p, &candidates, model, dims, encode) {
            Ok((older, count)) => {
                encoded = count;
                if candidates.len() > 20 {
                    let split = candidates.iter().take_while(|(_, s)| !*s).count().min(12);
                    semantic = older
                        .iter()
                        .filter(|(m, _)| !candidates.iter().take(20).any(|(r, _)| r.id == m.id))
                        .count();
                    let chosen = older
                        .iter()
                        .map(|(m, _)| m.id.clone())
                        .collect::<BTreeSet<_>>();
                    candidates.retain(|(m, _)| !chosen.contains(&m.id));
                    candidates.splice(split..split, older);
                }
            }
            Err(_) => fallback = true,
        }
    }
    let view = ReadView::open(&p, Some(kb), "recall_memories", &json!({})).await?;
    let mut batch = Vec::new();
    let mut stale = Vec::new();
    for (m, seen) in candidates {
        if live(&p, Some(kb), &view, &m).await? {
            batch.push((m, seen));
            if batch.len() == 20 {
                break;
            }
        } else if !seen {
            stale.push(m);
        }
    }
    if !stale.is_empty() {
        // Back off stale revisions for one day so they cannot starve older pages.
        active()?;
        let mut db = records::writer(&p)?;
        let tx = db.transaction()?;
        tx.execute_batch(SCHEMA)?;
        let scope = feedback::scope(&p);
        for m in stale {
            tx.execute(
                "INSERT INTO reading_seen VALUES(?1,?2,?3,-unixepoch())
                ON CONFLICT(scope,id) DO UPDATE SET rev=excluded.rev,stamp=excluded.stamp
                WHERE rev<excluded.rev OR (rev=excluded.rev AND stamp<0)",
                params![scope, m.id, m.revision],
            )?;
        }
        active()?;
        tx.commit()?;
    }
    if batch.len() < 2 || batch.iter().all(|(_, seen)| *seen) {
        return Ok(noop);
    }
    let notes: Vec<_> = batch
        .iter()
        .enumerate()
        .map(|(n, (m, _))| {
            json!({
                "n":n,"title":m.title.chars().take(80).collect::<String>(),
                "kind":m.kind,"text":m.body.chars().take(400).collect::<String>()
            })
        })
        .collect();
    let packet = json!({"notes":notes});
    active()?;
    let answer = send(packet.clone()).await?;
    active()?;
    let mut groups = validate(&packet, answer)?;
    let proposed = groups.len();
    groups.retain(|group| group.iter().any(|(i, _, _)| !batch[*i].1));
    let mut calls = 1;
    if !groups.is_empty() {
        // Check the references again before a second, independent request.
        for (m, _) in &batch {
            verify_memory(&p, Some(kb), &view, m).await?;
        }
        active()?;
        let proposals: Vec<Vec<_>> = groups
            .iter()
            .map(|g| g.iter().map(|(i, _, _)| &packet["notes"][*i]).collect())
            .collect();
        let review = send(json!({"review":proposals})).await?;
        active()?;
        calls += 1;
        groups = reviewed(groups, review)?;
    }
    for (m, _) in &batch {
        verify_memory(&p, Some(kb), &view, m).await?;
    }
    let scope = feedback::scope(&p);
    let mut db = records::writer(&p)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(SCHEMA)?;
    tx.execute(
        "INSERT OR IGNORE INTO reading_scopes VALUES(?1,?2,?3)",
        params![scope, p.workspace_id, p.scope_id],
    )?;
    let mut valid = tx.prepare(&format!(
        "SELECT EXISTS(SELECT 1 {CURRENT} AND m.id=?4 AND m.revision=?5)"
    ))?;
    for (m, seen) in &batch {
        ensure!(
            valid.query_row(
                params![p.workspace_id, p.scope_id, p.principal_id, m.id, m.revision],
                |r| r.get::<_, bool>(0)
            )?,
            Fault("scope_changed")
        );
        if !seen {
            let changed=tx.execute("INSERT INTO reading_seen VALUES(?1,?2,?3,unixepoch())
               ON CONFLICT(scope,id) DO UPDATE SET rev=excluded.rev,stamp=excluded.stamp WHERE rev!=excluded.rev OR stamp<0",params![scope,m.id,m.revision])?;
            ensure!(changed == 1, "batch already processed");
        }
    }
    drop(valid);
    let mut stored = 0;
    for group in groups {
        if group.iter().all(|(i, _, _)| batch[*i].1) {
            continue;
        }
        let topic = uuid::Uuid::new_v4().to_string();
        for (i, start, end) in group {
            let m = &batch[i].0;
            tx.execute(
                "INSERT INTO reading_members VALUES(?1,?2,?3,?4,?5,?6)",
                params![scope, topic, m.id, m.revision, start as i64, end as i64],
            )?;
        }
        stored += 1;
    }
    active()?;
    tx.commit()?;
    Ok(
        json!({"processed":batch.iter().filter(|(_,s)|!*s).count(),"groups":stored,"proposed":proposed,"semantic_promotions":semantic,"new_vectors":encoded,"vector_fallback":fallback,"model_calls":calls,"notes":batch.len()}),
    )
}

fn indexed(p: &Profile) -> Result<Option<rusqlite::Connection>> {
    let Some(db) = reader(p)? else {
        return Ok(None);
    };
    Ok(db.table_exists(None, "reading_members")?.then_some(db))
}

pub(crate) fn neighbors(
    p: &Profile,
    seeds: &[topics::Candidate],
    kind: Option<&str>,
) -> Result<Vec<Memory>> {
    let Some(db) = indexed(p)? else {
        return Ok(vec![]);
    };
    let scope = feedback::scope(p);
    let mut out = Vec::new();
    let mut stmt = db.prepare(&format!(
        "SELECT {FIELDS} {CURRENT}
     AND (?4 IS NULL OR m.kind=?4) AND (m.id,m.revision) IN (
        SELECT b.id,b.rev FROM reading_members a JOIN reading_members b USING(scope,topic)
        WHERE a.scope=?5 AND a.id=?6 AND a.rev=?7 AND b.id!=a.id)
     ORDER BY m.created DESC,m.id LIMIT 12"
    ))?;
    for seed in seeds.iter().take(3) {
        out.extend(
            stmt.query_map(
                params![
                    p.workspace_id,
                    p.scope_id,
                    p.principal_id,
                    kind,
                    scope,
                    seed.item.id,
                    seed.item.revision
                ],
                Memory::from_row,
            )?
            .collect::<rusqlite::Result<Vec<_>>>()?,
        );
    }
    Ok(out)
}

// Attach only groups whose endpoints were both verified for this response.
// The UI sees ephemeral ordinals, never IDs of other records in a group.
pub(crate) fn decorate(
    p: &Profile,
    selected: &[topics::Candidate],
    rows: &mut [Value],
) -> Result<()> {
    if rows.len() < 2 {
        return Ok(());
    }
    let Some(db) = indexed(p)? else { return Ok(()) };
    let scope = feedback::scope(p);
    let mut groups = BTreeMap::<String, Vec<(usize, &str)>>::new();
    let mut stmt=db.prepare("SELECT topic,start,end_byte FROM reading_members WHERE scope=?1 AND id=?2 AND rev=?3 ORDER BY topic LIMIT 32")?;
    for (i, c) in selected.iter().enumerate() {
        let m = &c.item;
        let mut matches = stmt.query(params![scope, m.id, m.revision])?;
        while let Some(row) = matches.next()? {
            if let Some(quote) = m
                .body
                .get(row.get::<_, u32>(1)? as usize..row.get::<_, u32>(2)? as usize)
            {
                groups.entry(row.get(0)?).or_default().push((i, quote));
            }
        }
    }
    let mut ordered: Vec<_> = groups.values().filter(|g| g.len() > 1).collect();
    ordered.sort_by_key(|g| (std::cmp::Reverse(g.len()), g[0].0));
    let mut used = BTreeSet::new();
    for (ordinal, group) in ordered.into_iter().enumerate() {
        if group.iter().filter(|(i, _)| !used.contains(i)).count() < 2 {
            continue;
        }
        for &(i, quote) in group {
            if used.insert(i) {
                rows[i]["reading_group"] = json!(ordinal);
                rows[i]["highlight"] = json!(quote);
            }
        }
    }
    Ok(())
}

pub(crate) async fn handbook(
    p: &Profile,
    kb: Option<&Path>,
    view: &ReadView,
    limit: usize,
) -> Result<(Vec<Value>, bool)> {
    let Some(db) = indexed(p)? else {
        return Ok((vec![], false));
    };
    let scope = feedback::scope(p);
    let sql = format!(
        "SELECT {FIELDS} {CURRENT} AND (m.id,m.revision) IN (
       SELECT id,rev FROM reading_members WHERE scope=?4)
       ORDER BY m.rowid DESC LIMIT 48"
    );
    let items = db
        .prepare(&sql)?
        .query_map(
            params![p.workspace_id, p.scope_id, p.principal_id, scope],
            Memory::from_row,
        )?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    drop(db);
    let truncated = items.len() == 48;
    let mut selected = Vec::new();
    let mut rows = Vec::new();
    for item in items {
        if live(p, kb, view, &item).await? {
            rows.push(item.render(p, false));
            selected.push(topics::Candidate {
                item,
                anchors: BTreeMap::new(),
                exact: false,
                score: 0,
            });
        }
    }
    decorate(p, &selected, &mut rows)?;
    let mut out = Vec::new();
    let mut more = truncated;
    for group in topics::outline(&rows) {
        if group["basis"] != "semantic_link" {
            continue;
        }
        let Some(members) = group["members"].as_array() else {
            continue;
        };
        let space = limit - out.len();
        if space < members.len() {
            more = true;
        }
        if space < 2 {
            break;
        }
        for index in members.iter().take(space) {
            let i = index.as_u64().ok_or(Fault("invalid_index"))? as usize;
            let item = &selected[i].item;
            ensure!(
                current(p, &item.id)?.revision == item.revision,
                Fault("scope_changed")
            );
            let mut row = rows[i].take();
            row["excerpt"] = row["highlight"].clone();
            out.push(row);
        }
    }
    Ok((out, more))
}
