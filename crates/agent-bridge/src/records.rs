use crate::{Fault, Profile, is_id};
use anyhow::Result;
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs::OpenOptions;

pub(crate) const DB: &str = "agent-records.sqlite3";
pub(crate) const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS records (
 workspace TEXT NOT NULL, scope TEXT NOT NULL, id TEXT NOT NULL, author TEXT NOT NULL,
 revision INTEGER NOT NULL, body TEXT, evidence TEXT NOT NULL,
 PRIMARY KEY(workspace,scope,id)
);
CREATE TABLE IF NOT EXISTS receipts (
 workspace TEXT NOT NULL, principal TEXT NOT NULL, key TEXT NOT NULL, scope TEXT NOT NULL,
 digest TEXT NOT NULL, job TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL,
 PRIMARY KEY(workspace,principal,key)
);";

pub(crate) fn receipt_owner(p: &Profile) -> String {
    p.peer.as_ref().map_or_else(
        || p.principal_id.clone(),
        |peer| format!("{}@{}", p.principal_id, peer.device),
    )
}

pub(crate) fn writer(p: &Profile) -> Result<Connection> {
    Ok(Connection::open_with_flags(
        p.data_dir.join(DB),
        OpenFlags::default() | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?)
}
pub(crate) fn reader(p: &Profile) -> Result<Option<Connection>> {
    let path = p.data_dir.join(DB);
    if !path.try_exists()? {
        return Ok(None);
    }
    Ok(Some(Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?))
}

pub(crate) fn search(p: &Profile, q: &str, limit: usize) -> Result<Vec<Value>> {
    let Some(c) = reader(p)? else {
        return Ok(vec![]);
    };
    let mut stmt = c.prepare(
        "SELECT id,revision,body FROM records WHERE workspace=?1 AND scope=?2
      AND body IS NOT NULL AND (instr(lower(body),lower(?3))>0 OR instr(lower(id),lower(?3))>0)
      ORDER BY id LIMIT ?4",
    )?;
    let rows = stmt.query_map(
        params![p.workspace_id, p.scope_id, q, i64::try_from(limit)?],
        |r| {
            let id: String = r.get(0)?;
            let revision: i64 = r.get(1)?;
            let mut item =
                json!({"object_id":format!("record:{id}"),"file_version":revision,"kind":"record"});
            if p.allow_excerpts {
                let body: String = r.get(2)?;
                item["excerpt"] = json!(body.chars().take(512).collect::<String>());
            }
            Ok(item)
        },
    )?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

pub(crate) fn evidence(p: &Profile, id: &str, version: i64) -> Result<Value> {
    let c = reader(p)?.ok_or(Fault("evidence_unavailable"))?;
    let row: Option<(i64, String, String)> = c
        .query_row(
            "SELECT revision,body,evidence FROM records
      WHERE workspace=?1 AND scope=?2 AND id=?3 AND body IS NOT NULL",
            params![p.workspace_id, p.scope_id, id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    let (revision, body, refs) = row.ok_or(Fault("evidence_unavailable"))?;
    if revision != version {
        return Err(Fault("stale_evidence").into());
    }
    let mut item =
        json!({"object_id":format!("record:{id}"),"file_version":revision,"kind":"record"});
    if p.allow_excerpts {
        item["text"] = json!(body);
        item["evidence"] = serde_json::from_str(&refs)?;
    }
    Ok(item)
}

pub(crate) fn job(p: &Profile, id: &str) -> Result<Value> {
    let c = reader(p)?.ok_or(Fault("job_unavailable"))?;
    let receipt:Option<String>=c.query_row("SELECT receipt FROM receipts WHERE job=?1 AND workspace=?2 AND scope=?3 AND principal=?4",
      params![id,p.workspace_id,p.scope_id,receipt_owner(p)], |r|r.get(0)).optional()?;
    Ok(serde_json::from_str(
        &receipt.ok_or(Fault("job_unavailable"))?,
    )?)
}

pub(crate) fn digest(p: &Profile, a: &Value) -> Result<String> {
    let mut payload = json!([
        p.scope_id,
        a["kind"],
        a["record_id"],
        a["expected_revision"],
        a["text"],
        a.get("evidence").cloned().unwrap_or(json!([]))
    ]);
    if a["kind"]
        .as_str()
        .is_some_and(|kind| kind.starts_with("memory."))
    {
        payload = json!([p.scope_id, a]);
    }
    payload.sort_all_objects();
    Ok(format!(
        "{:x}",
        Sha256::digest(serde_json::to_vec(&payload)?)
    ))
}

pub(crate) fn prior(c: &Connection, p: &Profile, a: &Value) -> Result<Option<Value>> {
    let row: Option<(String, String)> = c
        .query_row(
            "SELECT digest,receipt FROM receipts WHERE workspace=?1 AND principal=?2 AND key=?3",
            params![
                p.workspace_id,
                receipt_owner(p),
                a["idempotency_key"].as_str()
            ],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    let Some((stored, receipt)) = row else {
        return Ok(None);
    };
    if stored != digest(p, a)? {
        return Err(Fault("conflict").into());
    }
    Ok(Some(serde_json::from_str(&receipt)?))
}

pub(crate) fn replay(p: &Profile, a: &Value) -> Result<Option<Value>> {
    match reader(p)? {
        Some(c) => prior(&c, p, a),
        None => Ok(None),
    }
}

pub(crate) fn write(p: &Profile, a: &Value) -> Result<Value> {
    let key = a["idempotency_key"].as_str().unwrap_or("");
    let id = a["record_id"].as_str().unwrap_or("");
    let expected = a["expected_revision"].as_i64().unwrap_or(-1);
    if !is_id(key) || !is_id(id) || expected < 0 || expected == i64::MAX {
        return Err(Fault("invalid_arguments").into());
    }
    let body = a.get("text").and_then(Value::as_str);
    match a["kind"].as_str() {
        Some("record.put") if body.is_some_and(|s| !s.trim().is_empty() && s.len() <= 16_384) => (),
        Some("record.retract") if expected > 0 && body.is_none() && a.get("evidence").is_none() => {
        }
        _ => return Err(Fault("invalid_arguments").into()),
    }
    let evidence = a.get("evidence").cloned().unwrap_or(json!([]));
    let digest = digest(p, a)?;
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(p.data_dir.join("writer.lock"))?;
    crate::team::acquire(&lock, p)?;
    let mut c = writer(p)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(SCHEMA)?;
    p.check_grant()?;
    if let Some(receipt) = prior(&tx, p, a)? {
        return Ok(receipt);
    }
    let changed = if expected == 0 {
        tx.execute(
            "INSERT INTO records VALUES(?1,?2,?3,?4,1,?5,?6) ON CONFLICT DO NOTHING",
            params![
                p.workspace_id,
                p.scope_id,
                id,
                p.principal_id,
                body,
                evidence.to_string()
            ],
        )?
    } else {
        tx.execute("UPDATE records SET revision=revision+1,body=?1,evidence=?2 WHERE workspace=?3 AND scope=?4 AND id=?5 AND revision=?6 AND (author=?7 OR ?8) AND body IS NOT NULL",
          params![body,evidence.to_string(),p.workspace_id,p.scope_id,id,expected,p.principal_id,p.team_id.is_some()])?
    };
    if changed == 0 {
        return Err(Fault("conflict").into());
    }
    if p.team_id.is_some() {
        crate::team::append(&tx, p, &format!("record:{id}"), expected+1,
            if body.is_none() {"retracted"} else if expected==0 {"created"} else {"edited"})?;
    }
    let job = uuid::Uuid::new_v4().to_string();
    let receipt = json!({"status":"published","job_id":job,"object_id":format!("record:{id}"),"revision":expected+1});
    tx.execute(
        "INSERT INTO receipts VALUES(?1,?2,?3,?4,?5,?6,?7)",
        params![
            p.workspace_id,
            receipt_owner(p),
            key,
            p.scope_id,
            digest,
            job,
            receipt.to_string()
        ],
    )?;
    tx.commit()?;
    Ok(receipt)
}
