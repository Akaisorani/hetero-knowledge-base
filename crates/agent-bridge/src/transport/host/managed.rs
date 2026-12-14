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
#[serde(deny_unknown_fields)]
struct Project {
    id: String,
    name: String,
    sources: Vec<String>,
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Action {
    List,
    Create {
        name: String,
        workspace: PathBuf,
        allow_write: bool,
        project: Option<Project>,
    },
    CloseProject {
        project_id: String,
        workspace: PathBuf,
    },
    TeamCall {
        project: Project,
        workspace: PathBuf,
        tool: String,
        arguments: Value,
    },
    Cleanup {
        device: String,
        confirmation: Option<String>,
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

pub(in crate::transport) async fn manage(dir: &Path, bytes: &[u8]) -> Result<Value> {
    let action = serde_json::from_slice::<Action>(bytes)?;
    if let Action::TeamCall {
        project,
        workspace,
        tool,
        arguments,
    } = &action
    {
        ensure!(
            matches!(
                tool.as_str(),
                "project_changes" | "get_evidence" | "apply_knowledge_change"
            ),
            "unsupported collaboration action"
        );
        if tool == "apply_knowledge_change" {
            ensure!(
                matches!(
                    arguments["kind"].as_str(),
                    Some("record.put" | "record.retract")
                ),
                "expected a team record"
            );
        }
        let json = crate::team::project_profile(
            workspace,
            &project.id,
            &project.sources,
            "desktop-owner",
        )?;
        let temp = tempfile::NamedTempFile::new()?;
        serde_json::to_writer(temp.as_file(), &json)?;
        let profile = Profile::load(temp.path())?;
        return crate::call(&profile, Some(&std::env::current_exe()?), tool, arguments).await;
    }
    if matches!(action, Action::List) && !dir.join("devices.sqlite3").is_file() {
        return Ok(json!({"devices":[]}));
    }
    let (_, dir) = setup(dir)?;
    let mut db = connection(&dir)?;
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS desktop_mcp_devices(
        id TEXT PRIMARY KEY REFERENCES devices(id), name TEXT NOT NULL,
        workspace TEXT NOT NULL, token BLOB);
        CREATE TABLE IF NOT EXISTS team_devices(
        id TEXT PRIMARY KEY REFERENCES devices(id), project_id TEXT NOT NULL,
        label TEXT NOT NULL, sources TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS closed_teams(
        project_id TEXT NOT NULL, workspace TEXT NOT NULL, PRIMARY KEY(project_id, workspace));",
    )?;
    match action {
        Action::List => list(&db),
        Action::TeamCall { .. } => unreachable!(),
        Action::CloseProject {
            project_id,
            workspace,
        } => {
            let canonical = workspace.canonicalize()?;
            let tx = db.transaction()?;
            tx.execute(
                "INSERT OR IGNORE INTO closed_teams VALUES(?1,?2)",
                params![project_id, canonical.to_string_lossy()],
            )?;
            let ids:Vec<(String,String)>=tx.prepare("SELECT t.id,d.workspace FROM team_devices t JOIN desktop_mcp_devices d USING(id) WHERE t.project_id=?1")?
            .query_map([project_id], |row|Ok((row.get(0)?,row.get(1)?)))?.collect::<rusqlite::Result<_>>()?;
            let mut revoked = 0;
            for (id, path) in ids {
                if Path::new(&path).canonicalize().ok().as_ref() == Some(&canonical) {
                    revoked += tx.execute(
                        "UPDATE devices SET active=0 WHERE id=?1 AND active=1",
                        [&id],
                    )?;
                    tx.execute(
                        "UPDATE desktop_mcp_devices SET token=NULL WHERE id=?1",
                        [&id],
                    )?;
                }
            }
            tx.commit()?;
            Ok(json!({"revoked":revoked}))
        }
        Action::Create {
            name,
            workspace,
            allow_write,
            project,
        } => create(&mut db, &dir, name.trim(), &workspace, allow_write, project),
        Action::Cleanup {
            device,
            confirmation,
        } => cleanup(&db, &device, confirmation.as_deref()),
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
        "SELECT d.id,m.name,m.workspace,d.can_write,d.active,t.project_id,t.label,t.sources FROM desktop_mcp_devices m
         JOIN devices d USING(id) LEFT JOIN team_devices t USING(id) ORDER BY d.active DESC,m.rowid DESC",
    )?;
    let rows = select
        .query_map([], |row| {
            Ok(json!({
                "id":row.get::<_,String>(0)?, "name":row.get::<_,String>(1)?,
                "workspace":row.get::<_,String>(2)?, "allow_write":row.get::<_,bool>(3)?,
                "active":row.get::<_,bool>(4)?,
                "project_id":row.get::<_,Option<String>>(5)?,
                "project_name":row.get::<_,Option<String>>(6)?,
                "sources":row.get::<_,Option<String>>(7)?.and_then(|s|serde_json::from_str::<Vec<String>>(&s).ok())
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
    project: Option<Project>,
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
    let profile = if let Some(team) = &project {
        ensure!(
            !team.name.trim().is_empty() && team.name.chars().count() <= 60,
            "invalid project name"
        );
        crate::team::project_profile(workspace, &team.id, &team.sources, &format!("device-{id}"))?
    } else {
        json!({
            "version":1, "workspace_id":"desktop", "scope_id":"desktop",
            "principal_id":format!("device-{id}"), "data_dir":workspace.canonicalize()?,
            "whole_workspace":true, "allow_excerpts":true, "allow_sql":true,
            "allow_memory":true, "allow_write":true
        })
    };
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
    if let Some(team) = project {
        let canonical = Path::new(workspace).canonicalize()?;
        let closed: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM closed_teams WHERE project_id=?1 AND workspace=?2)",
            params![team.id, canonical.to_string_lossy()],
            |r| r.get(0),
        )?;
        ensure!(!closed, "项目范围已更改，请重新选择项目。");
        tx.execute(
            "INSERT INTO team_devices VALUES(?1,?2,?3,?4)",
            params![
                id,
                team.id,
                team.name,
                serde_json::to_string(&team.sources)?
            ],
        )?;
    }
    temporary.persist_noclobber(&destination)?;
    if let Err(error) = tx.commit() {
        let _ = std::fs::remove_file(destination);
        return Err(error.into());
    }
    Ok(json!({"id":id}))
}

// Only identifiers minted by this host can be cleaned. The request has no
// caller-selected data path, project scope or author. Never return personal text.
fn cleanup(admin: &Connection, device: &str, confirmation: Option<&str>) -> Result<Value> {
    let workspace: String = admin
        .query_row(
            "SELECT m.workspace FROM desktop_mcp_devices m JOIN devices d USING(id)
         WHERE m.id=?1 AND d.active=0 AND m.token IS NULL",
            [device],
            |r| r.get(0),
        )
        .optional()?
        .ok_or_else(|| anyhow::anyhow!("只能清理本机已撤销的设备。"))?;
    let root = Path::new(&workspace).canonicalize()?;
    ensure!(
        root.join(".knowledge-workspace").is_file(),
        "找不到原工作区。"
    );
    let path = root.join(crate::records::DB);
    if !path.try_exists()? {
        return Ok(json!({"memories":0,"receipts":0}));
    }
    let apply = confirmation.is_some();
    let _guard = if apply {
        let file = std::fs::OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(root.join("writer.lock"))?;
        file.try_lock()
            .map_err(|_| anyhow::anyhow!("工作区正在更新，请稍后重试。"))?;
        Some(file)
    } else {
        None
    };
    let access = if apply {
        OpenFlags::SQLITE_OPEN_READ_WRITE
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    };
    let mut db = Connection::open_with_flags(path, access | OpenFlags::SQLITE_OPEN_NOFOLLOW)?;
    let actor = format!("device-{device}");
    let owner = format!("{actor}@{device}");
    let tx = db.transaction_with_behavior(if apply {
        rusqlite::TransactionBehavior::Immediate
    } else {
        rusqlite::TransactionBehavior::Deferred
    })?;
    let has_memory = tx.table_exists(None, "memory_revisions")?;
    let has_receipts = tx.table_exists(None, "receipts")?;
    // Keep every revision of any memory ever published, even after withdrawal.
    tx.execute_batch("CREATE TEMP TABLE cleanup_ids(project TEXT,id TEXT,PRIMARY KEY(project,id)) WITHOUT ROWID;")?;
    let memories = if has_memory {
        tx.execute("INSERT INTO cleanup_ids SELECT project,id FROM memory_revisions
            WHERE workspace='desktop' GROUP BY project,id HAVING min(author=?1 AND visibility='private')=1", [&actor])?
    } else {
        0
    };
    let receipts: i64 = if has_receipts {
        tx.query_row(
            "SELECT count(*) FROM receipts WHERE workspace='desktop' AND principal=?1",
            [&owner],
            |r| r.get(0),
        )?
    } else {
        0
    };
    let token = hash(&json!([device, root, memories, receipts]).to_string());
    if let Some(confirm) = confirmation {
        ensure!(confirm == token, "清理范围已变化，请重新预览。");
        if memories > 0 {
            tx.execute_batch("DELETE FROM memory_fts WHERE rowid IN (
                SELECT rowid FROM memory_revisions WHERE workspace='desktop'
                AND (project,id) IN (SELECT project,id FROM cleanup_ids));
                DELETE FROM memory_heads WHERE workspace='desktop' AND (project,id) IN (SELECT project,id FROM cleanup_ids);
                DELETE FROM memory_revisions WHERE workspace='desktop' AND (project,id) IN (SELECT project,id FROM cleanup_ids);")?;
            if tx.table_exists(None, "memory_vectors")? {
                tx.execute("DELETE FROM memory_vectors WHERE workspace='desktop' AND (project,id) IN (SELECT project,id FROM cleanup_ids)",[])?;
            }
            if tx.table_exists(None, "captured_preference_keys")? {
                tx.execute("DELETE FROM captured_preference_keys WHERE workspace='desktop' AND author=?1 AND (project,memory_id) IN (SELECT project,id FROM cleanup_ids)",[&actor])?;
            }
        }
        if receipts > 0 {
            tx.execute(
                "DELETE FROM receipts WHERE workspace='desktop' AND principal=?1",
                [&owner],
            )?;
        }
        tx.commit()?;
    }
    Ok(json!({"memories":memories,"receipts":receipts,"confirmation":token,"cleaned":apply}))
}
