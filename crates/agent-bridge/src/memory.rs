use crate::{Fault, Profile, is_id, records};
use anyhow::Result;
use rusqlite::{OptionalExtension, Row, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::fs::OpenOptions;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS memory_revisions (
    workspace TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
    author TEXT NOT NULL, visibility TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
    body TEXT, evidence TEXT NOT NULL, state TEXT NOT NULL, created INTEGER NOT NULL,
    expires INTEGER, supersedes TEXT,
    PRIMARY KEY(workspace, project, id, revision)
);
CREATE TABLE IF NOT EXISTS memory_heads (
    workspace TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
    PRIMARY KEY(workspace, project, id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(title, body, tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS memory_search_insert AFTER INSERT ON memory_heads BEGIN
    INSERT INTO memory_fts(rowid,title,body)
    SELECT rowid,title,body FROM memory_revisions
    WHERE workspace=new.workspace AND project=new.project AND id=new.id
          AND revision=new.revision AND state='active';
END;
CREATE TRIGGER IF NOT EXISTS memory_search_update AFTER UPDATE OF revision ON memory_heads BEGIN
    DELETE FROM memory_fts WHERE rowid IN (SELECT rowid FROM memory_revisions
        WHERE workspace=old.workspace AND project=old.project AND id=old.id AND revision=old.revision);
    INSERT INTO memory_fts(rowid,title,body)
    SELECT rowid,title,body FROM memory_revisions
    WHERE workspace=new.workspace AND project=new.project AND id=new.id
          AND revision=new.revision AND state='active';
END;";

const CURRENT: &str = "
FROM memory_heads h JOIN memory_revisions m USING(workspace,project,id,revision)
WHERE m.workspace=?1 AND m.project=?2 AND (m.author=?3 OR m.visibility='project')
  AND m.state='active' AND (m.expires IS NULL OR m.expires > unixepoch())";
const FIELDS: &str = "m.id,m.revision,m.visibility,m.kind,m.title,m.body,m.evidence,m.created,m.expires,m.supersedes,m.author";

const VECTOR_CACHE: &str = "
CREATE TABLE IF NOT EXISTS memory_vectors (
    workspace TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL,
    revision INTEGER NOT NULL, model TEXT NOT NULL, vector BLOB NOT NULL,
    PRIMARY KEY(workspace,project,id)
);
CREATE TRIGGER IF NOT EXISTS memory_vectors_update AFTER UPDATE OF revision ON memory_heads BEGIN
    DELETE FROM memory_vectors WHERE workspace=old.workspace AND project=old.project AND id=old.id;
END;";

pub(crate) fn vectors(p: &Profile, keys: &[(&str, i64)]) -> Result<Vec<Value>> {
    let Some(db) = reader(p)? else {
        return Ok(vec![Value::Null; keys.len()]);
    };
    let exists: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='memory_vectors')",
        [],
        |row| row.get(0),
    )?;
    if !exists {
        return Ok(vec![Value::Null; keys.len()]);
    }
    let mut query = db.prepare("SELECT model,vector FROM memory_vectors WHERE workspace=? AND project=? AND id=? AND revision=?")?;
    keys.iter()
        .map(|(id, revision)| {
            let cached = query
                .query_row(params![p.workspace_id, p.scope_id, id, revision], |row| {
                    Ok((row.get::<_, String>(0)?, row.get::<_, Vec<u8>>(1)?))
                })
                .optional()?;
            let Some((model, bytes)) = cached else {
                return Ok(Value::Null);
            };
            if bytes.is_empty() || bytes.len() > 4096 || bytes.len() % 4 != 0 {
                return Ok(Value::Null);
            }
            let values: Vec<_> = bytes
                .chunks_exact(4)
                .map(|chunk| f32::from_le_bytes(chunk.try_into().expect("four bytes")))
                .collect();
            Ok(json!({"model":model,"values":values}))
        })
        .collect()
}

pub(crate) fn cache_vectors(p: &Profile, keys: &[(&str, i64)], updated: &[Value]) -> Result<()> {
    if updated.iter().all(Value::is_null) {
        return Ok(());
    }
    let mut db = records::writer(p)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(VECTOR_CACHE)?;
    p.check_grant()?;
    let mut insert = tx.prepare(&format!(
        "INSERT OR REPLACE INTO memory_vectors(workspace,project,id,revision,model,vector)
         SELECT m.workspace,m.project,m.id,m.revision,?6,?7 {CURRENT} AND m.id=?4 AND m.revision=?5"
    ))?;
    for ((id, revision), item) in keys.iter().zip(updated) {
        let (Some(model), Some(values)) = (item["model"].as_str(), item["values"].as_array())
        else {
            continue;
        };
        if model.len() > 256 || !(1..=1024).contains(&values.len()) {
            continue;
        }
        let Some(bytes) = values
            .iter()
            .map(|value| {
                value
                    .as_f64()
                    .map(|value| value as f32)
                    .filter(|value| value.is_finite())
                    .map(f32::to_le_bytes)
            })
            .collect::<Option<Vec<_>>>()
        else {
            continue;
        };
        insert.execute(params![
            p.workspace_id,
            p.scope_id,
            p.principal_id,
            id,
            revision,
            model,
            bytes.concat()
        ])?;
    }
    drop(insert);
    tx.commit()?;
    Ok(())
}

pub(crate) fn describe_tables(catalog: &mut Value) {
    if let Some(graphs) = catalog["graphs"].as_array_mut() {
        graphs.push(json!({"name":"knowledge.memory_graph","node":"Object","key":"id:Utf8",
            "node_properties":["id:Utf8","kind:Utf8"],"edge":"Link(Object -> Object)",
            "edge_properties":["relation:Utf8","evidence:Utf8","method:Utf8","confidence:Float64"],
            "join":"Object.id = knowledge.memories.object_id or knowledge.current_objects.object_id",
            "relations":["CITES","SHARES_EVIDENCE"],"engine":"LadybugDB","scope":"authorized current memory and citations"}));
    }

    let Some(tables) = catalog["tables"].as_array_mut() else {
        return;
    };
    for (name, primary_key, columns) in [
        (
            "knowledge.memories",
            json!("object_id"),
            &[
                ("object_id", "Utf8"),
                ("file_version", "Int64"),
                ("title", "Utf8"),
                ("excerpt", "Utf8"),
                ("project_id", "Utf8"),
                ("memory_kind", "Utf8"),
                ("visibility", "Utf8"),
                ("expires_at", "Int64"),
                ("supersedes", "Utf8"),
            ][..],
        ),
        (
            "knowledge.memory_support",
            json!("memory_id"),
            &[
                ("memory_id", "Utf8"),
                ("memory_version", "Int64"),
                ("distinct_citations", "Int64"),
                ("reused_citations", "Int64"),
            ][..],
        ),
        (
            "knowledge.memory_evidence",
            Value::Null,
            &[
                ("memory_id", "Utf8"),
                ("memory_version", "Int64"),
                ("object_id", "Utf8"),
                ("file_version", "Int64"),
            ][..],
        ),
    ] {
        let columns: Vec<_> = columns
            .iter()
            .map(|(name, ty)| json!({"name":name,"type":ty,"nullable":true}))
            .collect();
        tables.push(json!({"name":name,"primary_key":primary_key,"columns":columns,"engine":"SQLite scoped view"}));
    }
}

#[derive(Debug)]
pub(crate) struct Memory {
    pub id: String,
    pub revision: i64,
    visibility: String,
    kind: String,
    title: String,
    body: String,
    pub evidence: Value,
    created: i64,
    expires: Option<i64>,
    supersedes: Option<String>,
    author: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Procedure {
    trigger: String,
    steps: Vec<String>,
    verify: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    verified_generation: Option<i64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    lookup_files: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    cues: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    evidence_roles: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    recovery_mode: Option<crate::claims::Direction>,
}

fn procedure(input: &Value) -> Result<String> {
    let item: Procedure =
        serde_json::from_value(input.clone()).map_err(|_| Fault("invalid_arguments"))?;
    let short = |value: &str, limit| !value.trim().is_empty() && value.len() <= limit;
    if !short(&item.trigger, 320)
        || !short(&item.verify, 420)
        || !(2..=6).contains(&item.steps.len())
        || !item.steps.iter().all(|step| short(step, 320))
        || item.verified_generation.is_some_and(|value| value < 1)
        || item.cues.len() > 6
        || item.evidence_roles.len() > 5
        || !item.cues.iter().chain(&item.evidence_roles).all(|cue| {
            short(cue, 80)
                && cue.chars().count() >= 2
                && cue
                    .chars()
                    .all(|c| c.is_alphanumeric() || " -_".contains(c))
        })
        || item.lookup_files.len() > 3
        || !item.lookup_files.iter().all(|name| {
            !name.is_empty() && name.len() <= 120 && !name.contains(['/', '\\', '\r', '\n'])
        })
    {
        return Err(Fault("invalid_arguments").into());
    }
    Ok(serde_json::to_string(&item)?)
}

pub(super) fn procedure_proposal(output: &str, evidence: &Value) -> Result<Value> {
    let draft: Value = serde_json::from_str(output).map_err(|_| Fault("invalid_model_output"))?;
    let title = draft["title"]
        .as_str()
        .filter(|s| !s.trim().is_empty() && s.len() <= 320)
        .ok_or(Fault("invalid_model_output"))?;
    let normalized = procedure(&draft["procedure"]).map_err(|_| Fault("invalid_model_output"))?;
    let references = evidence
        .as_array()
        .ok_or(Fault("invalid_engine_result"))?
        .iter()
        .map(|row| json!({"object_id":row["object_id"],"file_version":row["file_version"]}))
        .collect::<Vec<_>>();
    Ok(
        json!({"status":"proposal","model_route":"host","task":"procedure","memory_kind":"procedure",
        "title":title,"procedure":serde_json::from_str::<Value>(&normalized)?,"evidence":references}),
    )
}

pub(super) fn known_kind(kind: &str) -> bool {
    matches!(
        kind,
        "decision" | "handoff" | "verification" | "preference" | "summary" | "procedure"
    )
}

impl Memory {
    pub fn verified_generation(&self) -> Option<i64> {
        (self.kind == "procedure")
            .then(|| {
                serde_json::from_str::<Procedure>(&self.body)
                    .ok()?
                    .verified_generation
            })
            .flatten()
    }

    fn from_row(row: &Row<'_>) -> rusqlite::Result<Self> {
        let raw: String = row.get(6)?;
        let evidence = serde_json::from_str(&raw).map_err(|error| {
            rusqlite::Error::FromSqlConversionFailure(
                6,
                rusqlite::types::Type::Text,
                Box::new(error),
            )
        })?;
        Ok(Self {
            id: row.get(0)?,
            revision: row.get(1)?,
            visibility: row.get(2)?,
            kind: row.get(3)?,
            title: row.get(4)?,
            body: row.get(5)?,
            evidence,
            created: row.get(7)?,
            expires: row.get(8)?,
            supersedes: row.get(9)?,
            author: row.get(10)?,
        })
    }

    pub fn render(&self, p: &Profile, full: bool) -> Value {
        let mut result = json!({
            "object_id":format!("memory:{}", self.id), "file_version":self.revision, "kind":"memory",
            "memory_kind":self.kind, "project_id":p.scope_id, "visibility":self.visibility,
            "created_at":self.created, "expires_at":self.expires,
        });
        if p.allow_excerpts {
            result["title"] = json!(self.title);
            if self.kind == "procedure"
                && let Ok(procedure) = serde_json::from_str::<Procedure>(&self.body)
            {
                result["procedure"] = json!(procedure);
            }
            if p.principal_id == self.author {
                result["supersedes"] = json!(self.supersedes);
            }
            result["evidence"] = self.evidence.clone();
            if full {
                result["text"] = json!(self.body);
            } else {
                result["excerpt"] = json!(self.body.chars().take(512).collect::<String>());
            }
        }
        result
    }
}

fn reader(p: &Profile) -> Result<Option<rusqlite::Connection>> {
    let Some(db) = records::reader(p)? else {
        return Ok(None);
    };
    let exists: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_heads')",
        [],
        |r| r.get(0),
    )?;
    Ok(exists.then_some(db))
}

pub(crate) fn candidates(p: &Profile, query: &str, kind: Option<&str>) -> Result<Vec<Memory>> {
    let Some(db) = reader(p)? else {
        return Ok(Vec::new());
    };
    let full_text = query
        .split_whitespace()
        .take(16)
        .map(|term| format!("\"{}\"", term.replace('"', "\"\"")))
        .collect::<Vec<_>>()
        .join(" AND ");
    let mut stmt = db.prepare(&format!(
        "SELECT {FIELDS} {CURRENT}
         AND (?4='' OR instr(lower(m.title),lower(?4))>0 OR instr(lower(m.body),lower(?4))>0
              OR (?5<>'' AND m.rowid IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?5)))
         AND (?6 IS NULL OR m.kind=?6)
         ORDER BY m.created DESC,m.id LIMIT 101"
    ))?;
    let rows = stmt.query_map(
        params![
            p.workspace_id,
            p.scope_id,
            p.principal_id,
            query,
            full_text,
            kind
        ],
        Memory::from_row,
    )?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

pub(crate) fn current(p: &Profile, id: &str) -> Result<Memory> {
    demand(p, id)?;
    let db = reader(p)?.ok_or(Fault("evidence_unavailable"))?;
    db.query_row(
        &format!("SELECT {FIELDS} {CURRENT} AND m.id=?4"),
        params![p.workspace_id, p.scope_id, p.principal_id, id],
        Memory::from_row,
    )
    .optional()?
    .ok_or_else(|| Fault("evidence_unavailable").into())
}

fn demand(p: &Profile, id: &str) -> Result<()> {
    if !p.allow_memory || !is_id(id) {
        return Err(Fault("permission_denied").into());
    }
    Ok(())
}

pub(crate) fn history(p: &Profile, id: &str) -> Result<Value> {
    demand(p, id)?;
    let db = reader(p)?.ok_or(Fault("evidence_unavailable"))?;
    let mut stmt = db.prepare(
        "SELECT m.revision,m.state,m.created,m.visibility,m.kind,m.body,
                current.state IN ('active','superseded') AND (current.expires IS NULL OR current.expires>unixepoch())
         FROM memory_revisions m JOIN memory_heads h USING(workspace,project,id)
         JOIN memory_revisions current ON (current.workspace,current.project,current.id,current.revision)
              =(h.workspace,h.project,h.id,h.revision)
         WHERE (m.workspace,m.project,m.id,m.author)=(?1,?2,?3,?4)
         ORDER BY m.revision DESC LIMIT 101",
    )?;
    let rows = stmt.query_map(
        params![p.workspace_id, p.scope_id, id, p.principal_id],
        |r| {
            let mut item = json!({"revision":r.get::<_,i64>(0)?,"state":r.get::<_,String>(1)?,
                "created_at":r.get::<_,i64>(2)?,"visibility":r.get::<_,String>(3)?});
            if p.allow_excerpts
                && id.starts_with("capture-")
                && r.get::<_, String>(4)? == "preference"
                && r.get::<_, bool>(6)?
                && let Some(body) = r.get::<_, Option<String>>(5)?
            {
                item["excerpt"] = json!(&body[..body.floor_char_boundary(360.min(body.len()))]);
            }
            Ok(item)
        },
    )?;
    let mut rows = rows.collect::<rusqlite::Result<Vec<_>>>()?;
    if rows.is_empty() {
        return Err(Fault("evidence_unavailable").into());
    }
    let truncated = rows.len() > 100;
    rows.truncate(100);
    Ok(json!({"object_id":format!("memory:{id}"),"revisions":rows,"truncated":truncated}))
}

pub(crate) fn write(p: &Profile, args: &Value) -> Result<Value> {
    write_impl(p, args, None)
}

pub(crate) fn write_capture(p: &Profile, args: &Value) -> Result<Value> {
    let change = args
        .get("_capture_preference")
        .map(|value| serde_json::from_value(value.clone()))
        .transpose()?;
    write_impl(p, args, change.as_ref())
}

fn write_impl(
    p: &Profile,
    args: &Value,
    captured: Option<&crate::capture::PreferenceChange>,
) -> Result<Value> {
    let id = args["record_id"].as_str().unwrap_or_default();
    demand(p, id)?;
    let key = args["idempotency_key"]
        .as_str()
        .filter(|key| is_id(key))
        .ok_or(Fault("invalid_arguments"))?;
    let expected = args["expected_revision"]
        .as_i64()
        .filter(|v| (0..i64::MAX - 1).contains(v))
        .ok_or(Fault("invalid_arguments"))?;
    let put = match args["kind"].as_str() {
        Some("memory.put") => true,
        Some("memory.retract") if expected > 0 => false,
        _ => return Err(Fault("invalid_arguments").into()),
    };
    let mut visibility = args["visibility"].as_str().unwrap_or("private");
    let mut kind = args["memory_kind"].as_str().unwrap_or("handoff");
    let title = args["title"].as_str().unwrap_or_default();
    let structured = if put && kind == "procedure" {
        if args.get("text").is_some() || args["evidence"].as_array().is_none_or(Vec::is_empty) {
            return Err(Fault("invalid_arguments").into());
        }
        Some(procedure(&args["procedure"])?)
    } else {
        if args.get("procedure").is_some() {
            return Err(Fault("invalid_arguments").into());
        }
        None
    };
    let body = structured.as_deref().or_else(|| args["text"].as_str());
    let expires = args["expires_at"].as_i64();
    let supersedes = args["supersedes"].as_str();
    let target = args["supersedes_revision"].as_i64();
    if put {
        if !matches!(visibility, "private" | "project")
            || !known_kind(kind)
            || title.trim().is_empty()
            || title.len() > 320
            || !body.is_some_and(|text| !text.trim().is_empty() && text.len() <= 8192)
            || (visibility == "project" && args["evidence"].as_array().is_none_or(|r| r.is_empty()))
            || supersedes.is_some() != target.is_some()
            || supersedes.is_some_and(|other| other == id || !is_id(other) || expected != 0)
            || target.is_some_and(|rev| !(1..i64::MAX - 1).contains(&rev))
        {
            return Err(Fault("invalid_arguments").into());
        }
    } else if [
        "text",
        "title",
        "visibility",
        "memory_kind",
        "evidence",
        "expires_at",
        "supersedes",
        "supersedes_revision",
    ]
    .iter()
    .any(|field| args.get(field).is_some())
    {
        return Err(Fault("invalid_arguments").into());
    }
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(p.data_dir.join("writer.lock"))?;
    crate::team::acquire(&lock, p)?;
    let mut db = records::writer(p)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(records::SCHEMA)?;
    tx.execute_batch(SCHEMA)?;
    p.check_grant()?;
    if let Some(receipt) = records::prior(&tx, p, args)? {
        return Ok(receipt);
    }
    let resolved;
    let (id, expected, retire) = if let Some(change) = captured {
        tx.execute_batch(preference_capture::SCHEMA)?;
        match preference_capture::decide(&tx, p, change, id)? {
            preference_capture::Action::Write {
                id,
                expected,
                retire,
            } => {
                resolved = id;
                (resolved.as_str(), expected, retire)
            }
            action => {
                let status = match action {
                    preference_capture::Action::Unchanged => "unchanged",
                    _ => "ambiguous_preference",
                };
                let receipt = receipt(&tx, p, args, key, json!({"status":status}))?;
                tx.commit()?;
                return Ok(receipt);
            }
        }
    } else {
        (id, expected, None)
    };
    let supersedes = retire.as_ref().map(|(old, _)| old.as_str()).or(supersedes);
    let target = retire.as_ref().map(|(_, revision)| *revision).or(target);
    if let Some(expiry) = expires {
        let now: i64 = tx.query_row("SELECT unixepoch()", [], |r| r.get(0))?;
        if expiry <= now {
            return Err(Fault("invalid_arguments").into());
        }
    }
    let head: Option<(i64, String, String, String, String)> = tx
        .query_row(
            "SELECT revision,author,state,visibility,kind FROM memory_heads JOIN memory_revisions
        USING(workspace,project,id,revision) WHERE workspace=?1 AND project=?2 AND id=?3",
            params![p.workspace_id, p.scope_id, id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
        )
        .optional()?;
    match &head {
        None if expected == 0 => (),
        Some((rev, owner, state, _, _))
            if *rev == expected && owner == &p.principal_id && state == "active" => {}
        _ => return Err(Fault("conflict").into()),
    }
    if !put {
        let (_, _, _, previous_visibility, previous_kind) =
            head.as_ref().ok_or(Fault("conflict"))?;
        visibility = previous_visibility;
        kind = previous_kind;
    }
    let receipts = args
        .get("evidence")
        .cloned()
        .unwrap_or(json!([]))
        .to_string();
    tx.execute(
        "INSERT INTO memory_revisions VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,unixepoch(),?12,?13)",
        params![p.workspace_id,p.scope_id,id,expected+1,p.principal_id,visibility,kind,title,
            body,receipts,if put {"active"} else {"withdrawn"},expires,supersedes],
    )?;
    tx.execute(
        "INSERT INTO memory_heads VALUES(?1,?2,?3,?4)
         ON CONFLICT(workspace,project,id) DO UPDATE SET revision=excluded.revision",
        params![p.workspace_id, p.scope_id, id, expected + 1],
    )?;
    if let (Some(old), Some(rev)) = (supersedes, target) {
        let changed = tx.execute(
            "INSERT INTO memory_revisions
             SELECT workspace,project,id,revision+1,author,visibility,kind,'',NULL,'[]','superseded',unixepoch(),NULL,NULL
             FROM memory_heads JOIN memory_revisions USING(workspace,project,id,revision)
             WHERE workspace=?1 AND project=?2 AND id=?3 AND revision=?4 AND author=?5 AND state='active'",
            params![p.workspace_id,p.scope_id,old,rev,p.principal_id],
        )?;
        if changed != 1 {
            return Err(Fault("conflict").into());
        }
        tx.execute(
            "UPDATE memory_heads SET revision=?4 WHERE workspace=?1 AND project=?2 AND id=?3",
            params![p.workspace_id, p.scope_id, old, rev + 1],
        )?;
    }
    if p.team_id.is_some() {
        let was_shared = head.as_ref().is_some_and(|row| row.3 == "project");
        if visibility == "project" && put {
            crate::team::append(&tx, p, &format!("memory:{id}"), expected + 1, "shared")?;
        } else if was_shared {
            crate::team::append(&tx, p, &format!("memory:{id}"), expected + 1, "unshared")?;
        }
        if let (Some(old), Some(rev)) = (supersedes, target) {
            let was_project:bool=tx.query_row("SELECT visibility='project' FROM memory_revisions WHERE workspace=?1 AND project=?2 AND id=?3 AND revision=?4",
                params![p.workspace_id,p.scope_id,old,rev],|row|row.get(0))?;
            if was_project {
                crate::team::append(&tx, p, &format!("memory:{old}"), rev + 1, "superseded")?;
            }
        }
    }
    if let Some(change) = captured {
        preference_capture::remember(&tx, p, change, id)?;
    }
    let receipt = receipt(
        &tx,
        p,
        args,
        key,
        json!({"status":"published","object_id":format!("memory:{id}"),"revision":expected+1}),
    )?;
    tx.commit()?;
    drop(db);
    drop(lock);
    // A failed derived index can be reconstructed on the next authorized request.
    let _ = topics::maintain(p);
    Ok(receipt)
}

fn receipt(
    tx: &rusqlite::Transaction<'_>,
    p: &Profile,
    args: &Value,
    key: &str,
    mut receipt: Value,
) -> Result<Value> {
    let job = uuid::Uuid::new_v4().to_string();
    receipt["job_id"] = json!(job);
    tx.execute(
        "INSERT INTO receipts VALUES(?1,?2,?3,?4,?5,?6,?7)",
        params![
            p.workspace_id,
            records::receipt_owner(p),
            key,
            p.scope_id,
            records::digest(p, args)?,
            job,
            receipt.to_string()
        ],
    )?;
    Ok(receipt)
}
pub mod curation;
mod preference_capture;
mod semantic_batch;
pub(crate) mod topics;
