//! Small text snapshots from an explicitly registered device. The host stores
//! relative names as data, never as write destinations on its filesystem.
use crate::{Fault, Profile, is_id, records};
use anyhow::{Context, Result};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::OpenOptions,
    time::{SystemTime, UNIX_EPOCH},
};

pub(crate) const MAX_BINARY: usize = 32 * 1024 * 1024;
pub(crate) const CHUNK: usize = 16 * 1024;
pub(crate) fn binary_ext(path: &str) -> Option<&'static str> {
    match std::path::Path::new(path)
        .extension()?
        .to_str()?
        .to_ascii_lowercase()
        .as_str()
    {
        "pdf" => Some("pdf"),
        "docx" => Some("docx"),
        "pptx" => Some("pptx"),
        _ => None,
    }
}

const SCHEMA:&str="
CREATE TABLE IF NOT EXISTS snapshot_chunks(workspace TEXT,scope TEXT,source TEXT,owner TEXT,upload TEXT,
 offset INTEGER,total INTEGER,digest TEXT,received INTEGER,body BLOB,
 PRIMARY KEY(workspace,scope,source,owner,upload,offset));
CREATE TABLE IF NOT EXISTS snapshot_index_queue(workspace TEXT,scope TEXT,source TEXT,job TEXT NOT NULL,PRIMARY KEY(workspace,scope,source));
CREATE TABLE IF NOT EXISTS snapshot_sources(workspace TEXT,scope TEXT,source_id TEXT,owner TEXT NOT NULL,revision INTEGER NOT NULL,
 PRIMARY KEY(workspace,scope,source_id));
CREATE TABLE IF NOT EXISTS snapshot_files(workspace TEXT,scope TEXT,source_id TEXT,path TEXT,object_id TEXT NOT NULL,
 revision INTEGER NOT NULL,body TEXT,digest TEXT,device TEXT NOT NULL,received_at INTEGER NOT NULL,
 PRIMARY KEY(workspace,scope,source_id,path),UNIQUE(workspace,scope,object_id));";
pub(crate) fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
pub(crate) fn valid_path(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= 512
        && !path.contains(['\\', ':'])
        && !path.chars().any(char::is_control)
        && path
            .split('/')
            .all(|part| !part.is_empty() && !part.starts_with('.') && !part.ends_with(['.', ' ']))
}
fn reader(p: &Profile) -> Result<Option<Connection>> {
    if p.snapshot_sources.is_empty() {
        return Ok(None);
    }
    let Some(c) = records::reader(p)? else {
        return Ok(None);
    };
    let ready: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_files')",
        [],
        |r| r.get(0),
    )?;
    Ok(ready.then_some(c))
}
fn item(row: &rusqlite::Row<'_>, p: &Profile, full: bool) -> rusqlite::Result<Value> {
    let (id, source, rev, device, hash, ts): (String, String, i64, String, String, i64) = (
        row.get(0)?,
        row.get(1)?,
        row.get(2)?,
        row.get(3)?,
        row.get(4)?,
        row.get(5)?,
    );
    if let rusqlite::types::ValueRef::Blob(body) = row.get_ref(6)? {
        let mut value = json!({"kind":"source_snapshot_binary","object_id":format!("snapshot:{id}"),
            "source_id":source,"file_version":rev,"source_device":device,"sha256":hash,"received_at":ts,
            "verification":"received_snapshot","size_bytes":body.len()});
        if p.allow_excerpts {
            value["relative_path"] = json!(row.get::<_, String>(7)?);
        }
        return Ok(value);
    }
    let body: String = row.get(6)?;
    let mut v = json!({"kind":"source_snapshot","object_id":format!("snapshot:{id}"),"source_id":source,"file_version":rev,"source_device":device,
        "sha256":hash,"received_at":ts,"verification":"received_snapshot","start_line":1,"end_line":body.lines().count().max(1)});
    if p.allow_excerpts {
        v["relative_path"] = json!(row.get::<_, String>(7)?);
        v["excerpt"] = json!(body.chars().take(512).collect::<String>());
        if full {
            v["text"] = json!(body);
        }
    }
    Ok(v)
}
const FIELDS: &str =
    "SELECT object_id,source_id,revision,device,digest,received_at,body,path FROM snapshot_files";
