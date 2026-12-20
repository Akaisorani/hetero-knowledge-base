//! Bounded feedback for one authorization scope. No stored queries, excerpts or paths.
use crate::{Fault, Profile};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OpenFlags, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::path::Path;

pub(crate) fn scope(p: &Profile) -> String {
    digest(
        &json!([
            p.workspace_id,
            p.principal_id,
            p.scope_id,
            p.whole_workspace,
            p.allow_memory,
            p.native_grants,
            p.snapshot_sources
        ])
        .to_string(),
    )
}
fn digest(text: &str) -> String {
    format!("{:x}", Sha256::digest(text))
}
fn key(scope: &str, q: &str) -> String {
    digest(&format!(
        "{scope}\0{}",
        q.split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_lowercase()
    ))
}
// Transfer only across conservative surface variants, preserving word
// order, numbers, negation and entity names. Never persist user text.
fn family(scope: &str, query: &str) -> String {
    let lower = query.trim().to_lowercase();
    let mut q = lower
        .trim_end_matches(['?', '？', '.', '。', '!', '！'])
        .trim();
    for prefix in [
        "please ",
        "could you ",
        "can you ",
        "help me ",
        "find out ",
        "tell me ",
        "show me ",
        "look up ",
        "请问",
        "请帮我",
        "帮我",
        "查一下",
        "查询一下",
    ] {
        if let Some(rest) = q.strip_prefix(prefix) {
            q = rest.trim()
        }
    }
    let tokens = q
        .split_whitespace()
        .map(|word| match word {
            "largest" | "biggest" => "largest",
            w => w,
        })
        .collect::<Vec<_>>()
        .join(" ");
    let normalized = if tokens.chars().count() >= 8 {
        tokens.as_str()
    } else {
        query
    };
    key(scope, normalized)
}

fn db(data: &Path, write: bool) -> Result<Option<Connection>> {
    let path = data.join("retrieval-feedback.sqlite3");
    if !write && !path.try_exists()? {
        return Ok(None);
    }
    let flags = if write {
        OpenFlags::SQLITE_OPEN_CREATE | OpenFlags::SQLITE_OPEN_READ_WRITE
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    };
    let db = Connection::open_with_flags(path, flags | OpenFlags::SQLITE_OPEN_NOFOLLOW)?;
    db.busy_timeout(std::time::Duration::from_millis(500))?;
    if write {
        db.execute_batch("CREATE TABLE IF NOT EXISTS signals(q TEXT NOT NULL, task TEXT NOT NULL, object TEXT NOT NULL, version INTEGER NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, at INTEGER NOT NULL, UNIQUE(q,task,object,version)); CREATE INDEX IF NOT EXISTS signal_key ON signals(q,at); CREATE TABLE IF NOT EXISTS intents(q TEXT PRIMARY KEY, family TEXT NOT NULL); CREATE INDEX IF NOT EXISTS by_family ON intents(family);")?;
    }
    Ok(Some(db))
}

