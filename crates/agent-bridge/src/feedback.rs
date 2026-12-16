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
        db.execute_batch("CREATE TABLE IF NOT EXISTS signals(q TEXT NOT NULL, task TEXT NOT NULL, object TEXT NOT NULL, version INTEGER NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, at INTEGER NOT NULL, UNIQUE(q,task,object,version)); CREATE INDEX IF NOT EXISTS signal_key ON signals(q,at);")?;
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
    let q = key(scope, q);
    tx.execute("DELETE FROM signals WHERE at<=unixepoch()-7776000", [])?;
    let changed=tx.execute("INSERT INTO signals VALUES(?1,?2,?3,?4,?5,?6,unixepoch())
        ON CONFLICT(q,task,object,version) DO UPDATE SET outcome=excluded.outcome,reason=excluded.reason,at=excluded.at
        WHERE outcome!=excluded.outcome OR reason!=excluded.reason",params![q,digest(task),id,v,outcome,reason])?;
    tx.execute("DELETE FROM signals WHERE rowid IN (SELECT rowid FROM signals ORDER BY rowid DESC LIMIT -1 OFFSET 10000)",[])?;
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
    Ok(rows.collect::<rusqlite::Result<_>>()?)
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