pub(crate) fn search(p: &Profile, q: &str, limit: usize) -> Result<Vec<Value>> {
    let Some(c) = reader(p)? else {
        return Ok(vec![]);
    };
    let mut rows = Vec::new();
    let mut stmt = c.prepare(&format!(
        "{FIELDS} WHERE workspace=?1 AND scope=?2 AND source_id=?3 AND body IS NOT NULL AND
        ((typeof(body)='text' AND instr(lower(body),lower(?4))>0) OR instr(lower(path),lower(?4))>0) ORDER BY path LIMIT ?5"
    ))?;
    for source in &p.snapshot_sources {
        let remaining = limit - rows.len();
        if remaining == 0 {
            break;
        }
        for r in stmt.query_map(
            params![
                p.workspace_id,
                p.scope_id,
                source,
                q,
                i64::try_from(remaining)?
            ],
            |r| item(r, p, false),
        )? {
            rows.push(r?);
        }
    }
    Ok(rows)
}
pub(crate) fn evidence(p: &Profile, id: &str, version: i64) -> Result<Value> {
    let c = reader(p)?.ok_or(Fault("evidence_unavailable"))?;
    // Filter the source before projecting the payload.
    let source:Option<String>=c.query_row("SELECT source_id FROM snapshot_files WHERE workspace=?1 AND scope=?2 AND object_id=?3 AND body IS NOT NULL",
        params![p.workspace_id,p.scope_id,id],|r|r.get(0)).optional()?;
    if !source.is_some_and(|s| p.snapshot_sources.contains(&s)) {
        return Err(Fault("evidence_unavailable").into());
    }
    let v = c
        .query_row(
            &format!(
                "{FIELDS} WHERE workspace=?1 AND scope=?2 AND object_id=?3 AND body IS NOT NULL"
            ),
            params![p.workspace_id, p.scope_id, id],
            |r| item(r, p, true),
        )
        .optional()?
        .ok_or(Fault("evidence_unavailable"))?;
    if v["file_version"] != version {
        return Err(Fault("stale_evidence").into());
    }
    Ok(v)
}
fn allowed(p: &Profile, source: &str) -> Result<()> {
    if !p.allow_write || !p.snapshot_sources.iter().any(|id| id == source) {
        return Err(Fault("permission_denied").into());
    }
    p.check_grant()?;
    if let Some(peer) = &p.peer {
        peer.check_source(p, source)?;
    }
    Ok(())
}

