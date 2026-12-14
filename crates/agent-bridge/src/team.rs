//! Explicit project scopes. Changing the membership of a source set never widens
//! an existing grant or reuses its collaborative record namespace.
use crate::{Fault, Profile, records};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OpenFlags, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{fs::File, path::Path, time::Duration};

fn scope(id: &str, sources: &[String]) -> Result<String> {
    let mut ids = sources.to_vec();
    ids.sort();
    ids.dedup();
    ensure!(
        uuid::Uuid::parse_str(id).is_ok()
            && (1..=16).contains(&ids.len())
            && ids.len() == sources.len(),
        "invalid team or source set"
    );
    Ok(format!(
        "project-{:x}",
        Sha256::digest(serde_json::to_vec(&(id, ids))?)
    ))
}

pub(crate) fn project_profile(
    workspace: &Path,
    id: &str,
    sources: &[String],
    principal: &str,
) -> Result<Value> {
    let grants: Vec<_> = sources
        .iter()
        .map(|s| json!({"source_id":s,"whole_source":true}))
        .collect();
    Ok(
        json!({"version":1,"workspace_id":"desktop","team_id":id,"scope_id":scope(id,sources)?,
        "principal_id":principal,"data_dir":workspace.canonicalize()?,"native_grants":grants,
        "allow_excerpts":true,"allow_sql":true,"allow_write":true,"allow_memory":true}),
    )
}

pub(super) fn check_scope(p: &Profile) -> Result<()> {
    let Some(id) = &p.team_id else {
        ensure!(
            !p.scope_id.starts_with("project-")
                || p.scope_id.len() != 72
                || !p.scope_id[8..].bytes().all(|b| b.is_ascii_hexdigit()),
            "team profile required"
        );
        return Ok(());
    };
    let sources: Vec<_> = p
        .native_grants
        .iter()
        .map(|g| g.source_id.clone())
        .collect();
    ensure!(
        p.workspace_id == "desktop"
            && p.scope_id == scope(id, &sources)?
            && !p.whole_workspace
            && p.allow_excerpts
            && p.native_grants.iter().all(|grant| grant.whole_source)
            && p.snapshot_sources.is_empty(),
        "invalid team scope"
    );
    let db = Connection::open_with_flags(
        p.data_dir.join("catalog.db"),
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    for source in sources {
        let ok:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM sources WHERE source_id=?1 AND enabled=1 AND kind IN ('filesystem','filesystem_file'))",[source],|r|r.get(0))?;
        ensure!(ok, "团队范围含已停用、已移除或分批来源，请检查项目。");
    }
    Ok(())
}

// Bound contention with the index writer. Identity, ACL, expected revision and
// idempotency are all checked again under the acquired lock by the caller.
pub(super) fn acquire(file: &File, p: &Profile) -> Result<()> {
    let retries = if p.team_id.is_some() { 12 } else { 0 };
    for attempt in 0..=retries {
        match file.try_lock() {
            Ok(()) => return Ok(()),
            Err(std::fs::TryLockError::WouldBlock) if attempt < retries => {
                std::thread::sleep(Duration::from_millis(5 + attempt * 3))
            }
            _ => return Err(Fault("workspace_busy").into()),
        }
    }
    unreachable!()
}

pub(super) fn append(
    tx: &rusqlite::Transaction<'_>,
    p: &Profile,
    object: &str,
    revision: i64,
    action: &str,
) -> Result<()> {
    tx.execute_batch("CREATE TABLE IF NOT EXISTS team_activity(
        workspace TEXT NOT NULL,scope TEXT NOT NULL,seq INTEGER NOT NULL,actor TEXT NOT NULL,
        object TEXT NOT NULL,revision INTEGER NOT NULL,action TEXT NOT NULL,created INTEGER NOT NULL,
        PRIMARY KEY(workspace,scope,seq), UNIQUE(workspace,scope,object,revision))")?;
    tx.execute(
        "INSERT INTO team_activity SELECT ?1,?2,COALESCE(MAX(seq),0)+1,?3,?4,?5,?6,unixepoch()
        FROM team_activity WHERE workspace=?1 AND scope=?2",
        params![
            p.workspace_id,
            p.scope_id,
            p.principal_id,
            object,
            revision,
            action
        ],
    )?;
    Ok(())
}

pub(super) fn changes(p: &Profile, a: &Value) -> Result<Value> {
    ensure!(
        p.team_id.is_some() && p.allow_excerpts,
        Fault("permission_denied")
    );
    let descending = a.get("before").is_some();
    ensure!(
        !(descending && a.get("after").is_some()),
        Fault("invalid_arguments")
    );
    let cursor = a
        .get(if descending { "before" } else { "after" })
        .map(|x| x.as_i64().ok_or(Fault("invalid_arguments")))
        .transpose()?
        .unwrap_or(0);
    let limit = a["limit"].as_i64().unwrap_or(15);
    let record = a["record_id"].as_str();
    ensure!(
        cursor >= 0 && (1..=30).contains(&limit) && record.is_none_or(crate::is_id),
        Fault("invalid_arguments")
    );
    let filter = record.map(|id| format!("record:{id}"));
    let mut rows = Vec::new();
    let mut next = cursor;
    let mut more = false;
    if let Some(db) = records::reader(p)?
        && db.table_exists(None, "team_activity")?
    {
        let (cmp, order) = if descending {
            ("<", "DESC")
        } else {
            (">", "ASC")
        };
        let mut q = db.prepare(&format!(
            "SELECT e.seq,e.actor,e.object,e.revision,e.action,e.created,r.body,r.evidence
            FROM team_activity e LEFT JOIN records r ON r.workspace=e.workspace AND r.scope=e.scope
            AND r.id=substr(e.object,8) AND substr(e.object,1,7)='record:' AND r.revision=e.revision
            WHERE e.workspace=?1 AND e.scope=?2 AND e.seq{cmp}?3 AND (?4 IS NULL OR e.object=?4)
            ORDER BY e.seq {order} LIMIT ?5"
        ))?;
        let mut iter = q.query(params![
            p.workspace_id,
            p.scope_id,
            if descending && cursor == 0 {
                i64::MAX
            } else {
                cursor
            },
            filter,
            limit + 1
        ])?;
        while let Some(row) = iter.next()? {
            if rows.len() == limit as usize {
                more = true;
                break;
            }
            next = row.get(0)?;
            let mut item = json!({"seq":next,"actor":row.get::<_,String>(1)?,"object_id":row.get::<_,String>(2)?,
                "file_version":row.get::<_,i64>(3)?,"action":row.get::<_,String>(4)?,"time":row.get::<_,i64>(5)?});
            if let Some(body) = row.get::<_, Option<String>>(6)? {
                item["excerpt"] = json!(body.chars().take(384).collect::<String>());
                item["evidence"] = serde_json::from_str(&row.get::<_, String>(7)?)?;
            }
            rows.push(item);
        }
    }
    let mut reply = json!({"project":p.team_id,"scope":p.scope_id,"changes":rows,"has_more":more});
    reply[if descending {
        "next_before"
    } else {
        "next_after"
    }] = json!(next);
    Ok(reply)
}
