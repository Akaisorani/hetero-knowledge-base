//! Receiver-side transactions. Data from other machines is never executed as SQL.
use anyhow::{Result, bail, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use rusqlite::{Connection, OpenFlags, params};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    path::{Path, PathBuf},
    time::Duration,
};

const BLOCK: usize = 384 * 1024;

/// Only stable codes cross the worker boundary. Never echo paths, JSON or SQL.
pub(super) fn diagnostic(error: &anyhow::Error) -> &'static str {
    use rusqlite::ErrorCode;
    if let Some(e) = error.downcast_ref::<rusqlite::Error>() {
        return match e.sqlite_error_code() {
            Some(ErrorCode::DiskFull) => "disk_full",
            Some(ErrorCode::DatabaseBusy | ErrorCode::DatabaseLocked) => "busy",
            Some(ErrorCode::ReadOnly | ErrorCode::CannotOpen | ErrorCode::PermissionDenied) => {
                "access"
            }
            Some(ErrorCode::DatabaseCorrupt) => "corrupt",
            _ => "database",
        };
    }
    match error.to_string().as_str() {
        "invalid block" | "changed while syncing" => "checksum",
        "invalid offset" | "discontinuous offset" | "invalid partial packet" => "offset",
        "invalid manifest" | "oversize manifest" | "incomplete publication" => "manifest",
        "invalid vector" | "wrong embedding dimension" | "wrong model" => "vector",
        "missing references"
        | "invalid reference"
        | "invalid symbol"
        | "invalid size"
        | "bad links"
        | "bad edge"
        | "invalid visual"
        | "oversize image metadata"
        | "invalid timestamp"
        | "invalid transcript" => "metadata",
        _ => "rejected",
    }
}
#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Action {
    Stage {
        rows: Vec<(String, String)>,
        first: bool,
    },
    Receive {
        files: Vec<(String, i64)>,
        packets: Vec<Packet>,
    },
    Commit(String),
}
#[derive(Deserialize)]
pub(super) struct Packet {
    data: String,
    sha: String,
    size: usize,
    check: String,
    end: bool,
}
pub(super) struct Writer(PathBuf, Connection);
fn open(path: &Path) -> Result<Connection> {
    ensure!(path.is_absolute(), "local path required");
    let db = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    db.busy_timeout(Duration::from_secs(10))?;
    db.execute_batch("PRAGMA cache_size=-98304; PRAGMA wal_autocheckpoint=16384;")?;
    Ok(db)
}
fn id(s: &str) -> bool {
    (1..=160).contains(&s.chars().count())
        && s.chars()
            .all(|c| c == '_' || c == '-' || c.is_alphanumeric())
}
fn hash(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}
fn stage(db: &Connection, rows: Vec<(String, String)>, first: bool) -> Result<Value> {
    ensure!(rows.len() <= 4096, "oversize manifest");
    if first {
        db.execute("DELETE FROM pending", [])?;
    }
    let mut missing = vec![];
    let mut add = db.prepare("INSERT INTO pending VALUES(?,?)")?;
    let mut exists = db.prepare("SELECT 1 FROM files WHERE key=?")?;
    for (fid, key) in rows {
        ensure!(id(&fid) && hash(&key), "invalid manifest");
        add.execute(params![fid, key])?;
        if !exists.exists([&key])? {
            missing.push(key);
        }
    }
    Ok(json!(missing))
}
fn commit(db: &Connection, stamp: String) -> Result<Value> {
    db.execute(
        "DELETE FROM files WHERE key NOT IN (SELECT key FROM pending)",
        [],
    )?;
    db.execute(
        "INSERT INTO files SELECT p.fid,p.key,NULL,r.sha,r.size FROM pending p
        JOIN ready r USING(key) WHERE p.key NOT IN (SELECT key FROM files)",
        [],
    )?;
    ensure!(!db.query_row("SELECT EXISTS(SELECT 1 FROM pending p LEFT JOIN files f ON f.key=p.key AND f.fid=p.fid WHERE f.key IS NULL)",[],|r|r.get::<_,bool>(0))?,"incomplete publication");
    db.execute("DELETE FROM state", [])?;
    db.execute("INSERT INTO state VALUES(?,unixepoch())", [stamp])?;
    db.execute_batch("DELETE FROM pending;
        DELETE FROM words WHERE rowid IN (SELECT rowid FROM refs WHERE key NOT IN (SELECT key FROM files));
        DELETE FROM refs WHERE key NOT IN (SELECT key FROM files);
        DELETE FROM blobs WHERE key NOT IN (SELECT key FROM files);
        DELETE FROM ready WHERE key NOT IN (SELECT key FROM files);
        DELETE FROM heat WHERE key NOT IN (SELECT key FROM files);")?;
    Ok(Value::Null)
}
fn vector(v: &Value, dim: usize) -> Result<()> {
    let bytes = STANDARD.decode(v.as_str().unwrap_or_default())?;
    ensure!(bytes.len() == dim * 4, "wrong embedding dimension");
    let norm: f64 = bytes
        .chunks_exact(4)
        .map(|b| f64::from(f32::from_le_bytes(b.try_into().unwrap())).powi(2))
        .sum();
    ensure!(norm > 0.95 && norm < 1.05, "invalid vector");
    Ok(())
}
fn row(item: &Value) -> Result<Value> {
    ensure!(
        id(item["object_id"].as_str().unwrap_or_default())
            && item["file_version"].as_i64().is_some_and(|n| n > 0),
        "invalid reference"
    );
    let mut v = json!({});
    for k in [
        "object_id",
        "file_name",
        "kind",
        "file_version",
        "excerpt",
        "page",
        "start_line",
        "end_line",
    ] {
        v[k] = item[k].clone();
    }
    if let Some(raw) = item.get("e5") {
        ensure!(
            item["model"] == "multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1",
            "wrong model"
        );
        vector(raw, 384)?;
        v["model"] = item["model"].clone();
        v["e5"] = raw.clone();
    }
    if let Some(links) = item.get("links") {
        for link in links
            .as_array()
            .ok_or_else(|| anyhow::anyhow!("bad links"))?
        {
            let (dst, relation, evidence, method, confidence): (
                String,
                String,
                String,
                String,
                f64,
            ) = serde_json::from_value(link.clone())?;
            ensure!(
                id(&dst)
                    && id(&evidence)
                    && (1..=128).contains(&relation.chars().count())
                    && method.chars().count() <= 160
                    && (0.0..=1.0).contains(&confidence),
                "bad edge"
            );
        }
        v["links"] = links.clone();
    }
    if let Some(symbol) = item.get("symbol") {
        ensure!(
            symbol.as_str().is_some_and(|s| s.chars().count() <= 1024),
            "invalid symbol"
        );
        v["symbol"] = symbol.clone();
    }
    if let Some(visual) = item.get("visual").filter(|v| !v.is_null()) {
        ensure!(visual.to_string().len() <= 4096, "oversize image metadata");
        match visual["type"].as_str() {
            Some("image" | "video_frame") => {
                for field in ["width", "height"] {
                    ensure!(
                        visual[field].as_u64().is_some_and(|n| n > 0),
                        "invalid size"
                    );
                }
                if visual["type"] == "video_frame" {
                    ensure!(visual["timestamp_ms"].is_u64(), "invalid timestamp");
                }
                for p in ["fixed", "naflex"] {
                    if let Some(raw) = item.get(p) {
                        vector(raw, 768)?;
                        v[p] = raw.clone();
                    }
                }
            }
            Some("video_subtitle" | "external_subtitle" | "transcript") => {
                ensure!(
                    matches!((visual["start_ms"].as_u64(),visual["end_ms"].as_u64()),(Some(a),Some(b)) if a<=b)
                        && item.get("fixed").is_none()
                        && item.get("naflex").is_none(),
                    "invalid transcript"
                );
            }
            _ => bail!("invalid visual"),
        }
        v["visual"] = visual.clone();
    }
    Ok(v)
}
fn terms(s: &str) -> String {
    let lower = s.to_lowercase();
    let mut out = vec![];
    let mut iter = lower.chars().peekable();
    while let Some(c) = iter.next() {
        let ascii = |c: &char| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == '_';
        let han = |c: &char| ('\u{3400}'..='\u{9fff}').contains(c);
        if ascii(&c) {
            let mut word = String::from(c);
            while let Some(ch) = iter.next_if(ascii) {
                word.push(ch);
            }
            out.push(word);
        } else if han(&c) {
            let mut last = c;
            if !iter.peek().is_some_and(han) {
                out.push(c.to_string());
            }
            while let Some(ch) = iter.next_if(han) {
                out.push(format!("{last}{ch}"));
                last = ch;
            }
        }
    }
    out.join(" ")
}
fn finish(db: &Connection, key: &str, p: &Packet) -> Result<bool> {
    ensure!(
        p.size > 0 && p.size <= 256 << 20 && hash(&p.sha),
        "invalid size"
    );
    let mut original = Sha256::new();
    let mut payload = Vec::new();
    {
        let mut stmt = db.prepare("SELECT offset,data FROM blobs WHERE key=? ORDER BY offset")?;
        let mut rows = stmt.query([key])?;
        let mut expected = 0;
        while let Some(r) = rows.next()? {
            ensure!(
                r.get::<_, i64>(0)? == expected as i64,
                "discontinuous offset"
            );
            let part = r.get_ref(1)?.as_blob()?;
            expected += part.len();
            let n = part.len().min(p.size - payload.len());
            payload.extend_from_slice(&part[..n]);
            original.update(&part[n..]);
        }
    }
    if payload.len() != p.size
        || format!("{:x}", original.finalize()) != p.sha
        || format!(
            "{:x}",
            Sha256::new()
                .chain_update(p.sha.as_bytes())
                .chain_update(&payload)
                .finalize()
        ) != key
    {
        return Ok(false);
    }
    let items: Vec<Value> = serde_json::from_slice(&payload)?;
    ensure!(!items.is_empty(), "missing references");
    let mut insert = db.prepare_cached("INSERT INTO refs(key,oid,value) VALUES(?,?,?)")?;
    let mut words = db.prepare_cached("INSERT INTO words(rowid,terms) VALUES(?,?)")?;
    for item in items {
        let v = row(&item)?;
        insert.execute(params![key, v["object_id"].as_str(), v.to_string()])?;
        if !matches!(v["kind"].as_str(), Some("file" | "document")) {
            let text = format!(
                "{} {}",
                v["file_name"]
                    .as_str()
                    .ok_or_else(|| anyhow::anyhow!("missing name"))?,
                v["excerpt"]
                    .as_str()
                    .ok_or_else(|| anyhow::anyhow!("missing excerpt"))?
            );
            words.execute(params![db.last_insert_rowid(), terms(&text)])?;
        }
    }
    db.execute(
        "INSERT INTO ready VALUES(?,?,?)",
        params![key, p.sha, p.size as i64],
    )?;
    db.execute("INSERT OR REPLACE INTO heat VALUES(?,unixepoch())", [key])?;
    db.execute("DELETE FROM cold WHERE key=?", [key])?;
    Ok(true)
}
pub(super) fn run(
    cache: &mut Option<Writer>,
    path: PathBuf,
    stream: bool,
    action: Action,
) -> Result<Value> {
    let mut once;
    let db = if stream {
        if cache.is_none() {
            *cache = Some(Writer(path.clone(), open(&path)?));
        }
        let Writer(active, c) = cache.as_mut().unwrap();
        ensure!(active == &path, "stream path changed");
        c
    } else {
        once = open(&path)?;
        &mut once
    };
    let tx = db.transaction()?;
    let result = match action {
        Action::Stage { rows, first } => stage(&tx, rows, first)?,
        Action::Commit(stamp) => commit(&tx, stamp)?,
        Action::Receive { files, packets } => {
            let count = packets.len();
            ensure!(
                count > 0 && count <= files.len() && files.len() <= 512,
                "invalid batch"
            );
            let mut result = json!([count, null]);
            for (i, ((key, offset), p)) in files.into_iter().zip(packets).enumerate() {
                let raw = STANDARD.decode(&p.data)?;
                ensure!(
                    (1..=BLOCK).contains(&raw.len())
                        && format!("{:x}", Sha256::digest(&raw)) == p.check,
                    "invalid block"
                );
                let next:i64=tx.query_row("SELECT COALESCE((SELECT offset+length(data) FROM blobs WHERE key=p.key ORDER BY offset DESC LIMIT 1),0)
                    FROM pending p WHERE p.key=? AND p.key NOT IN (SELECT key FROM ready) AND p.key NOT IN (SELECT key FROM files)",[&key],|r|r.get(0))?;
                ensure!(offset == next, "invalid offset");
                tx.execute("INSERT INTO blobs VALUES(?,?,?)", params![key, offset, raw])?;
                if !p.end {
                    ensure!(
                        i + 1 == count && raw.len() == BLOCK,
                        "invalid partial packet"
                    );
                    result = json!([i, [key, offset + raw.len() as i64]]);
                } else if !finish(&tx, &key, &p)? {
                    tx.rollback()?;
                    db.execute("DELETE FROM blobs WHERE key=?", [key])?;
                    bail!("changed while syncing");
                }
            }
            result
        }
    };
    tx.commit()?;
    Ok(result)
}
#[test]
fn report_only_safe_sync_error_categories() {
    assert_eq!(diagnostic(&anyhow::anyhow!("invalid block")), "checksum");
    assert_eq!(diagnostic(&anyhow::anyhow!("invalid vector")), "vector");
    assert_eq!(diagnostic(&anyhow::anyhow!("private path")), "rejected");
    let db = Connection::open_in_memory().unwrap();
    let error = db.execute("INSERT INTO absent VALUES(1)", []).unwrap_err();
    assert_eq!(diagnostic(&error.into()), "database");
}

#[test]
fn compatible_tokens() {
    assert_eq!(terms(" F_01a文AbC 问题集。"), "f_01a 文 abc 问题 题集");
}