fn digest_arg(value: &Value) -> Option<&str> {
    value.as_str().filter(|s| {
        s.len() == 64
            && s.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

pub(crate) fn chunk(p: &Profile, a: &Value) -> Result<Value> {
    let source = a["source_id"].as_str().unwrap_or("");
    allowed(p, source)?;
    let owner = records::receipt_owner(p);
    let upload = a["upload"]
        .as_str()
        .filter(|id| is_id(id))
        .ok_or(Fault("invalid_arguments"))?;
    let sha = digest_arg(&a["sha256"]).ok_or(Fault("invalid_arguments"))?;
    let total = a["total"]
        .as_u64()
        .filter(|n| (1..=MAX_BINARY as u64).contains(n))
        .ok_or(Fault("invalid_arguments"))?;
    let offset = a["offset"]
        .as_u64()
        .filter(|n| *n < total && n.is_multiple_of(CHUNK as u64))
        .ok_or(Fault("invalid_arguments"))?;
    let bytes = STANDARD
        .decode(
            a["data"]
                .as_str()
                .filter(|s| s.len() <= CHUNK.div_ceil(3) * 4)
                .ok_or(Fault("invalid_arguments"))?,
        )
        .map_err(|_| Fault("invalid_arguments"))?;
    if bytes.len() as u64 != (total - offset).min(CHUNK as u64) {
        return Err(Fault("invalid_arguments").into());
    }
    let now = i64::try_from(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())?;
    let mut db = records::writer(p)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(SCHEMA)?;
    allowed(p, source)?;
    let keys = params![p.workspace_id, p.scope_id, source, owner, upload];
    let current: Option<(i64,i64,String)> = tx.query_row(
        "SELECT offset+length(body),total,digest FROM snapshot_chunks
         WHERE workspace=?1 AND scope=?2 AND source=?3 AND owner=?4 AND upload=?5 ORDER BY offset DESC LIMIT 1",
        keys, |r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?;
    let (next, prior_size, prior_sha) = current.unwrap_or((0, total as i64, sha.to_owned()));
    if prior_size != total as i64 || prior_sha != sha || offset as i64 > next {
        return Err(Fault("conflict").into());
    }
    let next = if (offset as i64) < next {
        let prior: Vec<u8> = tx.query_row(
            "SELECT body FROM snapshot_chunks WHERE workspace=?1 AND scope=?2 AND source=?3 AND owner=?4 AND upload=?5 AND offset=?6",
            params![p.workspace_id,p.scope_id,source,owner,upload,offset as i64],|r|r.get(0))?;
        if prior != bytes {
            return Err(Fault("conflict").into());
        }
        next
    } else {
        // Active uploads are capped separately from the published source bodies.
        let allocated: i64 = tx.query_row(
            "SELECT coalesce(sum(length(body)),0) FROM snapshot_chunks WHERE workspace=?1",
            [&p.workspace_id],
            |r| r.get(0),
        )?;
        if allocated + bytes.len() as i64 > 128 * 1024 * 1024 {
            tx.execute(
                "DELETE FROM snapshot_chunks WHERE workspace=?1 AND (scope,source,owner,upload) IN
                (SELECT scope,source,owner,upload FROM snapshot_chunks WHERE workspace=?1
                 GROUP BY scope,source,owner,upload HAVING max(received)<?2)",
                params![p.workspace_id, now - 86_400],
            )?;
            let remaining: i64 = tx.query_row(
                "SELECT coalesce(sum(length(body)),0) FROM snapshot_chunks WHERE workspace=?1",
                [&p.workspace_id],
                |r| r.get(0),
            )?;
            if remaining + bytes.len() as i64 > 128 * 1024 * 1024 {
                return Err(Fault("source_too_large").into());
            }
        }
        tx.execute(
            "INSERT INTO snapshot_chunks VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)",
            params![
                p.workspace_id,
                p.scope_id,
                source,
                owner,
                upload,
                offset as i64,
                total as i64,
                sha,
                now,
                bytes
            ],
        )?;
        next + bytes.len() as i64
    };
    tx.commit()?;
    Ok(
        json!({"next_offset":next,"total":total,"status":if next==total as i64 {"ready"} else {"staged"}}),
    )
}

fn finish_binary(
    tx: &rusqlite::Transaction<'_>,
    p: &Profile,
    source: &str,
    owner: &str,
    entry: &Value,
) -> Result<Vec<u8>> {
    let upload = entry["upload"].as_str().context("missing upload ID")?;
    let mut select = tx.prepare(
        "SELECT offset,total,digest,body FROM snapshot_chunks
        WHERE workspace=?1 AND scope=?2 AND source=?3 AND owner=?4 AND upload=?5 ORDER BY offset",
    )?;
    let mut rows = select.query(params![p.workspace_id, p.scope_id, source, owner, upload])?;
    let mut bytes = Vec::new();
    let mut total = 0;
    while let Some(row) = rows.next()? {
        if row.get::<_, i64>(0)? != bytes.len() as i64
            || entry["sha256"] != row.get_ref(2)?.as_str()?
        {
            return Err(Fault("conflict").into());
        }
        total = row.get::<_, i64>(1)?;
        bytes.extend_from_slice(row.get_ref(3)?.as_blob()?);
    }
    if bytes.len() as i64 != total || bytes.is_empty() || entry["sha256"] != hash(&bytes) {
        return Err(Fault("incomplete_upload").into());
    }
    let ext = binary_ext(entry["path"].as_str().unwrap_or_default());
    let valid = match ext {
        Some("pdf") => bytes.starts_with(b"%PDF-"),
        Some("docx" | "pptx") => bytes.starts_with(b"PK\x03\x04"),
        _ => false,
    };
    if !valid {
        return Err(Fault("invalid_arguments").into());
    }
    tx.execute("DELETE FROM snapshot_chunks WHERE workspace=?1 AND scope=?2 AND source=?3 AND owner=?4 AND upload=?5",
        params![p.workspace_id,p.scope_id,source,owner,upload])?;
    Ok(bytes)
}

pub(crate) fn publish(p: &Profile, a: &Value) -> Result<Value> {
    let source = a["source_id"].as_str().unwrap_or("");
    allowed(p, source)?;
    let owner = records::receipt_owner(p);
    let key = a["idempotency_key"]
        .as_str()
        .filter(|s| is_id(s))
        .ok_or(Fault("invalid_arguments"))?;
    let expected = a["expected_revision"]
        .as_i64()
        .filter(|n| (0..i64::MAX).contains(n))
        .ok_or(Fault("invalid_arguments"))?;
    let entries = a["entries"]
        .as_array()
        .filter(|v| (1..=8).contains(&v.len()))
        .ok_or(Fault("invalid_arguments"))?;
    let mut paths = HashSet::new();
    let mut total = 0;
    for e in entries {
        let op = e["op"].as_str().unwrap_or("");
        let path = e["path"]
            .as_str()
            .filter(|p| valid_path(p))
            .ok_or(Fault("invalid_arguments"))?;
        if !paths.insert(path.to_lowercase()) {
            return Err(Fault("invalid_arguments").into());
        }
        let fields = e.as_object().ok_or(Fault("invalid_arguments"))?.len();
        match op {
            "delete" if fields == 2 => {}
            "binary"
                if fields == 4
                    && binary_ext(path).is_some()
                    && digest_arg(&e["sha256"]).is_some()
                    && e["upload"].as_str().is_some_and(is_id) => {}
            "put" if fields == 4 => {
                let text = e["text"]
                    .as_str()
                    .filter(|s| !s.contains('\0'))
                    .ok_or(Fault("invalid_arguments"))?;
                total += text.len();
                if total > 24 * 1024 || e["sha256"] != hash(text.as_bytes()) {
                    return Err(Fault("invalid_arguments").into());
                }
            }
            _ => return Err(Fault("invalid_arguments").into()),
        }
    }
    let mut payload = json!(["source.delta", p.scope_id, source, expected, entries]);
    payload.sort_all_objects();
    let digest = hash(&serde_json::to_vec(&payload)?);
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(p.data_dir.join("writer.lock"))?;
    lock.try_lock().map_err(|_| Fault("workspace_busy"))?;
    let mut c = records::writer(p)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(records::SCHEMA)?;
    tx.execute_batch(SCHEMA)?;
    p.check_grant()?;
    if let Some(peer) = &p.peer {
        peer.check_source(p, source)?;
    }
    let prior: Option<(String, String)> = tx
        .query_row(
            "SELECT digest,receipt FROM receipts WHERE workspace=?1 AND principal=?2 AND key=?3",
            params![p.workspace_id, owner, key],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    if let Some((old, body)) = prior {
        if old != digest {
            return Err(Fault("conflict").into());
        }
        for entry in entries.iter().filter(|entry| entry["op"] == "binary") {
            tx.execute(
                "DELETE FROM snapshot_chunks WHERE workspace=?1 AND scope=?2 AND source=?3
                AND owner=?4 AND upload=?5 AND digest=?6",
                params![
                    p.workspace_id,
                    p.scope_id,
                    source,
                    owner,
                    entry["upload"].as_str(),
                    entry["sha256"].as_str()
                ],
            )?;
        }
        tx.commit()?;
        return Ok(serde_json::from_str(&body)?);
    }
    let pending:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM snapshot_index_queue WHERE workspace=?1 AND scope=?2 AND source=?3)",params![p.workspace_id,p.scope_id,source],|r|r.get(0))?;
    if pending {
        return Err(Fault("previous_index_pending").into());
    }
    tx.execute(
        "INSERT OR IGNORE INTO snapshot_sources VALUES(?1,?2,?3,?4,0)",
        params![p.workspace_id, p.scope_id, source, owner],
    )?;
    if tx.execute("UPDATE snapshot_sources SET revision=revision+1 WHERE workspace=?1 AND scope=?2 AND source_id=?3 AND owner=?4 AND revision=?5",
        params![p.workspace_id,p.scope_id,source,owner,expected])?!=1 {return Err(Fault("conflict").into());}
    let now = i64::try_from(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())?;
    let device = p
        .peer
        .as_ref()
        .map_or(p.principal_id.as_str(), |peer| &peer.device);
    let mut objects = Vec::new();
    for e in entries {
        let path = e["path"].as_str().unwrap();
        let id = hash(&serde_json::to_vec(&json!([
            p.workspace_id,
            p.scope_id,
            source,
            path
        ]))?);
        let rev = expected + 1;
        if e["op"] == "delete" {
            let deleted=tx.execute("UPDATE snapshot_files SET body=NULL,digest=NULL,revision=?4,received_at=?5 WHERE workspace=?1 AND scope=?2 AND object_id=?3 AND body IS NOT NULL",
                params![p.workspace_id,p.scope_id,id,rev,now])?;
            if deleted != 1 {
                return Err(Fault("conflict").into());
            }
        } else {
            let body = if e["op"] == "binary" {
                rusqlite::types::Value::Blob(finish_binary(&tx, p, source, &owner, e)?)
            } else {
                rusqlite::types::Value::Text(e["text"].as_str().unwrap().into())
            };
            tx.execute("INSERT INTO snapshot_files VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)
                ON CONFLICT(workspace,scope,source_id,path) DO UPDATE SET revision=excluded.revision,body=excluded.body,digest=excluded.digest,received_at=excluded.received_at",
                params![p.workspace_id,p.scope_id,source,path,id,rev,body,e["sha256"].as_str(),device,now])?;
        }
        objects.push(json!({"object_id":format!("snapshot:{id}"),"file_version":rev,"op":e["op"]}));
    }
    let job = uuid::Uuid::new_v4().to_string();
    let (count,size,blob):(i64,i64,i64)=tx.query_row("SELECT COUNT(*),
        COALESCE(SUM(CASE WHEN typeof(body)='text' THEN length(CAST(body AS BLOB)) ELSE 0 END),0),
        COALESCE(SUM(CASE WHEN typeof(body)='blob' THEN length(body) ELSE 0 END),0) FROM snapshot_files WHERE workspace=?1 AND scope=?2 AND source_id=?3 AND body IS NOT NULL",params![p.workspace_id,p.scope_id,source],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?;
    if count > 2000 || size > 8 * 1024 * 1024 || blob > 128 * 1024 * 1024 {
        return Err(Fault("source_too_large").into());
    }
    let native = p.snapshot_index_root.is_some();
    if native {
        tx.execute(
            "INSERT INTO snapshot_index_queue VALUES(?1,?2,?3,?4)",
            params![p.workspace_id, p.scope_id, source, job],
        )?;
    }
    let receipt = json!({"status":if native {"pending_index"}else{"published"},"index_status":if native {"pending"}else{"snapshot_only"},"verification":"received_snapshot","retryable":native,"job_id":job,"source_id":source,"revision":expected+1,"objects":objects});
    tx.execute(
        "INSERT INTO receipts VALUES(?1,?2,?3,?4,?5,?6,?7)",
        params![
            p.workspace_id,
            owner,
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