/// Callers must re-read the versioned evidence under their effective grant before writing.
pub fn record_verified(data: &Path, scope: &str, a: &Value) -> Result<Value> {
    let string = |k: &str| a[k].as_str().unwrap_or("").trim();
    let (q, task, id, outcome, reason) = (
        string("query"),
        string("task_id"),
        string("object_id"),
        string("outcome"),
        string("reason"),
    );
    let v = a["file_version"].as_i64().unwrap_or_default();
    ensure!(
        !q.is_empty()
            && q.len() <= 4096
            && !task.is_empty()
            && task.len() <= 128
            && id.len() <= 160
            && matches!(outcome, "helpful" | "irrelevant" | "missed" | "unresolved")
            && matches!(
                reason,
                "" | "wrong_topic"
                    | "stale"
                    | "weak_support"
                    | "duplicate"
                    | "missing"
                    | "verified"
            )
            && (if outcome == "unresolved" {
                id.is_empty() && v == 0
            } else {
                !id.is_empty() && v > 0
            }),
        Fault("invalid_arguments")
    );
    let mut db = db(data, true)?.unwrap();
    let tx = db.transaction()?;
    let group = family(scope, q);
    let q = key(scope, q);
    tx.execute(
        "INSERT OR REPLACE INTO intents VALUES(?1,?2)",
        params![q, group],
    )?;
    tx.execute("DELETE FROM signals WHERE at<=unixepoch()-7776000", [])?;
    let changed=tx.execute("INSERT INTO signals VALUES(?1,?2,?3,?4,?5,?6,unixepoch())
        ON CONFLICT(q,task,object,version) DO UPDATE SET outcome=excluded.outcome,reason=excluded.reason,at=excluded.at
        WHERE outcome!=excluded.outcome OR reason!=excluded.reason",params![q,digest(task),id,v,outcome,reason])?;
    tx.execute("DELETE FROM signals WHERE rowid IN (SELECT rowid FROM signals ORDER BY rowid DESC LIMIT -1 OFFSET 10000)",[])?;
    tx.execute(
        "DELETE FROM intents WHERE NOT EXISTS (SELECT 1 FROM signals s WHERE s.q=intents.q)",
        [],
    )?;
    let count:i64=tx.query_row("SELECT count(*) FROM signals WHERE q=?1 AND object=?2 AND version=?3 AND at>unixepoch()-7776000",params![q,id,v],|r|r.get(0))?;
    tx.commit()?;
    Ok(json!({"accepted":true,"changed":changed>0,"task_count":count,"outcome":outcome}))
}

#[derive(Debug)]
pub struct Vote {
    pub id: String,
    pub version: i64,
    pub score: i64,
    pub missed: bool,
}
pub fn votes(data: &Path, scope: &str, query: &str) -> Result<Vec<Vote>> {
    let Some(db) = db(data, false)? else {
        return Ok(vec![]);
    };
    let mut stmt=db.prepare("SELECT object,version,sum(CASE outcome WHEN 'irrelevant' THEN -1 ELSE 1 END) AS score,sum(outcome='missed')
        FROM signals WHERE q=? AND outcome!='unresolved' AND at>unixepoch()-7776000
        GROUP BY object,version HAVING abs(score)>=2 ORDER BY abs(score) DESC,max(at) DESC,object LIMIT 16")?;
    let rows = stmt.query_map([key(scope, query)], |r| {
        Ok(Vote {
            id: r.get(0)?,
            version: r.get(1)?,
            score: r.get(2)?,
            missed: r.get::<_, i64>(3)? >= 2,
        })
    })?;
    let mut votes = rows.collect::<rusqlite::Result<Vec<_>>>()?;
    if !votes.is_empty() || !db.table_exists(None, "intents")? {
        return Ok(votes);
    }
    // Count a task only once even if a host retries with several phrasings.
    // Keep explicit negative corrections as a veto rather than transferring them.
    let mut stmt = db.prepare(
        "WITH per_task AS (
      SELECT object,version,task,min(outcome!='irrelevant') ok,max(outcome='missed') missed
      FROM signals JOIN intents USING(q)
      WHERE family=?1 AND outcome!='unresolved' AND at>unixepoch()-7776000
      GROUP BY object,version,task)
      SELECT object,version,count(*),sum(missed) FROM per_task GROUP BY object,version
      HAVING min(ok)=1 AND count(*)>=2 ORDER BY count(*) DESC,object LIMIT 8",
    )?;
    for row in stmt.query_map([family(scope, query)], |r| {
        Ok(Vote {
            id: r.get(0)?,
            version: r.get(1)?,
            score: r.get(2)?,
            missed: r.get::<_, i64>(3)? >= 2,
        })
    })? {
        votes.push(row?)
    }
    Ok(votes)
}
/// Prompt a change of direction only after independent failures. A later success resets it.
pub fn advice(data: &Path, scope: &str, query: &str) -> Result<Option<&'static str>> {
    let Some(db) = db(data, false)? else {
        return Ok(None);
    };
    let failures: i64 = db.query_row(
        "SELECT count(DISTINCT task) FROM signals WHERE q=?1 AND outcome='unresolved'
        AND at>unixepoch()-7776000 AND rowid>coalesce((SELECT max(rowid) FROM signals
        WHERE q=?1 AND outcome IN ('helpful','missed')),0)",
        [key(scope, query)],
        |r| r.get(0),
    )?;
    Ok((failures>=2).then_some("Repeated evidence gap. Change direction: search an exact symbol or alias, inspect source coverage and verify the original before citing."))
}
pub fn matches(row: &Value, v: &Vote) -> bool {
    row["object_id"] == v.id
        && (row["file_version"] == v.version || row["source"]["version"] == v.version)
}
pub fn rank(rows: &mut [Value], votes: &[Vote]) {
    if !votes.is_empty() {
        rows.sort_by_key(|r| {
            -votes
                .iter()
                .find(|v| matches(r, v))
                .map_or(0, |v| v.score.signum())
        });
    }
}

#[test]
fn scope_version_and_independent_feedback() {
    let root = tempfile::tempdir().unwrap();
    let data = root.path();
    let task = "Who owns the Orion release 42?";
    let query = "Could you tell me who owns the Orion release 42?";
    let record = |q: &str, t: &str, action: &str| {
        record_verified(
            data,
            "a",
            &json!({"query":q,"task_id":t,"object_id":"x","file_version":2,"outcome":action}),
        )
        .unwrap()
    };
    record(task, "one", "missed");
    record(
        "Please tell me who owns the Orion release 42",
        "one",
        "missed",
    );
    assert!(votes(data, "a", query).unwrap().is_empty());
    record(task, "two", "missed");
    let v = votes(data, "a", query).unwrap();
    assert!(v[0].missed);
    assert!(!matches(&json!({"object_id":"x","file_version":3}), &v[0]));
    assert!(
        votes(data, "a", "Who owns the Orion release 43?")
            .unwrap()
            .is_empty()
    );
    assert!(votes(data, "b", query).unwrap().is_empty());
    record(query, "three", "irrelevant");
    assert!(votes(data, "a", query).unwrap().is_empty());
}
