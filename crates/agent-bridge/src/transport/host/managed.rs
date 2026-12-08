//! Local desktop administration. No management operations are available over HTTP.
use super::{Profile, connection, hash, secret, setup};
use crate::transport::credential::dpapi;
use anyhow::{Result, ensure};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    io::Write,
    path::{Path, PathBuf},
};

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Action {
    List,
    Create {
        name: String,
        workspace: PathBuf,
        allow_write: bool,
    },
    Permission {
        device: String,
        allow_write: bool,
    },
    Revoke {
        device: String,
    },
    Credential {
        device: String,
    },
}

pub(in crate::transport) fn manage(dir: &Path, bytes: &[u8]) -> Result<Value> {
    let action = serde_json::from_slice::<Action>(bytes)?;
    if matches!(action, Action::List) && !dir.join("devices.sqlite3").is_file() {
        return Ok(json!({"devices":[]}));
    }
    let (_, dir) = setup(dir)?;
    let mut db = connection(&dir)?;
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS desktop_mcp_devices(
        id TEXT PRIMARY KEY REFERENCES devices(id), name TEXT NOT NULL,
        workspace TEXT NOT NULL, token BLOB);",
    )?;
    match action {
        Action::List => list(&db),
        Action::Create {
            name,
            workspace,
            allow_write,
        } => create(&mut db, &dir, name.trim(), &workspace, allow_write),
        Action::Permission {
            device,
            allow_write,
        } => {
            let changed = db.execute(
                "UPDATE devices SET can_write=?2 WHERE id=?1 AND active=1
                 AND EXISTS(SELECT 1 FROM desktop_mcp_devices WHERE id=?1)",
                params![device, allow_write],
            )?;
            ensure!(changed == 1, "设备已撤销或不存在。");
            Ok(json!({"allow_write":allow_write}))
        }
        Action::Revoke { device } => {
            let tx = db.transaction()?;
            let changed = tx.execute(
                "UPDATE devices SET active=0 WHERE id=?1 AND active=1
                 AND EXISTS(SELECT 1 FROM desktop_mcp_devices WHERE id=?1)",
                [&device],
            )?;
            ensure!(changed == 1, "设备已撤销或不存在。");
            tx.execute(
                "UPDATE desktop_mcp_devices SET token=NULL WHERE id=?1",
                [device],
            )?;
            tx.commit()?;
            Ok(json!({"revoked":true}))
        }
        Action::Credential { device } => {
            let token: Vec<u8> = db
                .query_row(
                    "SELECT m.token FROM desktop_mcp_devices m JOIN devices d USING(id)
                 WHERE m.id=?1 AND d.active=1 AND m.token IS NOT NULL",
                    [device],
                    |row| row.get(0),
                )
                .optional()?
                .ok_or_else(|| anyhow::anyhow!("设备已撤销或不存在。"))?;
            Ok(json!({"token":String::from_utf8(dpapi(token, false)?)?}))
        }
    }
}

fn list(db: &Connection) -> Result<Value> {
    let mut select = db.prepare(
        "SELECT d.id,m.name,m.workspace,d.can_write,d.active FROM desktop_mcp_devices m
         JOIN devices d USING(id) ORDER BY d.active DESC,m.rowid DESC",
    )?;
    let rows = select
        .query_map([], |row| {
            Ok(json!({
                "id":row.get::<_,String>(0)?, "name":row.get::<_,String>(1)?,
                "workspace":row.get::<_,String>(2)?, "allow_write":row.get::<_,bool>(3)?,
                "active":row.get::<_,bool>(4)?
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"devices":rows}))
}

fn create(
    db: &mut Connection,
    dir: &Path,
    name: &str,
    workspace: &Path,
    allow_write: bool,
) -> Result<Value> {
    ensure!(
        !name.is_empty() && name.chars().count() <= 64 && !name.chars().any(char::is_control),
        "请输入 1 到 64 个字符的设备名称。"
    );
    ensure!(
        workspace.is_absolute(),
        "请选择已经建立索引的知识库工作区。"
    );
    let catalog = Connection::open_with_flags(
        workspace.join("catalog.db"),
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?;
    let active: bool = catalog.query_row(
        "SELECT EXISTS(SELECT 1 FROM knowledge_state WHERE key='active_generation' AND CAST(value AS INTEGER)>0)",
        [], |row| row.get(0),
    )?;
    ensure!(active, "请先完成此工作区的首次索引。");
    let id = uuid::Uuid::new_v4().to_string();
    let token = secret();
    let protected = dpapi(token.as_bytes().to_vec(), true)?;
    let destination = dir.join(format!("profile-{id}.json"));
    let profile = json!({
        "version":1, "workspace_id":"desktop", "scope_id":"desktop",
        "principal_id":format!("device-{id}"), "data_dir":workspace.canonicalize()?,
        "whole_workspace":true, "allow_excerpts":true, "allow_sql":true,
        "allow_memory":true, "allow_write":true
    });
    let mut temporary = tempfile::NamedTempFile::new_in(dir)?;
    temporary.write_all(&serde_json::to_vec(&profile)?)?;
    temporary.as_file().sync_all()?;
    Profile::load(temporary.path())?;
    let path = destination
        .to_str()
        .ok_or_else(|| anyhow::anyhow!("工作区配置路径无效。"))?;
    let workspace = workspace
        .to_str()
        .ok_or_else(|| anyhow::anyhow!("工作区路径无效。"))?;
    let tx = db.transaction()?;
    tx.execute(
        "INSERT INTO devices(id,digest,profile,can_write) VALUES(?1,?2,?3,?4)",
        params![id, hash(&token), path, allow_write],
    )?;
    tx.execute(
        "INSERT INTO desktop_mcp_devices VALUES(?1,?2,?3,?4)",
        params![id, name, workspace, protected],
    )?;
    temporary.persist_noclobber(&destination)?;
    if let Err(error) = tx.commit() {
        let _ = std::fs::remove_file(destination);
        return Err(error.into());
    }
    Ok(json!({"id":id}))
}
